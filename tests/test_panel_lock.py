# -*- coding: utf-8 -*-
"""utils.acquire_panel_lock(): only one behavior process per panel, and the
lock goes away with the process that held it (scripts/behave takes it before
opening any hardware)."""

import os
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from pyoperant.utils import acquire_panel_lock, PanelLockedError  # noqa: E402

HOLDER = textwrap.dedent("""
    import sys, time
    sys.path.insert(0, %r)
    from pyoperant.utils import acquire_panel_lock
    lock = acquire_panel_lock(sys.argv[1], sys.argv[2])
    print('locked', flush=True)
    time.sleep(60)
""") % REPO_ROOT


@unittest.skipIf(sys.platform.startswith('win'), 'fcntl locks only')
class PanelLockTests(unittest.TestCase):

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.holders = []

    def tearDown(self):
        for p in self.holders:
            if p.poll() is None:
                p.kill()
                p.wait()

    def _hold(self, panel='1'):
        p = subprocess.Popen([sys.executable, '-c', HOLDER, self.dir, panel],
                             stdout=subprocess.PIPE, text=True)
        self.holders.append(p)
        self.assertEqual(p.stdout.readline().strip(), 'locked')
        return p

    def test_second_process_is_refused_and_told_who_holds_it(self):
        holder = self._hold()
        with self.assertRaises(PanelLockedError) as cm:
            acquire_panel_lock(self.dir, '1')
        self.assertIn(str(holder.pid), str(cm.exception))

    def test_lock_is_freed_when_the_holder_dies(self):
        holder = self._hold()
        holder.kill()          # a crash: no clean shutdown
        holder.wait()
        lock = acquire_panel_lock(self.dir, '1')
        self.assertIsNotNone(lock)
        lock.close()

    def test_other_panels_are_independent(self):
        self._hold('1')
        lock = acquire_panel_lock(self.dir, '2')
        self.assertIsNotNone(lock)
        lock.close()

    def test_lock_file_names_the_current_holder(self):
        lock = acquire_panel_lock(self.dir, '1')
        with open(os.path.join(self.dir, '.behave_panel_1.lock')) as f:
            self.assertEqual(f.read().strip(), str(os.getpid()))
        lock.close()


if __name__ == '__main__':
    unittest.main()
