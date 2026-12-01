# -*- coding: utf-8 -*-

from pathlib import Path


def testdir():
    return Path(__file__).parent


def kutildir():
    return testdir() / 'kutil'
