"""kernel-sandbox: boot a kernel-source commit in a QEMU VM"""
import sys

MIN_PYTHON = (3, 11)


def check_python_version(version_info=None):
    """Exit politely when running on an unsupported python."""
    version_info = sys.version_info if version_info is None else version_info
    if tuple(version_info[:2]) >= MIN_PYTHON:
        return
    min_py = f"{MIN_PYTHON[0]}.{MIN_PYTHON[1]}"
    min_pkg = f"python{MIN_PYTHON[0]}{MIN_PYTHON[1]}"
    sys.stderr.write(
        f"Sorry, kernel-sandbox does not support python {version_info[0]}.{version_info[1]} - "
        f"python {min_py} or newer is required.\n"
        f"Please run it with a newer interpreter (ex: 'python{min_py} kernel-sandbox ...' on SLE15,\n"
        f"after 'zypper in {min_pkg} {min_pkg}-PyYAML {min_pkg}-pygit2').\n"
    )
    sys.exit(1)


check_python_version()
