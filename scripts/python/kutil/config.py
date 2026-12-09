#!/usr/bin/python3
"""
Synopsis: determine the current kernel source version from a series of patches
          as being referenced from series.conf

Usage: {appname} [-hVp:]
       -h, --help           this message
       -V, --version        print version and exit
       -p, --patches dir    directory, where patches.* reside, referenced in
                            series.conf [default: '{patchdir}']
                            series.conf is read from . and config.sh from
                            the directory from which {appname} is executed

Description:
The executable part of this script replaces the old compute-PATCHVERSION.sh
script. It is expected to be executed in the kernel-source base folder, e.g.:

        ./rpm/compute-PATCHVERSION.py

Otherwise provide the --patches argument with the preferred base directory.

This file is typically a symlink to ../scripts/python/kutil/config.py.

It fetches the kernel source version from config.sh, then parses the
./series.conf file, collecting all patch files, and tracks any changes of the
top level Makefile to the four version defining symbols: VERSION, PATCHLEVEL,
SUBLEVEL, and EXTRAVERSION. The result should consitute the latest kernel
patch level.

Version: {version}
Copyright: (c)2026 by {company}
Author: {author}
License: {license}
"""

import sys
if sys.version_info < (3, 6):
    raise RuntimeError('python 3.6 or later required')

#
# vim:set et ts=8 sw=4:
#
# disable some pylint noise
# pylint: disable=line-too-long, missing-function-docstring, unspecified-encoding
# pylint: disable=consider-using-f-string, consider-using-sys-exit

from typing import cast, Any, Dict, Generic, Iterable, Iterator, List, Mapping, NamedTuple, NoReturn, Optional, TypeVar, Sequence, Tuple, Union
if sys.version_info >= (3, 13):
    from typing import TypeIs
else:
    try:
        from typing_extensions import TypeIs
    except:
        None
if sys.version_info >= (3, 15):
    from typing import TypeForm
else:
    try:
        from typing_extensions import TypeForm
    except:
        None
from os import PathLike
import configparser
import subprocess
import shlex
import re
import os

# some commonly used functions

T = TypeVar('T')
BytesStr = TypeVar('BytesStr', str, bytes)
PathSpec = Union['PathLike[BytesStr]', BytesStr]
AnyPathSpec = Union[bytes, str, 'PathLike[bytes]', 'PathLike[str]']
try:
    from _typeshed import SupportsKeysAndGetItem
    DSI = Union[SupportsKeysAndGetItem[BytesStr, BytesStr], Iterable[Tuple[BytesStr, BytesStr]]]
except:
    DSI = Union[Mapping[BytesStr, BytesStr], Iterable[Tuple[BytesStr, BytesStr]]]  # type: ignore[misc]

def path_is_bytes(p: AnyPathSpec) -> 'TypeIs[Union[PathLike[bytes], bytes]]':
    return isinstance(p, bytes) or (isinstance(p, PathLike) and isinstance(os.fspath(p), bytes))

def path_join_str(p: PathSpec[BytesStr], f: str) -> BytesStr:
    return os.path.join(p, f.encode() if path_is_bytes(p) else f)

def path_to_str(p: Optional[AnyPathSpec]) -> Optional[str]:
    a = os.fspath(p) if isinstance(p, PathLike) else p
    return a.decode(errors='replace') if isinstance(a, bytes) else a

def uniq(lst: Sequence[T]) -> Sequence[T]:
    # fairly slow but does not require any special property of elements nor ordered dictionaries
    return [x for i, x in enumerate(lst) if i == lst.index(x)]

def init_repo(tmpdirname: str, repo: str, branch: str) -> str:
    subprocess.check_call(['git', 'init', '-q', '--object-format=sha256', '-b', branch, repo], cwd=tmpdirname)
    return os.path.join(tmpdirname, repo)

def get_source_timestamp(directory: str) -> str:
    with open(os.path.join(directory, 'source-timestamp'), 'r') as fd:
        source_timestamp = fd.read().splitlines()
    return '\n'.join(source_timestamp[1:] + [source_timestamp[0]])

def list_files(directory: PathSpec[BytesStr]) -> Sequence[BytesStr]:
    directory = os.fspath(directory)
    if len(directory) > 1:
        directory = directory.rstrip(b'/' if isinstance(directory, bytes) else '/')
    result = []
    for root, _, filenames in os.walk(directory):
        for f in filenames:
            result.append(os.path.join(root, f)[len(directory)+1:])
    return sorted(result)

def list_specs(directory: PathSpec[BytesStr]) -> Sequence[BytesStr]:
    ext = b'.spec' if path_is_bytes(directory) else '.spec'
    return [f[0:-len(ext)] for f in list_files(directory) if f.endswith(ext)]

def read_source_timestamp(directory: PathSpec[BytesStr]) -> Mapping[str, str]:
    file = path_join_str(directory, 'source-timestamp')
    cp = configparser.ConfigParser(delimiters=(':'), interpolation=None)
    with open(file, 'r') as fd:
        cp.read_string('[section]\nDate: ' + fd.read())
    config = cp['section']
    return config

class SrcVersion(Generic[BytesStr]):
    """Class, defining a source code version, allows parsing from string, updating single values
    and returns the resulting version as string repr"""
    def __init__(self, version_str: BytesStr):
        self.is_bytes = isinstance(version_str, bytes)
        self.version: BytesStr = cast(BytesStr, b'0' if self.is_bytes else '0')
        self.patchlevel: BytesStr = cast(BytesStr, b'0' if self.is_bytes else '0')
        self.sublevel: BytesStr = cast(BytesStr, b'0' if self.is_bytes else '0')
        self.extraversion: BytesStr = cast(BytesStr, b'' if self.is_bytes else '')
        self._partlist = ('version', 'patchlevel', 'sublevel', 'extraversion')
        re_str = r'''
            ^                           # Start of line
            (?P<version>\d+)            # Required: version number
            \.                          # Required: version dot
            (?P<patchlevel>\d+)         # Required: patchlevel number
            (?:                         # Start of non-capturing group
                \.(?P<sublevel>\d+)     # Optional: sublevel number
            )?                          # End of group
            (?P<extraversion>-.*)?      # Optional: extra version
            $                           # End of line
        '''
        match = re.match(re.compile(cast(BytesStr, re_str.encode() if self.is_bytes else re_str), re.VERBOSE),
                         version_str)
        if not match:
            raise ValueError('Invalid version str: {!r}. Expecting X[.Y][.Z][-extra]'.format(version_str))
        for part in self._partlist:
            value: BytesStr = match.group(part)
            if value is not None:
                self.update(part, value)

    def update(self, part:str, value:BytesStr) -> None:
        """Update a specific version component to a new value"""
        if part in self._partlist:
            setattr(self, part, value)

    def format(self) -> BytesStr:
        return cast(BytesStr,
                    (b'%(version)b.%(patchlevel)b.%(sublevel)b%(extraversion)b' if self.is_bytes else
                     '%(version)s.%(patchlevel)s.%(sublevel)s%(extraversion)s'
               )) % CaseInsensitiveDict(**self.__dict__)

    def __str__(self) -> str:
        # here mypy complains about redundant cast but complains about wrong method without a cast
        return cast(bytes, self.format()).decode() if self.is_bytes else cast(str, self.format())  # type: ignore[redundant-cast]

    def __iter__(self) -> Iterator[Tuple[str, BytesStr]]:
        for index, item in self.__dict__.items():
            if index in self._partlist:
                yield index, item

class IteratorBytesAsStr(Iterator[str]):
    def __init__(self, it: Iterator[bytes]):
        self.it = it

    def __iter__(self) -> Iterator[str]:
        return self

    def __next__(self) -> str:
        return self.it.__next__().decode()

class IterableBytesAsStr(Iterable[str]):
    def __init__(self, it: Iterable[bytes]):
        self.it = it

    def __iter__(self) -> Iterator[str]:
        return IteratorBytesAsStr(self.it.__iter__())


# The inheritance from dict does not work all that well
class CaseInsensitiveDict(Dict[Union[bytes, str], bytes]):
    def ein(self, thing: Union[bytes, str]) -> bytes:
        return thing.encode() if isinstance(thing, str) else thing

    def __init__(self, *args: DSI[BytesStr], **kwargs: BytesStr):
        self.update(*args, **kwargs)

    def __getitem__(self, key: BytesStr) -> BytesStr:  # type: ignore[override]
        res = super().__getitem__(self.ein(key).lower())
        return res.decode() if isinstance(key, str) else res

    def __setitem__(self, key: BytesStr, value: BytesStr) -> None:  # type: ignore[override]
        return super().__setitem__(self.ein(key).lower(), self.ein(value))

    def __contains__(self, key: Any) -> bool:
        return (isinstance(key, str) or isinstance(key, bytes)) and super().__contains__(self.ein(key).lower())

    def _in_self(self, key: Any) -> bool:
        return key in self

    # https://github.com/python/mypy/issues/3737
    def get(self, key: BytesStr, default: T = None) -> Union[BytesStr, T]:  # type: ignore[assignment,override]
        if self.__contains__(key):
            return self[key]
        else:
            return default

    def update(self, *args: DSI[BytesStr], **kwargs: BytesStr) -> None:  # type: ignore[override]
        for k, v in cast(Dict[BytesStr, BytesStr], dict(*args, **kwargs)).items():
            self[k] = v

    # https://github.com/python/mypy/issues/3737
    def keys(self, t: 'TypeForm[BytesStr]' = bytes) -> Iterable[BytesStr]:  # type: ignore[assignment,override]
        return cast(Iterable[BytesStr], super().keys() if t is bytes else
                    IterableBytesAsStr(cast(Iterable[bytes], super().keys())))

    def getboolean(self, key: BytesStr) -> bool:
        k = self.ein(key)
        value = self.get(k)
        if value is None:
            return False
        if value.isdigit():
            if int(value) == 0:
                return False
            return True
        if value.lower() in [b'y', b'yes', b't', b'true']:
            return True
        if value.lower() in [b'n', b'no', b'f', b'false']:
            return False
        raise ValueError('Do not know how to interpret "%r" as boolean' % (value,))

    def getversion(self, key: BytesStr) -> SrcVersion[BytesStr]:
        return SrcVersion(self.get(key))

def read_config_sh(package_tar_up_dir: PathSpec[BytesStr]) -> CaseInsensitiveDict:
    """Parse config.sh file and return a dict with key value pairs"""
    config_sh = path_join_str(package_tar_up_dir, 'config.sh')
    with open(config_sh, 'rb') as f:
        data = f.read()
    return read_config_sh_data(data, config_sh)

def read_config_sh_data(data: Union[bytes, str], filename: Optional[AnyPathSpec] = None) -> CaseInsensitiveDict:
    config = CaseInsensitiveDict()
    lnnr = 0
    # shlex only works with strings
    decoded_data = data.decode(errors='replace') if isinstance(data, bytes) else data
    for line in decoded_data.splitlines():
        lnnr += 1
        line = line.strip()
        if not line or line.startswith('#'):
            continue

        if '=' in line:
            key, raw_value = line.split('=', 1)
            key = key.strip()
            # shlex removes the outer quotation marks cleanly
            parsed_tokens = shlex.split(raw_value)
            value = parsed_tokens[0] if parsed_tokens else ""
            config[key] = value
        else:
            raise ValueError('line {} malformed in {}: "{}"'.format(lnnr, path_to_str(filename), line))

    return config

def get_kernel_project_package(package_tar_up_dir: PathSpec[BytesStr]) -> Tuple[str, str]:
    rpm_config = read_config_sh(package_tar_up_dir)
    if 'ibs_project' in rpm_config:
        project = rpm_config.get('ibs_project')
    else:
        project = rpm_config.get('obs_project')
    if 'variant' in rpm_config:
        return (project, 'kernel-source' + rpm_config.get('variant'))
    # kgraft patches have only one spec file, use file list
    lst: Sequence[BytesStr] = list_specs(package_tar_up_dir)
    assert len(lst) == 1
    specname = lst[0].decode() if path_is_bytes(package_tar_up_dir) else lst[0]
    assert '/' not in specname
    return (project, specname)

def get_kernel_projects(package_tar_up_dir: PathSpec[BytesStr]) -> Mapping[str, Mapping[str, str]]:
    rpm_config = read_config_sh(package_tar_up_dir)
    ibs_projects: Dict[str, str] = {}
    obs_projects: Dict[str, str] = {}
    for var in sorted(rpm_config.keys(str)):
        suffix = var[len('ibs_project_'):].upper()
        if var.startswith('ibs_project'):
            ibs_projects[suffix] = rpm_config[var]
        if var.startswith('obs_project'):
            obs_projects[suffix] = rpm_config[var]
            if suffix not in ibs_projects:  # sorted so that IBS comes first
                ibs_projects[suffix] = 'openSUSE.org:' + rpm_config[var]
    return {'IBS': ibs_projects, 'OBS': obs_projects}

# While the sources do contain config.conf the tar-up can produce sources
# for fewer architectures than specified in config.conf when using -a
# option (ie. disable some architectures)
# The architectures to build for have to be read from the spec file
# ExclusiveArch tags as a result. While not every spec file may have one
# for all binary packages the tag is generated based on the list of
# architectures for which the config is enabled.
# In general the tag coulld be wrapped as e-mail headers can but we only
# need to support spec files generated from kernel spec file templates in
# which the list of architectures is always on one line.
# Multiple ExclusiveArgs tags may exist because of repository conditionals.
# Dummy architectures like do_not_build or noarch are not provided by
# repositories and do not affect the repository selection.
def get_package_archs(package_tar_up_dir: PathSpec[BytesStr], limit_packages: Optional[Sequence[BytesStr]] = None) -> Iterable[str]:
    ext: BytesStr = b'.spec' if path_is_bytes(package_tar_up_dir) else '.spec'
    prefix: BytesStr = b'kernel-' if path_is_bytes(package_tar_up_dir) else 'kernel-'
    limit_packages = limit_packages if limit_packages is not None else []
    limit_packages = [ spec if spec.endswith(ext) else spec + ext for spec in limit_packages ]
    limit_packages = limit_packages + [ prefix + spec for spec in limit_packages ] # limit-packages fuzzing, this may need to go to caller
    lst = list_files(package_tar_up_dir)
    lst = [f for f in lst if f.endswith(ext)]
    tag = 'ExclusiveArch:'.lower()
    archs = []
    for spec in lst:
        if limit_packages and spec not in limit_packages:
            continue
        with open(os.path.join(package_tar_up_dir, spec), 'r') as f:
            for l in f.read().splitlines():
                if l.lower().startswith(tag):
                    l = l[len(tag):]
                    # limit expansion to what can realistically be expected in OBS project configuration
                    # local rpm may have different ideas or be completely unavailable, use fixed expansion
                    l = l.replace('%ix86', 'i386 i486 i586 i686')
                    l = l.replace('%arm', 'armv6l armv6hl armv7l armv7hl')
                    l = l.replace('\t', ' ').strip()
                    assert '%' not in l  # will need to do more macro expansion otherwise
                    archs += l.split(' ')
    return sorted(list(set(archs)))

# here starts the new compute-PATCHVERSION.py implementation

def parse_series_conf(patchdir: PathSpec[BytesStr], series_conf: AnyPathSpec) -> Sequence[BytesStr]:
    """Parse the series.conf file, taking guards into account, and return a list of patch files"""
    # Use grep to extract patch file names from series.conf.
    # In a plain quilt series file the non-whitespace thing at the start of a line that is not a comment is
    # a patch filename. However, the series.conf in kernel-source may contain 'guards'. While complex semantic
    # of guards was supported in the past in practice guards are alos comments.
    # Ignore anything that does not look like a patch filename.
    pipe = subprocess.Popen(['grep', '-o', '^[ \t]*patches[.][^ \t#]*', series_conf],
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    patches, errors = pipe.communicate()
    if pipe.returncode == 2:
        raise RuntimeError('%r\n%r' % (pipe.args, errors))
    # The resulting patch filenames can be prefixed with whitespace.
    # However, they are fed to xargs which splits on whitespace conveniently stripping the leading whitespace
    # from the patch filenames. This alleviates the need to ever touch the buffer from python
    pipe = subprocess.Popen(['xargs', 'grep', '-lE', '^[+][+][+][^/]+/Makefile'],
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, cwd=patchdir)
    output, errors = pipe.communicate(input=patches)
    if errors:  # The return value from xargs grep is fairly meaningless but stderr should be empty
        raise RuntimeError('%r\n%r' % (pipe.args, errors))

    # while path_is_bytes is a type guard the saved result is_bytes no longer is which requires the cast below
    is_bytes = path_is_bytes(patchdir)
    patchlist: Sequence[BytesStr] = [cast(BytesStr, p if is_bytes else p.decode()) for p in output.splitlines()]
    return patchlist

class VarChange(NamedTuple):
    variable: str
    value: bytes

def parse_makefiles(diff_text: bytes) -> Iterable[VarChange]:
    """Locate changes to the toplevel Makefile in a unified diff file
    return applied changesets to the linux kernel version variables"""
    # match top level Makefile
    makefile_target = re.compile(rb'''
        ^                   # Anchor a start of line
        (---|\+\+\+)        # Match either +++ or ---
        \s+                 # Skip blinks
        (?P<path>[^\/]+/Makefile)   # Extract Makefile with single slash
        ( |\t|$)            # May end in a blank, tab or end of line
    ''', re.VERBOSE)
    # match variable change pattern
    var_pattern = re.compile(rb'''
        ^                   # Anchor at start of line
        \+                  # Required: we care about additions ('+') only
        \s*                 # Skip optional blanks
        (?P<key>VERSION|PATCHLEVEL|SUBLEVEL|EXTRAVERSION)   # Required: key value is one of these
        \s*=\s*             # Required: assignment with optional blanks
        (?P<value>.*)       # Required: any value, even an empty one
    ''', re.VERBOSE)

    in_makefile = False
    changes = []

    for line in diff_text.splitlines():
        if line.startswith((b'--- ', b'+++ ')):
            in_makefile = bool(makefile_target.match(line))

        if not in_makefile:
            continue

        if line.startswith((b' ', b'@@')):
            continue

        # extract version variable changes
        match = var_pattern.match(line)
        if match:
            changes.append(
                VarChange(
                    # which variable (and avoid shouting loudly)
                    variable = match.group('key').lower().decode(),
                    # added (new) or removed (old) value
                    value = match.group('value').strip(),
                )
            )

    return changes

ABytesStr = TypeVar('ABytesStr', str, bytes)
BBytesStr = TypeVar('BBytesStr', str, bytes)

def compute_patchversion(bindir: PathSpec[ABytesStr], rpmdir: PathSpec[BBytesStr], patchdir: PathSpec[BytesStr]) -> SrcVersion[bytes]:
    """Compute patchversion from config.sh, series.conf and patch files"""
    if not os.path.isdir(patchdir):
        raise FileNotFoundError('patch directory {} not found'.format(path_to_str(patchdir)))

    # fetch key, value pairs from config.sh
    config = read_config_sh(bindir)

    # determine kernel base source code version
    src_version = config.getversion(b'srcversion')

    # fetch patch files from series.conf
    series_conf = path_join_str(rpmdir, 'series.conf')
    patches: Sequence[BytesStr] = parse_series_conf(patchdir, series_conf)

    # collect top level Makefile changesets from patch files
    changes = []
    for patch in patches:
        patch = os.path.join(patchdir, patch)
        with open(patch, 'rb') as f:
            patch_data = f.read()
            changeset = parse_makefiles(patch_data)
            if changeset:
                changes.append(changeset)

    # iterate over all changesets, and apply them
    for changeset in changes:
        for ch in changeset:
            src_version.update(ch.variable, ch.value)

    return src_version

if __name__ == "__main__":
    import sys
    import getopt
    import signal

    __version__ = '0.1'
    __company__ = 'SUSE LLC'
    __author__ = 'Hans-Peter Jansen <hp.jansen@suse.com>'
    __license__ = 'GNU GPL v2 - see http://www.gnu.org/licenses/gpl2.txt for details'

    class gpar:
        """Global parameter class"""
        appdir, appname = os.path.split(sys.argv[0])
        if appdir == '.':
            appdir = os.getcwd()
        pid = os.getpid()
        version = __version__
        company = __company__
        author = __author__
        license = __license__
        rpmdir = '.'
        patchdir = '.'

    def stdout(*msg: str) -> None:
        print(*msg, file = sys.stdout, flush = True)

    def stderr(*msg: str) -> None:
        print(*msg, file = sys.stderr, flush = True)

    def exit(ret: int = 0, msg: Optional[Any] = None, usage: bool = False) -> NoReturn:
        """Terminate process with optional message and usage"""
        if msg:
            stderr('{}: {}'.format(gpar.appname, msg))
        if usage:
            stderr(__doc__.format(**gpar.__dict__))
        sys.exit(ret)

    def main(argv: Optional[Sequence[str]] = None) -> int:
        """Command line interface and console script entry point."""
        if argv is None:
            argv = sys.argv[1:]

        try:
            optlist, _ = getopt.getopt(argv, 'hVvp:',
                ('help', 'version', 'verbose', 'patches=')
            )
        except getopt.error as msg:
            exit(1, msg, True)

        for opt, par in optlist:
            if opt in ('-h', '--help'):
                exit(usage = True)
            elif opt in ('-V', '--version'):
                exit(msg = 'version {}'.format(gpar.version))
            elif opt in ('-p', '--patches'):
                gpar.patchdir = par

        # ignore broken pipe errors (SIGPIPE)
        signal.signal(signal.SIGPIPE, signal.SIG_DFL)

        try:
            stdout(str(compute_patchversion(gpar.appdir, gpar.rpmdir, gpar.patchdir)))
            return 0
        except (ValueError, IOError, OSError, RuntimeError) as exc:
            stderr('Sorry, we hit a snag: {}'.format(exc))
            return 1
        except KeyboardInterrupt:
            return 3    # SIGQUIT

    sys.exit(main())
