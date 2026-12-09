# -*- coding: utf-8 -*-

from pathlib import Path


def testdir() -> Path:
    return Path(__file__).parent


def kutildir() -> Path:
    return testdir() / 'kutil'
