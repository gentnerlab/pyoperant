# -*- coding: utf-8 -*-
"""BaseExp exits after MAX_FAST_FAILED_SESSIONS sessions in a row that each
fail within FAST_FAIL_SECONDS, instead of looping forever (see the comment
on BaseExp.MAX_FAST_FAILED_SESSIONS)."""

import logging
import os
import sys
import unittest
from unittest.mock import MagicMock

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

# Hardware modules pyoperant.behavior imports at load time, not installed
# on a dev machine -- stubbed as in test_instantiate.py.
for _mod in ("serial", "pyaudio", "pigpio"):
    if _mod not in sys.modules:
        try:
            __import__(_mod)
        except ImportError:
            sys.modules[_mod] = MagicMock()

from pyoperant.behavior import base  # noqa: E402


class _Exp(base.BaseExp):
    """BaseExp without __init__ (no panel or files needed): only the session
    loop is under test."""

    def __init__(self, fail=True):
        self.log = logging.getLogger("test_fast_fail")
        self.fail = fail
        self.shutdowns = 0

    def session_main(self):
        if self.fail:
            raise OSError(-9996, "Invalid output device (no default output device)")
        return "post"

    def emergency_shutdown(self):
        self.shutdowns += 1


class FastFailTests(unittest.TestCase):

    def test_exits_after_max_consecutive_fast_failures(self):
        exp = _Exp(fail=True)
        for _ in range(exp.MAX_FAST_FAILED_SESSIONS - 1):
            self.assertEqual(exp._run_session(), "idle")
        with self.assertRaises(SystemExit) as cm:
            exp._run_session()
        self.assertEqual(cm.exception.code, 1)
        self.assertEqual(exp.shutdowns, 1)

    def test_a_good_session_resets_the_count(self):
        exp = _Exp(fail=True)
        for _ in range(exp.MAX_FAST_FAILED_SESSIONS - 1):
            exp._run_session()
        exp.fail = False
        exp._run_session()
        exp.fail = True
        for _ in range(exp.MAX_FAST_FAILED_SESSIONS - 1):
            self.assertEqual(exp._run_session(), "idle")

    def test_slow_failures_do_not_count(self):
        exp = _Exp(fail=True)
        for _ in range(exp.MAX_FAST_FAILED_SESSIONS + 5):
            exp._check_fast_failures(True, exp.FAST_FAIL_SECONDS + 1)
        self.assertEqual(exp._fast_failed_sessions, 0)

    def test_errors_before_the_session_are_not_counted(self):
        """An error logged outside a session (e.g. in idle) must not make
        the next clean session look failed."""
        exp = _Exp(fail=False)
        exp.log_error_callback(RuntimeError("idle-time error"))
        exp._run_session()
        self.assertEqual(exp._fast_failed_sessions, 0)


if __name__ == "__main__":
    unittest.main()
