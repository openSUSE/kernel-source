#!/usr/bin/python3
# -*- coding: utf-8 -*-


from pathlib import Path
import subprocess
import tempfile
import unittest
import shutil
import sys
import os
import re

import tests.git_sort_support as tests_support  # before git_sort
from kutil import pygit2_wrapper as pygit2
from git_sort import series_conf
from git_sort import git_sort
from git_sort import lib


class TestMergeTool(unittest.TestCase):
    MARK_LABELS = re.compile("(?<=[<=>]{7}) +.*")

    def setUp(self):
        self.env = os.environ.copy()
        self.env["XDG_CACHE_HOME"] = tempfile.mkdtemp(prefix="gs_cache")

        # setup stub linux repository
        self.env["LINUX_GIT"] = tempfile.mkdtemp(prefix="gs_repo")
        self.repo = pygit2.init_repository(self.env["LINUX_GIT"])

        author = pygit2.Signature("Alice Author", "alice@authors.tld")
        committer = pygit2.Signature("Cecil Committer", "cecil@committers.tld")
        tree = self.repo.TreeBuilder()

        k_org_canon_prefix = "git://git.kernel.org/pub/scm/linux/kernel/git/"
        self.mainline_repo = k_org_canon_prefix + "torvalds/linux.git"
        self.repo.remotes.create("origin", self.mainline_repo)

        self.commits = {}
        self.commits["mainline 0"] = self.repo.create_commit(
            "refs/heads/mainline",
            author,
            committer,
            "mainline 0\n\nlog",
            tree.write(),
            []
        )

        self.commits["mainline 1"] = self.repo.create_commit(
            "refs/heads/mainline",
            author,
            committer,
            "mainline 1\n\nlog",
            tree.write(),
            [self.commits["mainline 0"]]
        )

        self.commits["mainline 2"] = self.repo.create_commit(
            "refs/heads/mainline",
            author,
            committer,
            "mainline 2\n\nlog",
            tree.write(),
            [self.commits["mainline 1"]]
        )
        self.repo.references.create("refs/remotes/origin/master",
                                    self.commits["mainline 2"])

        self.commits["downstream 0"] = self.repo.create_commit(
            "refs/heads/downstream",
            author,
            committer,
            "downstream 0\n\nlog",
            tree.write(),
            []
        )

        self.commits["downstream 1"] = self.repo.create_commit(
            "refs/heads/downstream",
            author,
            committer,
            "downstream 1\n\nlog",
            tree.write(),
            [self.commits["downstream 0"]]
        )

        self.repo.checkout("refs/heads/mainline")

        # setup stub kernel-source content
        self.ks_dir = Path(tempfile.mkdtemp(prefix="gs_ks"))
        self.env['HOME'] = str(self.ks_dir)

        pygit2.init_repository(self.ks_dir, initial_head="master")
        subprocess.check_call(
            ("git", "config", "--add", "mergetool.git-sort.cmd",
             "%s $LOCAL $BASE $REMOTE $MERGED" % (
                 lib.bindir / 'series_merge_tool',),), cwd=self.ks_dir, env=self.env)
        subprocess.check_call(("git", "config", "--add",
                               "mergetool.git-sort.trustexitcode", "true",), cwd=self.ks_dir, env=self.env)
        subprocess.check_call(("git", "config", "--global", "user.email", "testuser@suse.de"),
                              cwd=self.ks_dir, env=self.env)
        subprocess.check_call(("git", "config", "--global", "user.name", "Test User"),
                              cwd=self.ks_dir, env=self.env)

        self.patch_dir = self.ks_dir / 'patches.suse'
        self.patch_dir.mkdir()
        self.maxDiff = None


    def tearDown(self):
        shutil.rmtree(self.env["XDG_CACHE_HOME"])
        shutil.rmtree(self.env["LINUX_GIT"])
        shutil.rmtree(self.ks_dir)

    def _format_patch(self, name, mainline=None):
        return tests_support.format_patch(
                    self.repo.get(self.commits[name]), mainline=mainline,
                    directory=self.patch_dir)


    def _build_out_of_sorted_scenario(self):
        """
        Setup "master" and "remote" branch. They add conflicting patchs both
        to sorted section and below it too. The git_sort tool should resolve
        the sorted section and leave the rest with conflict markers.
        """
        names = {}

        # local branch
        names["mainline 0"] = self._format_patch("mainline 0", mainline="v0")

        (self.ks_dir / 'series.conf').write_text(
            tests_support.format_series((
                (None, (
                    names["mainline 0"],
                )),
            )))

        subprocess.check_call(("git", "add", "series.conf", "patches.suse",),
                              cwd=self.ks_dir, env=self.env, stdout=subprocess.DEVNULL)
        subprocess.check_call(("git", "commit", "-m", "mainline 0",),
                              cwd=self.ks_dir, env=self.env, stdout=subprocess.DEVNULL)

        names["mainline 1"] = self._format_patch("mainline 1", mainline="v1")
        names["downstream 0"] = self._format_patch("downstream 0")

        (self.ks_dir / 'series.conf').write_text(
            tests_support.format_series((
                (None, (
                    names["mainline 0"],
                    names["mainline 1"],
                )),
                ), after=(
                    names["downstream 0"],
                )
            ))

        subprocess.check_call(("git", "add", "series.conf", "patches.suse",),
                              cwd=self.ks_dir, env=self.env, stdout=subprocess.DEVNULL)
        subprocess.check_call(("git", "commit", "-m", "mainline 1+downstream 0",),
                              cwd=self.ks_dir, env=self.env, stdout=subprocess.DEVNULL)

        # remote branch
        subprocess.check_call(("git", "checkout", "-q", "-b", "other",
                               "HEAD^",), cwd=self.ks_dir, env=self.env)
        names["mainline 2"] = self._format_patch("mainline 2", mainline="v1")
        names["downstream 1"] = self._format_patch("downstream 1")

        (self.ks_dir / 'series.conf').write_text(
            tests_support.format_series((
                (None, (
                    names["mainline 0"],
                    names["mainline 2"],
                )),
                ), after=(
                    names["downstream 1"],
                )
            ))

        subprocess.check_call(("git", "add", "series.conf", "patches.suse",),
                              cwd=self.ks_dir, env=self.env, stdout=subprocess.DEVNULL)
        subprocess.check_call(("git", "commit", "-m", "downstream 1",),
                              cwd=self.ks_dir, env=self.env, stdout=subprocess.DEVNULL)

        subprocess.check_call(("git", "checkout", "-q", "master",), cwd=self.ks_dir, env=self.env)

        return names

    def _build_moved_scenario(self):
        """
        Set up a local "master" branch and a "remote" branch "other" that
        both touch series.conf such that merging "other" into "master"
        conflicts in the sorted section (mainline 1 changes section from
        "out-of-tree patches" to the unsorted section at the same time as
        mainline 2 is appended there). Leaves "master" checked out with
        "other" ready to be merged.
        """
        names = {}

        # local branch
        names["mainline 0"] = self._format_patch("mainline 0", mainline="v0")
        names["mainline 1"] = self._format_patch("mainline 1")

        (self.ks_dir / 'series.conf').write_text(
            tests_support.format_series((
                (None, (
                    names["mainline 0"],
                )),
                ("out-of-tree patches", (
                    names["mainline 1"],
                )),
            )))

        subprocess.check_call(("git", "add", "series.conf", "patches.suse",),
                              cwd=self.ks_dir, env=self.env, stdout=subprocess.DEVNULL)
        subprocess.check_call(("git", "commit", "-m", "mainline 0",),
                              cwd=self.ks_dir, env=self.env, stdout=subprocess.DEVNULL)

        names["mainline 2"] = self._format_patch("mainline 2", mainline="v0")

        (self.ks_dir / 'series.conf').write_text(
            tests_support.format_series((
                (None, (
                    names["mainline 0"],
                    names["mainline 2"],
                )),
                ("out-of-tree patches", (
                    names["mainline 1"],
                )),
            )))

        subprocess.check_call(("git", "add", "series.conf", "patches.suse",),
                              cwd=self.ks_dir, env=self.env, stdout=subprocess.DEVNULL)
        subprocess.check_call(("git", "commit", "-m", "mainline 2",),
                              cwd=self.ks_dir, env=self.env, stdout=subprocess.DEVNULL)

        # remote branch
        subprocess.check_call(("git", "checkout", "-q", "-b", "other",
                               "HEAD^",), cwd=self.ks_dir, env=self.env)
        names["mainline 1"] = self._format_patch("mainline 1", mainline="v0")

        (self.ks_dir / 'series.conf').write_text(
            tests_support.format_series((
                (None, (
                    names["mainline 0"],
                    names["mainline 1"],
                )),
            )))

        subprocess.check_call(("git", "add", "series.conf", "patches.suse",),
                              cwd=self.ks_dir, env=self.env, stdout=subprocess.DEVNULL)
        subprocess.check_call(("git", "commit", "-m", "Refresh mainline 1",),
                              cwd=self.ks_dir, env=self.env, stdout=subprocess.DEVNULL)

        subprocess.check_call(("git", "checkout", "-q", "master",), cwd=self.ks_dir, env=self.env)

        return names

    def test_moved(self):
        names = self._build_moved_scenario()

        # test series_merge_tool as a mergetool
        retval = subprocess.call(("git", "merge", "other",), cwd=self.ks_dir, env=self.env,
                                       stdout=subprocess.DEVNULL,
                                       stderr=subprocess.DEVNULL)
        self.assertEqual(retval, 1)
        #sys.stdin.readline()
        retval = subprocess.check_output(
            ("git", "mergetool", "--tool=git-sort", "series.conf",), cwd=self.ks_dir, env=self.env,
            stdin=subprocess.DEVNULL)
        self.assertEqual(
            "1 commits changed section from base to remote.",
            retval.decode().splitlines()[-1].strip())
        self.assertEqual(
                tests_support.format_series((
                    (None, (
                        names["mainline 0"],
                        names["mainline 1"],
                        names["mainline 2"],
                    )),
                )),
                (self.ks_dir / 'series.conf').read_text())
        retval = subprocess.check_output(("git", "status", "--porcelain",
                                          "series.conf",), cwd=self.ks_dir, env=self.env)
        self.assertEqual(retval.decode().strip(), "M  series.conf")

    def _setup_merge_driver(self):
        # configure series_merge_tool as a merge driver instead of a
        # mergetool, mirroring scripts/extra-gitconfig and
        # scripts/install-git-drivers
        subprocess.check_call(
            ("git", "config", "--add", "merge.git-sort.name",
             "Sorted union merge in sorted section",), cwd=self.ks_dir, env=self.env)
        subprocess.check_call(
            ("git", "config", "--add", "merge.git-sort.driver",
             "%s --driver --labels %%X %%S %%Y %%A %%O %%B %%P" % (
                 lib.bindir / 'series_merge_tool',),), cwd=self.ks_dir, env=self.env)
        (self.ks_dir / '.git' / 'info' / 'attributes').write_text(
            "series.conf\tmerge=git-sort\n")

    @unittest.skipIf(sys.version_info < (3, 6), "python before 3.6 not supported, pygit2 features")
    def test_moved_driver(self):
        self._setup_merge_driver()
        names = self._build_moved_scenario()

        # the merge driver is invoked automatically and resolves the
        # conflict, so "git merge" succeeds directly without the need to
        # separately invoke a mergetool
        proc = subprocess.Popen(
            ("git", "merge", "--no-edit", "other",), cwd=self.ks_dir, env=self.env,
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE)
        proc.wait()
        self.assertEqual(proc.returncode, 0)
        stdout, _ = proc.communicate()
        self.assertIn(
            "1 commits changed section from base to remote.",
            [line.strip() for line in stdout.decode().splitlines()])
        self.assertEqual(
                tests_support.format_series((
                    (None, (
                        names["mainline 0"],
                        names["mainline 1"],
                        names["mainline 2"],
                    )),
                )),
                (self.ks_dir / 'series.conf').read_text())
        retval = subprocess.check_output(("git", "status", "--porcelain",
                                          "series.conf",), cwd=self.ks_dir, env=self.env)
        self.assertEqual(retval.decode().strip(), "")
        self.assertEqual(
            (self.ks_dir / '.git' / 'MERGE_DRIVER_LOG').read_text().strip(),
            "series_merge_tool:series.conf")

    def test_out_of_sorted(self):
        names = self._build_out_of_sorted_scenario()

        # test series_merge_tool as a mergetool
        retval = subprocess.call(("git", "merge", "other",), cwd=self.ks_dir, env=self.env,
                                       stdout=subprocess.DEVNULL,
                                       stderr=subprocess.DEVNULL)
        self.assertEqual(retval, 1)
        proc = subprocess.run(
            ("git", "mergetool", "--tool=git-sort", "series.conf",), cwd=self.ks_dir, env=self.env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE)
        self.assertEqual(proc.returncode, 1)
        warnline = proc.stdout.decode().splitlines()[-1]
        self.assertIn(
            "Warning: conflicts outside of sorted section",
            warnline)
        partial_series = warnline.strip().split()[-1]

        self.assertEqual(
                tests_support.format_series((
                    (None, (
                        names["mainline 0"],
                        names["mainline 1"],
                        names["mainline 2"],
                    )),
                    ), after=(
                        "<<<<<<<",
                        names["downstream 0"],
                        "=======",
                        names["downstream 1"],
                        ">>>>>>>\n",
                    )
                ),
                TestMergeTool.MARK_LABELS.sub("", (self.ks_dir / partial_series).read_text()))
        retval = subprocess.check_output(("git", "status", "--porcelain",
                                          "series.conf",), cwd=self.ks_dir, env=self.env)
        self.assertEqual(retval.decode().strip(), "UU series.conf")

    @unittest.skipIf(sys.version_info < (3, 6), "python before 3.6 not supported, pygit2 features")
    def test_out_of_sorted_driver(self):
        self._setup_merge_driver()
        names = self._build_out_of_sorted_scenario()

        proc = subprocess.Popen(
            ("git", "merge", "--no-edit", "other",), cwd=self.ks_dir, env=self.env,
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE)
        proc.wait()
        self.assertEqual(proc.returncode, 1)
        stdout, _ = proc.communicate()
        out_lines = [line.strip() for line in stdout.decode().splitlines()]
        self.assertIn("1 commits added, 0 commits removed from base to remote.", out_lines)
        self.assertIn("Warning: conflicts outside of sorted section, leaving merged result in series.conf", out_lines)

        self.assertEqual(
                tests_support.format_series((
                    (None, (
                        names["mainline 0"],
                        names["mainline 1"],
                        names["mainline 2"],
                    )),
                    ), after=(
                        "<<<<<<<",
                        names["downstream 0"],
                        "=======",
                        names["downstream 1"],
                        ">>>>>>>\n",
                    )
                ),
                TestMergeTool.MARK_LABELS.sub("", (self.ks_dir / 'series.conf').read_text()))
        retval = subprocess.check_output(("git", "status", "--porcelain",
                                          "series.conf",), cwd=self.ks_dir, env=self.env)
        self.assertEqual(retval.decode().strip(), "UU series.conf")
