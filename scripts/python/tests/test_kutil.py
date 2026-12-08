import sys
if sys.version_info >= (3, 6):
    from kutil.config import read_config_sh, get_kernel_project_package, list_files, list_specs, get_kernel_projects, get_package_archs, SrcVersion, compute_patchversion
from typing import Callable, Optional, Sequence, Tuple, Union
from kutil import pathlib_compat
from pathlib import Path
from . import support
import subprocess
import tempfile
import unittest
import shutil


KUTIL_DIR = support.kutildir()

@unittest.skipIf(sys.version_info < (3, 6), 'This code uses type annotations, python 3.6+ required to parse')
class MiscTests(unittest.TestCase):
    def test_config_sh(self) -> None:
        config = read_config_sh(KUTIL_DIR / 'rpm/krnf')
        self.assertEqual(config['variant'], '')
        self.assertEqual(config[b'variant'], b'')
        self.assertEqual(config['multibuild'], 'Yes')
        self.assertEqual(config['MULTIBUILD'], 'Yes')
        self.assertEqual(config[b'MULTIBUILD'], b'Yes')
        self.assertEqual(config['mUlTiBuIlD'], 'Yes')
        self.assertTrue('multibuild' in config)
        self.assertTrue(b'multibuild' in config)
        self.assertTrue('MULTIBUILD' in config)
        self.assertTrue(b'MULTIBUILD' in config)
        self.assertTrue('mUlTiBuIlD' in config)
        self.assertTrue(b'mUlTiBuIlD' in config)
        self.assertTrue(config._in_self(b'multibuild'))
        self.assertTrue(config._in_self(b'MULTIBUILD'))
        self.assertTrue(config._in_self('MULTIBUILD'))
        self.assertTrue(config._in_self('multibuild'))
        self.assertEqual(config.get('multibuild'), 'Yes')
        self.assertEqual(config.get('MULTIBUILD'), 'Yes')
        self.assertEqual(config.get('mUlTiBuIlD'), 'Yes')
        self.assertEqual(config.get(b'multibuild'), b'Yes')
        self.assertEqual(config.get(b'MULTIBUILD'), b'Yes')
        self.assertEqual(config.get(b'mUlTiBuIlD'), b'Yes')
        self.assertEqual(config.getboolean('multibuild'), True)
        self.assertEqual(config.getboolean(b'multibuild'), True)
        self.assertEqual(config.getboolean(b'mUlTiBuIlD'), True)
        self.assertEqual(config.getboolean('build_pdf'), False)
        self.assertEqual(config.getboolean('foobar'), False)
        self.assertFalse('foobar' in config)
        self.assertEqual(config['bugzilla_product'], 'openSUSE Tumbleweed')
        self.assertEqual(config['BUGZILLA_PRODUCT'], 'openSUSE Tumbleweed')
        self.assertEqual(config[b'bugzilla_product'], b'openSUSE Tumbleweed')
        self.assertEqual(config[b'BUGZILLA_PRODUCT'], b'openSUSE Tumbleweed')
        var_list = [b'srcversion',
                    b'variant',
                    b'compress_modules',
                    b'compress_vmlinux',
                    b'build_dtbs',
                    b'multibuild',
                    b'livepatch',
                    b'obs_project',
                    b'obs_project_arm',
                    b'obs_project_legacyx86',
                    b'obs_project_ppc',
                    b'obs_project_riscv',
                    b'obs_project_s390',
                    b'bugzilla_server',
                    b'bugzilla_product',
                    b'build_html',
                    b'build_pdf',
                    b'generate_compile_commands',
                    ]
        self.assertEqual(list(config.keys()), var_list)
        self.assertEqual(list(config.keys(str)), [v.decode() for v in var_list])
        self.assertEqual(config, read_config_sh(str(KUTIL_DIR / 'rpm/krnf').encode()))

    def test_pkg_name(self) -> None:
        self.assertEqual(get_kernel_project_package(KUTIL_DIR / 'rpm/krn'), ('SUSE:SLE-15-SP6:Update', 'kernel-source'))
        self.assertEqual(get_kernel_project_package(str(KUTIL_DIR / 'rpm/krn').encode()),
                         get_kernel_project_package(KUTIL_DIR / 'rpm/krn'))
        self.assertEqual(get_kernel_project_package(KUTIL_DIR / 'rpm/krna'), ('SUSE:SLE-15-SP6:GA', 'kernel-source-azure'))
        self.assertEqual(get_kernel_project_package(KUTIL_DIR / 'rpm/krnf'), ('openSUSE:Factory', 'kernel-source'))
        self.assertEqual(get_kernel_project_package(KUTIL_DIR / 'rpm/kgr'),
                         ('SUSE:Maintenance:9216', 'kernel-livepatch-SLE15_Update_7'))
        self.assertEqual(get_kernel_project_package(KUTIL_DIR / 'rpm/klp'),
                         ('SUSE:SLE-15-SP7:Update:Products:SLERT', 'kernel-livepatch-SLE15-SP7-RT_Update_0'))

    def test_lsspec(self) -> None:
        self.assertEqual(list_specs(KUTIL_DIR / 'rpm/krna'), ['kernel-azure', 'kernel-source-azure', 'kernel-syms-azure'])
        self.assertEqual(list_specs(str(KUTIL_DIR / 'rpm/krna').encode()), [b'kernel-azure', b'kernel-source-azure', b'kernel-syms-azure'])
        self.assertEqual(list_specs(KUTIL_DIR / 'rpm/kgr'), ['kernel-livepatch-SLE15_Update_7'])
        self.assertEqual(list_specs(str(KUTIL_DIR / 'rpm/kgr').encode()), [b'kernel-livepatch-SLE15_Update_7'])

    def test_list_files(self) -> None:
        result = [ f for f in sorted( '''
a directory/a file in a directory
a directory/another file in a directory
a directory/.a hidden file in a directory
another directory/a file in another directory
a file
another file
.a hidden file
'''.splitlines()) if len(f) > 0 ]
        self.assertEqual(list_files(KUTIL_DIR / 'dir'), result)
        self.assertEqual(list_files(str(KUTIL_DIR / 'dir').encode()), [f.encode() for f in result])

    def test_pkg_repos(self) -> None:
        self.assertEqual(get_kernel_projects(KUTIL_DIR / 'rpm/krn'), {
             'IBS': {'': 'SUSE:SLE-15-SP6:Update', 'ARM': 'openSUSE.org:openSUSE:Step:15-SP6'},
             'OBS': {'': 'SUSE:SLE-15-SP6:GA', 'ARM': 'openSUSE:Step:15-SP6'},
            })
        self.assertEqual(get_kernel_projects(str(KUTIL_DIR / 'rpm/krn').encode()),
                         get_kernel_projects(KUTIL_DIR / 'rpm/krn'))
        self.assertEqual(get_kernel_projects(KUTIL_DIR / 'rpm/krna'), {
             'IBS': {'': 'SUSE:SLE-15-SP6:GA', 'ARM': 'openSUSE.org:openSUSE:Step:15-SP6'},
             'OBS': {'': 'SUSE:SLE-15-SP6:GA', 'ARM': 'openSUSE:Step:15-SP6'},
            })
        self.assertEqual(get_kernel_projects(KUTIL_DIR / 'rpm/krnf'), {
            'IBS': {'': 'openSUSE.org:openSUSE:Factory',
                    'ARM': 'openSUSE.org:openSUSE:Factory:ARM',
                    'LEGACYX86': 'openSUSE.org:openSUSE:Factory:LegacyX86',
                    'PPC': 'openSUSE.org:openSUSE:Factory:PowerPC',
                    'RISCV': 'openSUSE.org:openSUSE:Factory:RISCV',
                    'S390': 'openSUSE.org:openSUSE:Factory:zSystems'},
            'OBS': {'': 'openSUSE:Factory',
                    'ARM': 'openSUSE:Factory:ARM',
                    'LEGACYX86': 'openSUSE:Factory:LegacyX86',
                    'PPC': 'openSUSE:Factory:PowerPC',
                    'RISCV': 'openSUSE:Factory:RISCV',
                    'S390': 'openSUSE:Factory:zSystems'},

            })
        self.assertEqual(get_kernel_projects(KUTIL_DIR / 'rpm/kgr'), {
            'IBS': {'': 'SUSE:Maintenance:9216'},
            'OBS': {},
            })
        self.assertEqual(get_kernel_projects(KUTIL_DIR / 'rpm/klp'), {
            'IBS': {'': 'SUSE:SLE-15-SP7:Update:Products:SLERT'},
            'OBS': {},
            })

    def test_package_archs(self) -> None:
        self.assertEqual(get_package_archs(KUTIL_DIR / 'rpm/krn'),
                          ['aarch64', 'armv7hl', 'armv7l', 'ppc64le', 's390x', 'x86_64'])
        self.assertEqual(get_package_archs(str(KUTIL_DIR / 'rpm/krn').encode()),
                         get_package_archs(KUTIL_DIR / 'rpm/krn'))
        self.assertEqual(get_package_archs(KUTIL_DIR / 'rpm/krna'),
                          ['aarch64', 'x86_64'])
        self.assertEqual(get_package_archs(KUTIL_DIR / 'rpm/krnf'),
                          ['aarch64', 'armv6hl', 'armv6l', 'armv7hl', 'armv7l', 'i386', 'i486', 'i586', 'i686', 'ppc64le', 'riscv64', 's390x', 'x86_64'])
        self.assertEqual(get_package_archs(KUTIL_DIR / 'rpm/krnf', ['kernel-zfcpdump']),
                          ['s390x'])
        self.assertEqual(get_package_archs(str(KUTIL_DIR / 'rpm/krnf').encode(), [b'kernel-zfcpdump']),
                         get_package_archs(KUTIL_DIR / 'rpm/krnf', ['kernel-zfcpdump']))
        self.assertEqual(get_package_archs(KUTIL_DIR / 'rpm/kgr'),
                          ['ppc64le', 'x86_64'])
        self.assertEqual(get_package_archs(KUTIL_DIR / 'rpm/klp'),
                          ['x86_64'])

    def test_srcversion(self) -> None:
        with self.assertRaises(ValueError):
            SrcVersion('foobar')
        with self.assertRaises(ValueError):
            SrcVersion('1.2.3el4')
        testdata = [
        ('1.2.3-rc4', None, {
            'version': '1',
            'patchlevel': '2',
            'sublevel': '3',
            'extraversion': '-rc4',
            }),
        ('1.2-foobar', '1.2.0-foobar', {
            'version': '1',
            'patchlevel': '2',
            'sublevel': '0',
            'extraversion': '-foobar',
            }),
        ('7.0', '7.0.0', {
            'version': '7',
            'patchlevel': '0',
            'sublevel': '0',
            'extraversion': '',
            }),
        ]
        for inp, outs, outd in testdata:
            if not outs:
                outs = inp
            sv = SrcVersion(inp)
            self.assertEqual(sv.format(), outs)
            self.assertEqual(str(sv), outs)
            self.assertEqual(dict(sv), outd)
            sb = SrcVersion(inp.encode())
            self.assertEqual(sb.format(), outs.encode())
            self.assertEqual(str(sb), outs)
            self.assertEqual(dict(sb), {k: outd[k].encode() for k in outd})

@unittest.skipIf(sys.version_info < (3, 6), 'This code uses type annotations, python 3.6+ required to parse')
class TestComputePatchversion(unittest.TestCase):

    def setUp(self) -> None:
        self.tmpdir: 'Optional[tempfile.TemporaryDirectory[str]]' = tempfile.TemporaryDirectory()
        self.base = Path(self.tmpdir.name)
        self.rpmdir = self.base / 'rpm'
        self.rpmdir.mkdir()
        self.patches_orig = Path(__file__).parent / 'kutil' / 'patchversion'
        self.patches = self.base / 'patches.suse'
        self.patches.symlink_to(self.patches_orig)
        self.packagedir = self.base / 'package'
        self.packagedir.mkdir()
        self.config_sh = self.rpmdir / 'config.sh'
        self.config_sh_pkg = self.packagedir / 'config.sh'
        self.series_conf = self.base / 'series.conf'
        self.series_conf_pkg = self.packagedir / 'series.conf'
        self.compute_orig = Path(__file__).parents[2] / 'compute-PATCHVERSION'
        self.guards_orig = Path(__file__).parents[2] / 'guards'
        self.compute_rpm = self.rpmdir / 'compute-PATCHVERSION'
        self.guards_rpm = self.rpmdir / 'guards'
        self.compute_pkg = self.packagedir / 'compute-PATCHVERSION'
        self.guards_pkg = self.packagedir / 'guards'

    def tearDown(self) -> None:
        if self.tmpdir is not None:
            self.tmpdir.cleanup()
            self.tmpdir = None

    def run_pipeline(self, cmd: Sequence[Union[str, Path]], cwd: Union[str, Path], expect_error: bool = False) -> 'Tuple[subprocess.Popen[bytes], bytes, bytes]':
        pipe = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, cwd=cwd)
        out, err = pipe.communicate()
        if err and not expect_error:
            print(cmd, err)
        return pipe, out, err

    def run_test(self, test_fn: 'Callable[[subprocess.Popen[bytes], bytes, bytes], None]', expect_error: bool = False) -> None:
        self.compute_rpm.symlink_to(self.compute_orig)
        self.guards_rpm.symlink_to(self.guards_orig)
        test_fn(*self.run_pipeline([self.compute_rpm], self.base, expect_error))
        shutil.copy(self.compute_orig, self.compute_pkg)
        shutil.copy(self.guards_orig, self.guards_pkg)
        try:
            shutil.copy(self.config_sh, self.config_sh_pkg)
        except FileNotFoundError:
            None
        try:
            shutil.copy(self.series_conf, self.series_conf_pkg)
        except FileNotFoundError:
            None
        test_fn(*self.run_pipeline([self.compute_pkg, '--patches', self.base], self.packagedir, expect_error))

    def test_compute_fn_no_config(self) -> None:
        self.series_conf.write_text('''
patches.suse/sublevel_4 # change sublevel
''')
        with self.assertRaisesRegex(FileNotFoundError, 'config[.]sh'):
            ver = compute_patchversion(self.rpmdir, self.base, self.base)

    def test_compute_fn_no_series(self) -> None:
        self.config_sh.write_text('SRCVERSION=1.2')
        with self.assertRaisesRegex(RuntimeError, 'series[.]conf'):
            ver = compute_patchversion(self.rpmdir, self.base, self.base)

    def test_compute_fn_missing_patch(self) -> None:
        self.config_sh.write_text('SRCVERSION=1.2')
        self.series_conf.write_text('''
patches.suse/no_such.patch
''')
        with self.assertRaisesRegex(RuntimeError, 'no_such[.]patch'):
            ver = compute_patchversion(self.rpmdir, self.base, self.base)

    def test_compute_fn(self) -> None:
        self.config_sh.write_text('SRCVERSION=1.2')
        self.series_conf.write_text('''
patches.suse/sublevel_4 # change sublevel
''')
        ver = compute_patchversion(self.rpmdir, self.base, self.base)
        self.assertEqual(b'1.2.4', ver.format())
        self.assertEqual('1.2.4', str(ver))

    def test_empty(self) -> None:
        def test_fn(pipe: 'subprocess.Popen[bytes]', out: bytes, err: bytes) -> None:
            self.assertNotEqual(0, pipe.returncode)
            self.assertEqual(b'', out.strip())
            self.assertTrue(b'config.sh' in err)
        self.run_test(test_fn, True)

    def test_no_series(self) -> None:
        self.config_sh.write_text('SRCVERSION=1.2')

        def test_fn(pipe: 'subprocess.Popen[bytes]', out: bytes, err: bytes) -> None:
            self.assertNotEqual(0, pipe.returncode)
            self.assertEqual(b'', out.strip())
            self.assertTrue(b'series.conf' in err)
        self.run_test(test_fn, True)

    def test_nonexistent_patch(self) -> None:
        self.config_sh.write_text('SRCVERSION=1.2-rc3')
        self.series_conf.write_text('''
patches.suse/no_such.patch
''')

        def test_fn(pipe: 'subprocess.Popen[bytes]', out: bytes, err: bytes) -> None:
            self.assertNotEqual(0, pipe.returncode)
            self.assertEqual(b'', out.strip())
            self.assertTrue(b'no_such.patch' in err)
        self.run_test(test_fn, True)

    def test_empty_series(self) -> None:
        self.config_sh.write_text('SRCVERSION=1.2')
        self.series_conf.write_text('')

        def test_fn(pipe: 'subprocess.Popen[bytes]', out: bytes, err: bytes) -> None:
            self.assertEqual(0, pipe.returncode)
            self.assertEqual(b'1.2.0', out.strip())
            self.assertEqual(b'', err)
        self.run_test(test_fn)

    def test_noextra(self) -> None:
        self.config_sh.write_text('SRCVERSION=1.2-rc3')
        self.series_conf.write_text('''
patches.suse/no_extraversion.diff
''')

        def test_fn(pipe: 'subprocess.Popen[bytes]', out: bytes, err: bytes) -> None:
            self.assertEqual(0, pipe.returncode)
            self.assertEqual(b'1.2.0', out.strip())
            self.assertEqual(b'', err)
        self.run_test(test_fn)

    def test_commented(self) -> None:
        self.config_sh.write_text('SRCVERSION=1.2')
        self.series_conf.write_text('''
# patches.suse/sublevel_4
''')

        def test_fn(pipe: 'subprocess.Popen[bytes]', out: bytes, err: bytes) -> None:
            self.assertEqual(0, pipe.returncode)
            self.assertEqual(b'1.2.0', out.strip())
            self.assertEqual(b'', err)
        self.run_test(test_fn)

    def test_guarded(self) -> None:
        self.config_sh.write_text('SRCVERSION=1.2')
        self.series_conf.write_text('''
+unused patches.suse/sublevel_4
''')

        def test_fn(pipe: 'subprocess.Popen[bytes]', out: bytes, err: bytes) -> None:
            self.assertEqual(0, pipe.returncode)
            self.assertEqual(b'1.2.0', out.strip())
            self.assertEqual(b'', err)
        self.run_test(test_fn)

    def test_sublevel(self) -> None:
        self.config_sh.write_text('SRCVERSION=1.2')
        self.series_conf.write_text('''
patches.suse/sublevel_4 # change sublevel
''')

        def test_fn(pipe: 'subprocess.Popen[bytes]', out: bytes, err: bytes) -> None:
            self.assertEqual(0, pipe.returncode)
            self.assertEqual(b'1.2.4', out.strip())
            self.assertEqual(b'', err)
        self.run_test(test_fn)

    def test_not_patches(self) -> None:
        self.config_sh.write_text('SRCVERSION=1.2')
        self.series_conf.write_text('''
patches.suse/sublevel_4_before
patches.suse/sublevel_4_after
''')

        def test_fn(pipe: 'subprocess.Popen[bytes]', out: bytes, err: bytes) -> None:
            self.assertEqual(0, pipe.returncode)
            self.assertEqual(b'1.2.0', out.strip())
            self.assertEqual(b'', err)
        self.run_test(test_fn)
