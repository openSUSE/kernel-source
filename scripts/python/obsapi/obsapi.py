from kutil.config import get_kernel_projects, get_package_archs
import xml.etree.ElementTree as ET
from obsapi.api import APIError
from obsapi import api
import http.cookiejar
import configparser
import urllib.parse
import subprocess
import tempfile
import base64
import types
import time
import bz2
import sys
import re
import os

if not hasattr(ET, 'indent'):  # should be available since python 3.9
    import ETindent
    ET.indent = ETindent.indent

if sys.version_info < (3, 11):
    def PkgRepo(api, org, repo, branch=None, commit=None, subdir=None):
        return types.SimpleNamespace(api=api, org=org, repo=repo, branch=branch, commit=commit, subdir=subdir)
else:
    from dataclasses import dataclass
    @dataclass
    class PkgRepo:
        api: str
        org: str
        repo: str
        branch: str | None = None
        commit: str | None = None
        subdir: str | None = None

def expand_home(path):
    if path.startswith('~/'):
        path = os.environ['HOME'] + path[1:]
    return path

def is_git_sha(txt):
    return (len(txt) == 64 or len(txt) == 40) and re.fullmatch('(?ai)[a-f0-9]*', txt)

def only_first_element(seq):
    if not seq or len(seq) == 1:
        return seq[0] if seq else None
    raise RuntimeError('At most one element expected: %s' % (repr(seq), ))

def process_scmsync(sync_text):
    if sync_text is None:
        return sync_text
    sync = urllib.parse.urlparse(sync_text)
    assert sync.scheme == 'https'
    assert sync.netloc in ['src.suse.de', 'src.opensuse.org']
    query = urllib.parse.parse_qs(sync.query)
    for k in query.keys():
        if k not in ['enforce_bcntsynctag', 'subdir', 'trackingbranch']:
            raise RuntimeError('In scmsync %s: unexpected query parameter %s' % (repr(sync), k))
    query.pop('enforce_bcntsynctag', None)  # Ignore irrelevant query parameter
    subdir = only_first_element(query.pop('subdir', None))
    branch = only_first_element(query.pop('trackingbranch', None))
    if branch:
        if sync.fragment:
            if not is_git_sha(sync.fragment):
                raise RuntimeError('In scmsync %s: expected commit sha as URL fragment, got %s' % (repr(sync), sync.fragment))
            commit = sync.fragment
        else:
            commit = None
    else:
        if is_git_sha(sync.fragment):
            commit = sync.fragment
        else:
            branch = sync.fragment
            commit = None
    if not branch and not commit:
        raise RuntimeError('In scmsync %s: Neither branch nor commit specified' % (repr(sync), ))
    path_components = sync.path.split('/')
    if len(path_components) != 3 or path_components[0] != '':
        raise RuntimeError('In scmsync %s: Invalid repository path %s' % (repr(sync), sync.path))
    _, org, repo = path_components
    return PkgRepo(sync.scheme + '://' + sync.netloc, org, repo, branch, commit, subdir)

class OBSAPI(api.API):
    def __init__(self, URL, logfile=None, config=None, cookiejar=None, ca=None):
        self.config = config
        URL = URL.rstrip('/')
        self.url = URL
        self.get_token(cookiejar)
        super().__init__(URL, logfile, ca)

    def get_token(self, cookiejar):
        if self.config == None:
            configs = [os.environ['HOME'] + '/.oscrc', os.environ['HOME'] + '/.config/osc/oscrc']
            for config in configs:
                if os.path.exists(config):
                    self.config = config
                    break
            if not self.config:
                raise RuntimeError('Could not find an osc configuration file in ' + ' '.join(configs))
        if not cookiejar:
            cookiejar = os.environ['HOME'] + '/.local/state/osc/cookiejar'
        self.cookiejar = http.cookiejar.LWPCookieJar(cookiejar)
        try:
            self.cookiejar.load()
        except FileNotFoundError:
            pass
        except Exception as e:
            raise RuntimeError('Error loading cookies: ' + cookiejar + ': ' + str(e))
        cp = configparser.ConfigParser(delimiters=('=', ':'), interpolation=None)
        try:
            cp.read(self.config)
        except (FileNotFoundError, PermissionError, UnicodeError, configparser.Error) as e:
            raise RuntimeError('Error loading osc configuration file ' + self.config + ' : ' + str(e))
        try:
            config_section = [sec for sec in cp.sections() if sec.rstrip('/') == self.url][0]
        except IndexError:
            raise RuntimeError('No configuration for API ' + self.url + ' in ' + self.config)
        config = cp[config_section]
        self.user = config.get('user', None)
        if not self.user:
            raise RuntimeError('No username found for API ' + self.url + ' in ' + self.config)
        self.sshkey = None
        self.passw = None
        if 'sshkey' in config:
            self.sshkey = config['sshkey']
            self.sshkey = expand_home(self.sshkey)
            self.sshkey = os.path.join(expand_home('~/.ssh'), self.sshkey)  # python curious path join semantic
            if not os.path.exists(self.sshkey):
                raise RuntimeError('Key file does not exist ' + self.sshkey)
            return
        passx = None
        cmc = config.get('credentials_mgr_class', None)
        if 'passx' in config:
            passx = config['passx']
        elif 'pass' in config and cmc == 'osc.credentials.ObfuscatedConfigFileCredentialsManager':
            passx = config['pass']
        if passx:
            passw = bz2.decompress(base64.standard_b64decode(passx)).decode()
        else:
            passw = config.get('pass', None)
        if not passw:
            if 'keyring' in config or 'gnome_keyring' in config or cmc == 'osc.credentials.KeyringCredentialsManager:keyring.backends.SecretService.Keyring':
                assert self.url.startswith('https://')
                host = self.url[       len('https://'):]
                passw = subprocess.check_output(['secret-tool', 'lookup', 'service', host, 'username', self.user])
                assert len(passw) > 0
                passw = passw.decode()
            else:
                raise RuntimeError('No password found for API ' + self.url + ' in ' + self.config +'. Authentication type ' + str(cmc) + ' not supported.')
        self.passw = passw

    def ssh_signature(self, created, user, sshkey, realm):
        with tempfile.TemporaryDirectory() as td:
            fn = os.path.join(td, 'data')
            with open(fn, 'w') as f:
                f.write('(created): ' + str(created))
            for _ in range(0,3):
                try:
                    subprocess.check_call(['ssh-keygen', '-Y', 'sign', '-f', sshkey, '-n', realm, '-q', fn])
                    break
                except subprocess.CalledProcessError as e:
                    print(e, file=sys.stderr)
            try:
                with open(fn + '.sig', 'r') as f:
                    sig = f.read().splitlines()
            except FileNotFoundError:
                raise RuntimeError('Failed to create a SSH signature')
            if sig[0] != '-----BEGIN SSH SIGNATURE-----' or sig[-1] != '-----END SSH SIGNATURE-----':
                raise RuntimeError('Failed to create a SSH signature')
        sig = ''.join(sig[1:-1])
        sig = base64.standard_b64encode(base64.b64decode(sig.encode(), validate=True)).decode()
        sig = 'keyId="%s",algorithm="ssh",headers="(created)",created=%i,signature="%s"' % (user, created, sig)
        return sig

    def auth_header(self, wwwa):
        if self.sshkey and wwwa.get('Signature', {}):
            wwwa = wwwa.get('Signature', {})
            if 'realm' not in wwwa:
                raise RuntimeError('No realm received for SSH authentication')
            sig = self.ssh_signature(int(time.time()), self.user, self.sshkey, wwwa['realm'])
            return {'Authorization' : 'Signature ' + sig }
        if self.passw and wwwa.get('Basic', {}):
            wwwa = wwwa.get('Basic', {})
            if 'realm' not in wwwa:
                raise RuntimeError('No realm received for basic authentication')
            return {'Authorization' : 'Basic ' + base64.standard_b64encode((self.user + ':' + self.passw).encode()).decode()}
        raise RuntimeError('Authentication required but no usable credentials found\nRequested authorizarion: ' + str(dict(wwwa)) +
                           '\nAvailable credentials:  password: ' + str(not not self.passw) + '  SSH key: ' + str(not not self.sshkey))

    def check_login(self):
        # This redirects creating 3 requests when not authenticated,
        # checking the relevant combinations of cookies and authentication
        r = self.get('/')
        return r

    def group_exists(self, group):
        return self.check_exists('/'.join(['/group', group]))

    def user_exists(self, user):
        return self.check_exists('/'.join(['/person', user]))

    def project_exists(self, project):
        return self.check_exists('/'.join(['/source', project, '_meta']))

    def create_project(self, project, meta, conf):
        self.check_put('/'.join(['/source', project, '_meta?force=1']), headers={'Content-type': 'application/xml'}, data=meta)
        # OBS insists on content type for this file
        self.check_put('/'.join(['/source', project, '_config']), headers={'Content-type': 'text/plain'}, data=conf)

    def delete_project(self, project):
        return self.check_delete('/'.join(['/source', project]) + '?force=1')

    def package_exists(self, project, package):
        return self.file_exists(project, package, '_meta')

    def create_package_meta(self, project, package, meta):
        return self.upload_file(project, package, '_meta', meta, 'application/xml')

    def create_package(self, project, package):
        pkgmeta = ET.Element('package', name=package, project=project)
        title = ET.SubElement(pkgmeta, 'title')
        title.text = package
        ET.SubElement(pkgmeta, 'description')
        ET.indent(pkgmeta)
        return self.create_package_meta(project, package, ET.tostring(pkgmeta))

    def delete_package(self, project, package):
        self.check_delete('/'.join(['/source', project, package]))

    def create_link(self, project, link, package):
        linkxml = ET.Element('link', package=package, cicount='copy')
        self.create_package(project, link)
        self.upload_file(project, link, '_link', ET.tostring(linkxml), 'application/xml')

    def file_exists(self, project, package, file):
        return self.check_exists('/'.join(['/source', project, package, file]))

    def package_meta(self, project, package):
        return ET.fromstring(self.check_get('/'.join(['/source', project, package, '_meta'])).content)

    def project_meta(self, project):
        return ET.fromstring(self.check_get('/'.join(['/source', project, '_meta'])).content)

    def upload_file(self, project, package, file, data, content_type='application/octet-stream'):
        return self.check_put('/'.join(['/source', project, package, file]), headers={'Content-type': content_type}, data=data)

    def package_scmsync(self, project, package):
        sync = self.package_meta(project, package).find('scmsync')
        return sync.text if sync is not None else None

    def project_scmsync(self, project):
        sync = self.project_meta(project).find('scmsync')
        return sync.text if sync is not None else None

    def project_repo(self, project):
        if self.project_exists(project):
            return process_scmsync(self.project_scmsync(project))
        return None

    def package_repo(self, project, package):
        repo = None
        if self.package_exists(project, package):
            repo = process_scmsync(self.package_scmsync(project, package))
        if not repo:
            if self.url == 'https://api.suse.de':
                api = 'https://src.suse.de'
            elif self.url == 'https://api.opensuse.org':
                api = 'https://src.opensuse.org'
            elif self.url.startswith('https://127.0.0.1:'):
                api = self.url  # test environment
            else:
                raise APIError('No default Gitea API for %s' % (self.url,))
            repo = PkgRepo(api, 'pool', package, None, None)
        return repo

    def list_projects(self):
        xml = ET.fromstring(self.check_get('/source').content)
        assert xml.tag == 'directory'
        assert len(xml.keys()) == 0
        result = []
        for e in xml.iter('entry'):
            assert len(e.keys()) == 1
            result.append(e.get('name'))
        assert len(xml) == len(result)
        return result

    def list_project_packages(self, project):
        xml = ET.fromstring(self.check_get('/source/' + project).content)
        assert xml.tag == 'directory'
        assert len(xml.keys()) == 1
        result = []
        for e in xml.iter('entry'):
            assert len(e.keys()) == 1
            result.append(e.get('name'))
        assert (len(xml) == len(result)) and (len(result) == int(xml.get('count')))
        return result

    def list_package_links(self, project, package):
        xml = ET.fromstring(self.check_post('/source/' + project + '/' + package, params={'cmd': 'showlinked'}).content)
        assert xml.tag == 'collection'
        assert len(xml.keys()) == 0
        result = []
        remote = 0
        for e in xml.iter('package'):
            assert len(e.keys()) == 2
            if e.get('project') == project:
                result.append(e.get('name'))
            else:
                remote += 1
        assert len(xml) == len(result) + remote
        return result

    def get_kernel_projects(self, data):
        projects = get_kernel_projects(data)
        if self.url == 'https://api.suse.de':
            return projects['IBS']
        elif self.url == 'https://api.opensuse.org':
            return projects['OBS']
        else:
            raise APIError('Getting build repositories not supported for %s' % (self.url,))

    def get_project_repo_archs(self, data, limit_packages=None):
        architectures = get_package_archs(data, limit_packages)
        projects = self.get_kernel_projects(data)
        projects_meta = {}
        for k in projects.keys():
            p = projects[k]
            meta = self.project_exists(p)
            projects_meta[k] = (p, meta.content if meta else meta)
        results = {}
        for k in projects_meta.keys():
            prj = projects_meta[k][0]
            meta = projects_meta[k][1]
            if meta:
                xml = ET.fromstring(meta)
                assert prj == xml.get('name')
                # The previous implementation iterates repositories sorted by name
                # That's fairly arbitrary other than it puts pool before standard
                # OBS sorts repositories in reverse-alphabetical order, use that to
                # iterate in the same order as before
                for r in reversed(list(xml.iter('repository'))):
                    name = r.get('name')
                    if not ( name in ['pool', 'standard'] or
                            # ports repository is only relevant for old style projects
                            # Newer projects may have such repository bu it's not usable
                            ( name == 'ports' and not re.compile(r'\b(openSUSE:Factory|ALP|SLFO)\b').search(prj)) or
                            # livepatch builds for SLE 15 are against maintenance projects
                            ( re.compile('^SUSE_.*_Update$').match(name) and re.compile('^SUSE:Maintenance:').match(prj))):
                        continue
                    archs = []
                    for a in r.iter('arch'):
                        a = a.text.strip()
                        assert '%' not in a  # will need to do macro expansion otherwise
                        if prj in ['openSUSE:Factory', 'openSUSE.org:openSUSE:Factory'] and a == 'i586': # i586 build disabled in Factory
                            continue
                        if a in architectures:
                            architectures.remove(a)
                            archs.append(a)
                    if len(archs) > 0:
                        if k == '':
                            k = name
                        if not results.get(k, None):
                            results[k] = {}
                        if not results[k].get(prj, None):
                            results[k][prj] = {}
                        results[k][prj][name] = archs
            else:
                raise APIError('Could not retrieve metadata for project %s' % (prj,))
        return results

    def get_repo_archs(self, data):
        repo_archs = self.get_project_repo_archs(data)
        result = {}
        for repo in repo_archs:
            for upstream_project in repo_archs[repo]:
                for upstream_repo in repo_archs[repo][upstream_project]:
                    for a in repo_archs[repo][upstream_project][upstream_repo]:
                        result.setdefault(repo, []).append(a)
        return result

