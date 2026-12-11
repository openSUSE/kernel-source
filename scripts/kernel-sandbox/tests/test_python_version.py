import io
import re
import sys
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest.mock import patch

import kernel_sandbox
from kernel_sandbox import MIN_PYTHON, check_python_version


class TestPythonVersionCheck(unittest.TestCase):
    def test_supported_versions_pass(self):
        for version in (MIN_PYTHON, (3, 11, 4), (3, 13, 1), (4, 0)):
            with self.subTest(version=version):
                check_python_version(version)

    def test_current_interpreter_is_supported(self):
        check_python_version()

    def test_unsupported_versions_exit_politely(self):
        for version in ((3, 6, 15), (3, 10, 12), (2, 7)):
            with self.subTest(version=version):
                err = io.StringIO()
                with redirect_stderr(err), self.assertRaises(SystemExit) as cm:
                    check_python_version(version)
                self.assertEqual(cm.exception.code, 1)
                msg = err.getvalue()
                self.assertIn(f"does not support python {version[0]}.{version[1]}", msg)
                self.assertIn(f"{MIN_PYTHON[0]}.{MIN_PYTHON[1]} or newer", msg)

    def test_spec_requires_python_matches_min_python(self):
        spec = Path(__file__).resolve().parents[2] / "python-kernel-sandbox.spec"
        if not spec.exists():
            self.skipTest("spec file not available")
        match = re.search(r"requires-python = '>=(\d+)\.(\d+)'", spec.read_text())
        self.assertIsNotNone(match, "requires-python not found in spec")
        self.assertEqual((int(match.group(1)), int(match.group(2))), MIN_PYTHON)

    def test_import_on_unsupported_python_exits_politely(self):
        fake = (3, 6, 15, "final", 0)
        err = io.StringIO()
        with patch.object(sys, "version_info", fake), redirect_stderr(err), self.assertRaises(SystemExit):
            import importlib
            importlib.reload(kernel_sandbox)
        self.assertIn("does not support python", err.getvalue())
        importlib.reload(kernel_sandbox)
