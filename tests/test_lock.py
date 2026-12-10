r"""Tests for the sync single-instance lock. Uses a temp lock path; never runs a sync."""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from roku_docs import lock


class LockTests(unittest.TestCase):
    def setUp(self):
        d = Path(tempfile.mkdtemp())
        for p in (mock.patch.object(lock, "LOCK", d / "sync.lock"), mock.patch.object(lock.C, "DATA", d)):
            p.start()
            self.addCleanup(p.stop)

    def test_acquire_release(self):
        with lock.acquire():
            self.assertEqual(lock.holder()["pid"], __import__("os").getpid())
            with self.assertRaises(lock.SyncBusy):
                with lock.acquire():
                    pass
        self.assertIsNone(lock.holder())
        self.assertFalse(lock.LOCK.exists())

    def test_stale_lock_is_cleared(self):
        p = subprocess.Popen([sys.executable, "-c", "pass"])
        p.wait()  # a pid that is now dead
        lock.LOCK.write_text(json.dumps({"pid": p.pid, "started": "x", "cmd": ""}))
        self.assertIsNone(lock.holder())
        with lock.acquire():
            pass

    def test_live_other_process_blocks(self):
        p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
        self.addCleanup(p.kill)
        lock.LOCK.write_text(json.dumps({"pid": p.pid, "started": "x", "cmd": ""}))
        with self.assertRaises(lock.SyncBusy):
            with lock.acquire():
                pass

    def test_release_does_not_remove_someone_elses_lock(self):
        with lock.acquire():
            lock.LOCK.write_text(json.dumps({"pid": 1, "started": "x", "cmd": ""}))
        self.assertTrue(lock.LOCK.exists())
