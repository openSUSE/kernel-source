import sys
import unittest

def pytest_runtest_setup(item):
    if sys.version_info < (3, 11):
        raise unittest.SkipTest("python before 3.11 not supported")

