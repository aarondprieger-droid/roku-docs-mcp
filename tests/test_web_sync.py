r"""Tests for the web UI sync job runner and its security checks. Never runs a real sync."""
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

try:
    from fastapi.testclient import TestClient
    from roku_docs.web import app as A, jobs
except ImportError:
    A = None


def wait(m, secs=10):
    end = time.time() + secs
    while m.current and time.time() < end:
        time.sleep(0.05)


@unittest.skipIf(A is None, "web deps missing")
class SyncJobTests(unittest.TestCase):
    def setUp(self):
        tmp = Path(tempfile.mkdtemp())
        self.patches = [
            mock.patch.object(jobs, "HISTORY", tmp / "jobs.json"),
            mock.patch.object(jobs, "LOGS", tmp / "joblogs"),
            mock.patch.object(jobs.C, "DATA", tmp),
        ]
        for p in self.patches:
            p.start()
        self.m = jobs.Manager()
        self.addCleanup(lambda: [p.stop() for p in self.patches])

    def fake(self, code):
        return mock.patch.object(jobs, "CMD", [sys.executable, "-c", code, "--"])

    def test_runs_and_records_history(self):
        with self.fake("print('crawl: {}'); print('indexed 3 pages')"):
            job = self.m.start("incremental")
            wait(self.m)
        self.assertEqual(job.code, 0)
        self.assertEqual(job.lines, ["crawl: {}", "indexed 3 pages"])
        h = self.m.history()
        self.assertEqual(h[0]["id"], job.id)
        self.assertIn("indexed 3 pages", h[0]["summary"])
        self.assertEqual(self.m.get(job.id).lines, job.lines)  # reload from disk

    def test_only_one_job_at_a_time(self):
        with self.fake("import time; time.sleep(30)"):
            self.m.start("reindex")
            with self.assertRaises(jobs.Busy):
                self.m.start("full")
            self.assertTrue(self.m.cancel())
            wait(self.m)
        self.assertTrue(self.m.last.cancelled)
        self.assertNotEqual(self.m.last.code, 0)

    def test_nonzero_exit_recorded(self):
        with self.fake("import sys; print('INCOMPLETE'); sys.exit(1)"):
            self.m.start("incremental")
            wait(self.m)
        self.assertEqual(self.m.last.code, 1)

    def test_unknown_kind(self):
        with self.assertRaises(ValueError):
            self.m.start("rm -rf")


@unittest.skipIf(A is None, "web deps missing")
class SecurityTests(unittest.TestCase):
    def setUp(self):
        self.c = TestClient(A.app)

    def test_post_requires_token(self):
        self.assertEqual(self.c.post("/sync/start/reindex").status_code, 403)
        self.assertEqual(self.c.post("/sync/cancel", headers={"x-token": "wrong"}).status_code, 403)

    def test_cross_origin_refused(self):
        h = {"x-token": A.TOKEN, "origin": "http://evil.example"}
        self.assertEqual(self.c.post("/sync/cancel", headers=h).status_code, 403)

    def test_foreign_host_refused(self):
        self.assertEqual(self.c.get("/", headers={"host": "evil.example"}).status_code, 403)
