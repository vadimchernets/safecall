# -*- coding: utf-8 -*-
"""Safecall output must never fail because of the console.

On Windows the console is often cp1252 (or another legacy code page) and a plain print() of an
arrow, a dash or a person's accented file name raises UnicodeEncodeError - the check then dies in
the middle of the answer. Call safe_streams() first thing in every script: a character the console
cannot show is written as "?" instead, and bytes that cannot be read are replaced, not fatal.
"""

import sys


def safe_streams():
    for stream in (sys.stdout, sys.stderr, sys.stdin):
        try:
            stream.reconfigure(errors="replace")
        except (AttributeError, ValueError, OSError):
            pass
