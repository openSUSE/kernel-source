import hashlib
import os
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
from pathlib import Path
from kernel_sandbox.cache_metadata import write_cache_metadata
from kernel_sandbox.container_engine import ContainerEngine
from kernel_sandbox.initrd_builder import create_busybox_initrd, create_dracut_initrd
from kernel_sandbox.virtual_engine import VirtualMachine
from kernel_sandbox.image_customizer import install_rpms_to_image
from kernel_sandbox.ssh_utils import connect_ssh_and_wait, wait_for_ssh_ready
from kernel_sandbox.lock import file_lock
from kernel_sandbox.console import print_phase_header, get_logger
from kernel_sandbox.command import get_printable_cmd
from kernel_sandbox.errors import KernelSandboxError

logger = get_logger(__name__)
CONTAINER_PULL_TIMEOUT = 300
CONTAINER_BUILD_TIMEOUT = 7200


def calc_available_ram_gb():
    try:
        with open("/proc/meminfo") as f:
            for line in f:
                if line.startswith("MemAvailable:"):
                    return int(line.split()[1]) / (1024**2)  # kB -> GB
    except (IOError, ValueError, IndexError):
        pass
    try:
        total_ram_gb = (os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES")) / (1024**3)
        return total_ram_gb * 0.90  # 90% safety net, just a blind estimate, when we dont have live MemAvailable
    except (ValueError, OSError):
        return 8.0  # safe fallback


def get_max_build_jobs(ram_per_job_gb=0.5, link_reserve_gb=6.0, min_headroom_gb=1.0):
    """max parallel compile jobs (-jN) for a kernel build.

    observations: (16-core/15GB box, config/x86_64/default),
    (monitor_cmd: ps -C cc1,cc1plus,clang,as --no-headers -o rss)
    (CONFIG_LTO=none, and no rustc data/observation, yet!)
        SLE12-SP5 : compile concurrent-sum peak 1.32GB @ 16 jobs | link peak 1.29GB
        SLE15-SP7 : link peak 5.12GB
        SL-16.0   : compile concurrent-sum peak 2.29GB @ 15 jobs | link peak 5.19GB
        SL-16.1   : compile concurrent-sum peak 2.29GB @ 16 jobs | link peak 5.33GB

    across the above observations, single-job rss varied widely(255MB-1231MB), so ram_per_job_gb=0.5 carries ~3x headroom.

    link_reserve_gb=6.0 covers the worst observed link peak (~5.33GB, SL-16.1) with some headroom.
    """
    cpu_count = os.cpu_count() or 1  # Host side count; if podman carries cpu/mem limits, then we should consider nproc --all limits
    available_ram_gb = calc_available_ram_gb()
    usable_for_compile_gb = max(0.0, available_ram_gb - min_headroom_gb)
    mem_jobs = int(usable_for_compile_gb / ram_per_job_gb)

    jobs = max(1, min(cpu_count, mem_jobs))
    logger.debug(f"[get_max_build_jobs]: no of parallel build jobs: {jobs}")

    # warning only. link stage is a fixed-size spike.
    if available_ram_gb < (link_reserve_gb + min_headroom_gb):
        logger.warning(
            f"[get_max_build_jobs]: {available_ram_gb:.1f}GB available, but the link stage has peaked at "
            f"~{link_reserve_gb:.1f}GB in measurement across SLE12-SP5..SL-16.1; "
            "the link phase (not compile) may OOM. consider supplying max number of build jobs "
            "with --jobs argument"
        )

    return jobs


class PipelineError(KernelSandboxError):
    pass


def resolve_script(workspace, name):
    """
    Return ./scripts/<name>, or ./scripts/<name>.sh on branches that predate the rename.
    The unsuffixed name is priortised: on newer branches <name>.sh is only a symlink to a deprecation stub.
    """
    for candidate in (name, f"{name}.sh"):
        # os.access() follows symlinks, so a dangling link or a non-executable file is skipped
        if os.access(Path(workspace) / "scripts" / candidate, os.X_OK):
            return f"./scripts/{candidate}"
    raise PipelineError(f"Neither scripts/{name} nor scripts/{name}.sh is executable in workspace {workspace}")


class BuildEngine:
    """Handles the containerized or host-level kernel compilation orchestration phase."""
    def execute(self, ctx):
        if ctx.mode == "fast":
            self._execute_fast(ctx)
        else:
            self._execute_rpm(ctx)

    @staticmethod
    def _should_test_kabi(ctx):
        """Determines whether kABI checks should run for this workspace/arch/flavor."""
        if not getattr(ctx, "check_kabi", True):
            logger.info("kABI checks disabled via --no-check-kabi")
            return False

        symvers_ref = Path(ctx.workspace) / "kabi" / ctx.arch / f"symvers-{ctx.config_flavor}"
        symtypes_ref = Path(ctx.workspace) / "kabi" / ctx.arch / f"symtypes-{ctx.config_flavor}"
        if not symvers_ref.is_file() or not symtypes_ref.is_file():
            logger.warning(
                f"Disabling kabi checks, reference missing "
                f"(expected kabi/{ctx.arch}/symvers-{ctx.config_flavor} and symtypes-{ctx.config_flavor})"
            )
            return False

        return True

    # ------------------------------------------------------------------
    # Fast mode: containerized bzImage build
    # ------------------------------------------------------------------
    def _execute_fast(self, ctx):
        artifacts_dir = ctx.artifacts_dir
        fast_kernel_cache = artifacts_dir / ctx.kernel_image_name

        config_path = Path(ctx.workspace) / "config" / ctx.arch / ctx.config_flavor
        if not config_path.exists():
            raise PipelineError(
                f"Kernel configuration missing in workspace: {config_path}\n"
                f"Please verify that the branch contains config/{ctx.arch}/{ctx.config_flavor}."
            )

        overlapping = set(ctx.enable_configs) & set(ctx.disable_configs)
        if overlapping:
            raise PipelineError(
                f"Conflicting kernel configuration: symbols present in both enable and disable lists: {sorted(overlapping)}"
            )

        CONFIG_SYMBOL_REGEX = re.compile(r"^[A-Z0-9_]+$")
        for cfg in ctx.enable_configs + ctx.disable_configs:
            if not cfg or not CONFIG_SYMBOL_REGEX.fullmatch(cfg):
                raise PipelineError(f"Invalid kernel configuration symbol: '{cfg}'")

        # guard the whole cache-check -> build -> cache-write sequence for this
        # specific (commit, arch, config)
        lock_path = artifacts_dir.parent / ".kernel-sandbox-build.lock"
        with file_lock(lock_path, description=f"fast-mode build ({ctx.commit_hash[:7]}/{ctx.arch}/{ctx.config_flavor})"):
            if ctx.refresh_cache and artifacts_dir.exists():
                logger.info(f"Cleared stale cache directories for commit/arch: {ctx.commit_hash}/{ctx.arch}/{ctx.config_flavor}/")
                shutil.rmtree(artifacts_dir)

            if not ctx.refresh_cache and fast_kernel_cache.exists():
                logger.info(
                    f"[CACHE HIT] Found cached {ctx.kernel_image_name} and initrd for "
                    f"commit/arch/config_flavor {ctx.commit_hash}/{ctx.arch}/{ctx.config_flavor}. "
                    "Skipping build."
                )
                return

            should_kabi_be_tested = self._should_test_kabi(ctx)
            git_marker = f"-kernel-sandbox-{ctx.commit_hash[:7]}"

            print_phase_header(
                phase_title="Phase: Host Prep and Containerized Make (Fast Mode)",
                details=[
                    f"compiler_CC: {ctx.cc} (Host: {ctx.host_cc})",
                    f"cross_compile_prefix: {ctx.cross_compile or 'N/A'}",
                    f"target_linux_arch: {ctx.linux_arch}",
                    f"container_target_platform: {ctx.host_arch_platform}",
                    f"kabi_check: {'enabled' if should_kabi_be_tested else 'disabled'}",
                    f"artifacts_store: {artifacts_dir.resolve()}",
                    f"target_kernel_cache_store: {fast_kernel_cache.resolve()}"
                ]
            )
            runtime = ContainerEngine.get_container_runtime()
            logger.info(f"Container runtime: {runtime}")
            logger.info(f"Container image: {ctx.container_image}")

            sequence_patch = resolve_script(ctx.workspace, "sequence-patch")
            sp_name = Path(sequence_patch).name
            apply_opts = ("--rapid", "--fast")
            for apply_opt in apply_opts:
                seq_cmd = [
                    sequence_patch, "-d", f"kernel-sandbox-sp-{ctx.commit_hash[:7]}-{ctx.arch}-{ctx.config_flavor}",
                    f"--config={ctx.arch}-{ctx.config_flavor}", apply_opt]
                logger.info(f"[BUILD] Running {sp_name} on host, cmd: " + get_printable_cmd(seq_cmd))
                try:
                    subprocess.run(seq_cmd, check=True, cwd=ctx.workspace)
                    break
                except subprocess.CalledProcessError as e:
                    if apply_opt == apply_opts[-1]:
                        raise PipelineError(f"{sp_name} failed with exit code {e.returncode}")
                    logger.warning(
                        f"{sp_name} {apply_opt} failed with exit code {e.returncode}, retrying with {apply_opts[-1]}")

            # workspace / f"kernel-sandbox-sp-{commit_hash[:7]}-{arch}-{config_flavor}" / "current"
            # can be safely assumed after a sequence-patch
            config_file = (
                ctx.workspace
                / f"kernel-sandbox-sp-{ctx.commit_hash[:7]}-{ctx.arch}-{ctx.config_flavor}"
                / "current" / ".config"
            )
            if not config_file.exists():
                raise PipelineError(
                    f".config not found after sequence-patch at {config_file}."
                    f"Please verify the branch contains config/{ctx.arch}/{ctx.config_flavor}.")

            linux_dir = config_file.parent

            if ctx.jobs is not None:
                jobs = ctx.jobs
                logger.info(f"[BUILD] Using user-specified build jobs: -j{jobs} (overriding automatic memory calculation)")
            else:
                jobs = get_max_build_jobs()

            with ContainerEngine(
                    runtime=runtime,
                    storage_root=Path(ctx.cache_dir) / "containers" / "storage",
                    image=ctx.container_image,
                    name=f"kernel-sandbox-{ctx.commit_hash[:7]}-{ctx.arch}-{ctx.config_flavor}"
            ) as container_engine:
                container_engine.pull_image(timeout=CONTAINER_PULL_TIMEOUT)

                env_dict = {
                    "ARCH": ctx.linux_arch,
                    "HOSTCC": ctx.host_cc,
                    "CC": ctx.cc,
                    "CROSS_COMPILE": ctx.cross_compile,
                    "GIT_MARKER": git_marker,
                    "ENABLE_CONFIGS": " ".join(ctx.enable_configs),
                    "DISABLE_CONFIGS": " ".join(ctx.disable_configs),
                    "JOBS": str(jobs),
                }
                if should_kabi_be_tested:
                    env_dict["KBUILD_SYMTYPES"] = "1"

                # FIXME: native arch container compilation is too slow, hence prefering cross_compilation always
                # will revisit this later.
                compile_spec = Path(__file__).resolve().parent / "assets" / "compile_kernel.yaml"
                container_engine.execute_command(
                    workspace_path_rw=linux_dir,
                    platform=ctx.host_arch_platform,  # FIXME
                    env_dict=env_dict,
                    spec=compile_spec,
                    workspace_mount="/workspace/",
                    tty=True,
                    timeout=CONTAINER_BUILD_TIMEOUT
                )

                if not ctx.use_busybox_initrd:
                    module_install_root = artifacts_dir / "modules"
                    module_install_root.mkdir(parents=True, exist_ok=True)
                    self.install_modules(
                        linux_dir, container_engine, ctx.host_arch_platform, env_dict, ctx.cross_compile,
                        ctx.cc, ctx.host_cc, module_install_root, ctx.linux_arch
                    )

            built_kernel_path = linux_dir / "arch" / ctx.boot_arch / "boot" / ctx.build_image_name
            if built_kernel_path.exists():
                artifacts_dir.mkdir(parents=True, exist_ok=True)
                shutil.copy2(built_kernel_path, fast_kernel_cache)
                logger.info(f"Successfully archived built kernel image to cache: {fast_kernel_cache}")
            else:
                raise PipelineError(
                    f"Built kernel image missing (checked at - {built_kernel_path} )after successful compile task pass")

            if should_kabi_be_tested:
                self.check_kabi(ctx, runtime, linux_dir, jobs)

    # ------------------------------------------------------------------
    # RPM mode: native host build via osc
    # ------------------------------------------------------------------
    def _execute_rpm(self, ctx):
        artifacts_dir = ctx.artifacts_dir
        rpm_cache_dir = artifacts_dir / "rpms"
        git_marker = f"-kernel-sandbox-{ctx.commit_hash[:7]}"

        # guard for cache directory
        cache_lock_path = artifacts_dir.parent / ".kernel-sandbox-build.lock"
        build_root_key = hashlib.sha256(str(Path(ctx.rpm_build_root).resolve()).encode()).hexdigest()[:12]
        build_root_lock_path = Path(ctx.cache_dir) / f".kernel-sandbox-build-root-{ctx.rpm_arch}-{build_root_key}.lock"

        with file_lock(cache_lock_path, description=f"rpm-mode build ({ctx.commit_hash[:7]}/{ctx.arch}/{ctx.config_flavor})"):
            if ctx.refresh_cache and artifacts_dir.exists():
                logger.info(
                    f"Cleared stale cache directories for commit/arch: {ctx.commit_hash}/{ctx.arch}/{ctx.config_flavor}/"
                )
                shutil.rmtree(artifacts_dir)

            if not ctx.refresh_cache and rpm_cache_dir.exists():
                if list(rpm_cache_dir.glob(f"kernel-{ctx.config_flavor}*g{ctx.commit_hash[:7]}.{ctx.rpm_arch}.rpm")):
                    logger.info(
                        f"[CACHE HIT] Found cached RPMs for commit/arch/config_flavor: "
                        f"{ctx.commit_hash}/{ctx.arch}/{ctx.config_flavor}. Skipping build."
                    )
                    return

            with file_lock(build_root_lock_path, description=f"osc build root {ctx.rpm_build_root} ({ctx.rpm_arch})"):
                self._run_osc_build(ctx, git_marker)

            # copy RPMs from the system build root
            build_root_system = (
                Path(ctx.rpm_build_root) / "home" / "abuild" / "rpmbuild" / "RPMS" / ctx.rpm_arch
            )
            logger.info(f"Harvesting RPMs from {build_root_system}...")
            rpm_cache_dir.mkdir(parents=True, exist_ok=True)

            rpms_found = list(build_root_system.glob(f"kernel-{ctx.config_flavor}*g{ctx.commit_hash[:7]}.{ctx.rpm_arch}.rpm"))
            if not rpms_found:
                raise PipelineError(
                    f"No RPMs found in {build_root_system} after successful osc build"
                )

            for rpm in rpms_found:
                shutil.copy2(rpm, rpm_cache_dir)

            logger.info(f"Successfully copied and cached {len(rpms_found)} RPMs into unified {rpm_cache_dir} store")

    def _run_osc_build(self, ctx, git_marker):
        def is_ibs_reachable():
            try:
                with urllib.request.urlopen(ctx.ibs_api_url, timeout=3) as resp:
                    return resp.status == 200
            except urllib.error.HTTPError as e:
                return e.code == 401  # reachable, but requires auth
            except (urllib.error.URLError, TimeoutError, OSError):
                return False

        use_ibs = is_ibs_reachable() and bool(ctx.ibs_project)

        api_url = ctx.ibs_api_url if use_ibs else ctx.obs_api_url
        target_project = ctx.ibs_project if use_ibs else ctx.obs_project
        if not target_project:
            raise PipelineError(
                f"Target project (IBS|OBS) not specified for {'IBS' if use_ibs else 'OBS'} (api_url: {api_url}) in rpm/config.sh")

        print_phase_header(
            phase_title="Phase: Native Host RPM Build",
            details=[
                f"Target spec: kernel-{ctx.config_flavor}.spec",
                f"Target OBS architecture: {ctx.rpm_arch}",
                f"Local version git-marker: {git_marker}",
                f"System build_root: {ctx.rpm_build_root}",
                f"Unified rpm cache store: {(ctx.artifacts_dir / 'rpms').resolve()}"
            ]
        )

        tar_up = resolve_script(ctx.workspace, "tar-up")
        # --git only exists in the unsuffixed tar-up, the older tar-up.sh rejects it as an unknown option
        tar_up_cmd = [tar_up, *([] if tar_up.endswith(".sh") else ["--git"]), "-d", "kernel-source"]
        logger.info(f"[BUILD] Running {Path(tar_up).name} on host, cmd: " + get_printable_cmd(tar_up_cmd))
        try:
            subprocess.run(tar_up_cmd, check=True, cwd=ctx.workspace)
            # FIXME: it is nice to use ./scripts/osc_wrapper, but it is not working for all arches,
            # hence using osc directly for now.
            # ./scripts/osc_wrapper hardcodes standard <spec>
            # in my testing with `osc` for other arches, even with --target=<arch>,
            # i had to supply standard <arch> spec to get the build to work, hence using osc directly it here
            # will discuss with the team to see if we can get osc_wrapper to work for all arches
            # osc_cmd = [
            #     "./scripts/osc_wrapper", "build", "--clean",
            #     f"--target={rpm_arch}",
            #     "--define=is_kotd 1",  # to get kernel-flavor-RELEASE-ARCH.rpm naming convention
            # ]
            osc_cmd = [
                "osc",
                "-A", api_url,
                "build",
                "--no-service",
                "--local-package",
                f"--alternative-project={target_project}",
                f"--root={ctx.rpm_build_root}",
                "--clean",
                f"--target={ctx.rpm_arch}",
                "--define=is_kotd 1",  # to get kernel-flavor-RELEASE-ARCH.rpm naming convention
                "--debuginfo",
                "--no-checks",
                "--extra-pkgs=-brp-check-suse",
                "--extra-pkgs=-post-build-checks"
            ]
            osc_cmd.extend([
                "standard",
                ctx.rpm_arch,  # FIXME: verify if binfmt is needed for other arches on the dev env.
                f"kernel-source/kernel-{ctx.config_flavor}.spec"
            ])
            logger.info(f"[BUILD] Executing osc_wrapper/osc build on host for {ctx.rpm_arch}, cmd: " + get_printable_cmd(osc_cmd))
            subprocess.run(osc_cmd, check=True, cwd=ctx.workspace)
        except subprocess.CalledProcessError as e:
            raise PipelineError(f"Host RPM build failed with exit code {e.returncode}")

    def install_modules(
            self, linux_dir, container_engine, host_arch_platform, env_dict, cross_compile, cc, host_cc, module_install_root, linux_arch):
        """compile kernel modules inside the container"""
        logger.info("[BUILD] Installing kernel modules inside the container environment...")
        modules_spec = Path(__file__).resolve().parent / "assets" / "install_modules.yaml"

        container_engine.execute_command(
            workspace_path_rw=linux_dir,
            platform=host_arch_platform,
            env_dict=env_dict,
            spec=modules_spec,
            workspace_mount="/workspace/",
            extra_volumes={str(module_install_root): "/module_root"},
            timeout=CONTAINER_BUILD_TIMEOUT
        )
        logger.info(f"[BUILD] Modules installed and exported to: {module_install_root}")

    def check_kabi(self, ctx, runtime, linux_dir, jobs):
        """Run post-compile kABI checks"""
        logger.info("[BUILD] Running kABI checks inside the kabi container")
        kabi_spec = Path(__file__).resolve().parent / "assets" / "check_kabi.yaml"
        kabi_dir = Path(ctx.workspace) / "kabi"
        kabi_env = {
            "KABI_ARCH": ctx.arch,
            "KABI_FLAVOR": ctx.config_flavor,
            "JOBS": str(jobs),
        }

        try:
            with ContainerEngine(
                runtime=runtime,
                storage_root=Path(ctx.cache_dir) / "containers" / "storage",
                image=ctx.kabi_container_image,
                name=f"kernel-sandbox-kabi-{ctx.commit_hash[:7]}-{ctx.arch}-{ctx.config_flavor}"
            ) as kabi_container:
                kabi_container.pull_image(timeout=CONTAINER_PULL_TIMEOUT)
                kabi_container.execute_command(
                    workspace_path_rw=linux_dir,
                    platform=ctx.host_arch_platform,
                    env_dict=kabi_env,
                    spec=kabi_spec,
                    workspace_mount="/workspace/",
                    extra_volumes={str(kabi_dir): "/kabi"},
                    tty=True,
                    timeout=300
                )
            logger.info("[BUILD] kABI check passed.")
        except KernelSandboxError as e:
            commit_short = ctx.commit_hash[:7]
            raise PipelineError(
                f"kABI check failed for commit {commit_short} ({ctx.arch}/{ctx.config_flavor}).\n"
                f"The compiled kernel image and modules have already been cached in {ctx.artifacts_dir}.\n"
                f"Stopping the pipeline now due to the kABI failure. If you still want to prepare the initrd "
                f"and boot this kernel, run:\n"
                f"  ./scripts/kernel-sandbox/kernel-sandbox --commit {commit_short} --arch {ctx.arch} "
                f"--config {ctx.config_flavor} image\n"
                f"  ./scripts/kernel-sandbox/kernel-sandbox --commit {commit_short} --arch {ctx.arch} "
                f"--config {ctx.config_flavor} boot\n"
                f"Or re-run the full command to boot from the cached build (pass --refresh-cache to rebuild "
                f"and re-run the kABI check)."
            ) from e


class ImagePreparer:
    """Prepares target backing structures (Busybox initrd images or custom QCOW2 volumes)."""
    def execute(self, ctx):
        artifacts_dir = ctx.artifacts_dir

        # write to cache unconditionally
        write_cache_metadata(
            artifacts_dir, mode=ctx.mode, arch=ctx.arch, config_flavor=ctx.config_flavor,
            commit_hash=ctx.commit_hash,
            kernel_image_name=getattr(ctx, "kernel_image_name", None),
            rpm_arch=getattr(ctx, "rpm_arch", None),
        )

        if ctx.mode == "rpm":
            rpm_cache_dir = artifacts_dir / "rpms"
            logger.info(f"Preparing {ctx.cow_image} with cache RPMs")
            install_rpms_to_image(ctx.cow_image, ctx.config_flavor, ctx.commit_hash, ctx.rpm_arch, rpm_cache_dir)
            return

        initrd_cache = artifacts_dir / "initrd_custom.gz"

        # create|fetch-from-cache busybox initrd
        if initrd_cache.exists() and not ctx.refresh_cache:
            logger.info(f"[CACHE HIT] cache contains active initrd: {initrd_cache}")
            return

        logger.info(f"Compiling fresh initrd directly to cache target: {initrd_cache}")

        if ctx.use_busybox_initrd:
            logger.info(f"Compiling fresh busybox initrd directly to cache target: {initrd_cache}")
            create_busybox_initrd(
                container_image=ctx.container_image,
                container_platform_host=ctx.host_arch_platform,
                container_platform_target=ctx.target_arch_platform,
                cross_compile=ctx.cross_compile,
                cache_dir=Path(ctx.cache_dir),
                workspace=Path(ctx.workspace),
                output_path=initrd_cache
            )
        else:
            # Dracut initrd build mechanism
            logger.info(f"Compiling fresh dracut initrd directly to cache target: {initrd_cache}")
            module_install_root = artifacts_dir / "modules"
            if not module_install_root.exists():
                raise PipelineError(
                    f"Kernel modules not found at {module_install_root}. "
                    "You must complete the build phase before running the image phase."
                )
            kver_file = (
                ctx.workspace
                / f"kernel-sandbox-sp-{ctx.commit_hash[:7]}-{ctx.arch}-{ctx.config_flavor}"
                / "current"
                / "include"
                / "config"
                / "kernel.release")
            if kver_file.exists():
                kver = kver_file.read_text().strip()
            else:
                raise PipelineError(
                    f"Cannot determine exact kernel version for Dracut: {kver_file} does not exist. "
                    "The kernel source tree must be fully configured and built before this step."
                )

            create_dracut_initrd(
                container_image=ctx.container_image,
                container_platform=ctx.target_arch_platform,
                cache_dir=Path(ctx.cache_dir),
                workspace=Path(ctx.workspace),
                kernel_version=kver,
                module_install_root=module_install_root,
                output_path=initrd_cache,
            )


class BootEngine:
    """Boot with the kernel built to a VM environment"""
    def execute(self, ctx):
        # spawn QEMU
        network_maps = [("user,id=net0,hostfwd=tcp::2222-:22", "virtio-net-pci,netdev=net0")]
        enable_kvm = ctx.arch == ctx.host_arch

        kernel_path = None
        initrd_path = None
        fsdevs = []
        append_str = None
        append_extra = None
        disk_path = None
        artifacts_dir = ctx.artifacts_dir

        if ctx.mode == "fast":
            append_extra = "rdinit=/custom_init"
            kernel_path = artifacts_dir / ctx.kernel_image_name
            initrd_path = artifacts_dir / "initrd_custom.gz"

            if not kernel_path.exists():
                raise PipelineError(f"Built kernel image not found at '{kernel_path}'")

            if not initrd_path.exists():
                raise PipelineError(f"Initrd not found at '{initrd_path}'")

            # Add 9p filesystem passthrough for workspace
            fsdevs.append(
                (f"local,id=hostfs,path={ctx.workspace},security_model=none", "virtio-9p-pci,fsdev=hostfs,mount_tag=host_mount")
            )
        else:
            disk_path = ctx.cow_image

        with VirtualMachine(
            qemu_bin=ctx.qemu_bin,
            arch=ctx.arch,
            ram="4096" if ctx.use_busybox_initrd else "8192",
            smp="4" if ctx.use_busybox_initrd else "8",
            disk_path=disk_path,
            network_maps=network_maps,
            extra_qemu_args=ctx.extra_qemu,
            enable_kvm=enable_kvm,
            kernel=kernel_path,
            initrd=initrd_path,
            append=append_str,
            append_extra=append_extra,
            fsdevs=fsdevs,
            machine_cpu_console_profile=ctx.qemu_profile
        ) as vm:

            # SSH auto-connect strategy: always on in rpm mode, opt-in via `--ssh` in fast mode.
            auto_ssh = ctx.ssh_enabled or (ctx.mode == "rpm")

            qemu_cmd = vm.build_command()
            logger.info(f"QEMU command: {get_printable_cmd(qemu_cmd)}")

            if auto_ssh:
                logger.info("Launching QEMU in background...")

                # Create a temporary file to capture QEMU stderr
                qemu_log = tempfile.NamedTemporaryFile(mode="w+", delete=False, suffix=".log")
                qemu_log_path = Path(qemu_log.name)
                qemu_log.close()

                boot_success = False
                try:
                    with qemu_log_path.open("w") as log_file:
                        vm.spawn(log_fd=log_file)

                    vm.verify_health()
                    logger.info(f"QEMU started (PID: {vm.proc.pid})")

                    # Wait for SSH to become available
                    if wait_for_ssh_ready(port=2222, timeout=180):
                        # Connect via SSH
                        boot_success = connect_ssh_and_wait(port=2222)
                    else:
                        raise PipelineError("SSH did not become available - VM may have failed to boot")

                finally:
                    if not boot_success and qemu_log_path.exists():
                        try:
                            err_out = qemu_log_path.read_text().strip()
                            if err_out:
                                logger.warning(f"VM crashed or SSH failed. QEMU Telemetry:\n{err_out}")
                        except OSError as e:
                            logger.warning(f"Could not read QEMU crash log at {qemu_log_path}: {e}")
                    if qemu_log_path.exists():
                        qemu_log_path.unlink()

            else:
                # Reached only in fast mode without --ssh - rpm mode is always covered by the auto_ssh branch above.
                print_phase_header(
                    "Sandbox active!\n"
                    f"Host Worktree: {Path(ctx.workspace).resolve()}\n"
                    "Mounted in guest at: /mnt/workspace"
                )

                try:
                    vm.spawn(stdin_dest=sys.stdin, stdout_dest=sys.stdout, stderr_dest=sys.stderr)
                    vm.verify_health()
                    vm.proc.wait()
                except KeyboardInterrupt:
                    logger.info("QEMU execution interrupted by user")
