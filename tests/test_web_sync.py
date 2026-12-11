r"""Tests for the web UI sync job runner and its security checks. Never runs a real sync."""
import json
import subprocess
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
            mock.patch.object(jobs.C, "RUNS", tmp / "runs.jsonl"),
            mock.patch.object(jobs.lock, "LOCK", tmp / "sync.lock"),  # never read the real lock of a live sync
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

    def test_start_failure_is_a_message_not_a_crash(self):
        with mock.patch.object(jobs, "CMD", ["definitely-not-a-real-program-xyz"]):
            with self.assertRaises(jobs.JobError):
                self.m.start("incremental")
        self.assertIsNone(self.m.current)
        self.assertEqual(self.m.history(), [])

    def test_recover_adopts_a_running_job_after_restart(self):
        with self.fake("import time; print('crawling...', flush=True); time.sleep(1.5); print('indexed 2 pages'); print('done in 2s')"):
            job = self.m.start("incremental")
            time.sleep(0.5)
            m2 = jobs.Manager()  # a "restarted" web app: fresh manager, same files
            with mock.patch.object(jobs.lock, "holder", return_value={"pid": job.pid, "started": "x"}):
                m2.recover()
            self.assertIsNotNone(m2.current)
            self.assertEqual(m2.current.id, job.id)
            wait(m2)
            wait(self.m)
        self.assertIn("indexed 2 pages", m2.last.lines)
        self.assertEqual(m2.last.code, 0)  # inferred from the log ("done in")

    def test_recover_closes_out_dead_job(self):
        with self.fake("import time; time.sleep(30)"):
            self.m.start("incremental")
            self.m.cancel()
            wait(self.m)
        # simulate an app that died before recording the end
        h = self.m.history()
        h[0].update(ended=None, code=None, cancelled=False)
        jobs.HISTORY.write_text(json.dumps(h))
        m2 = jobs.Manager()
        m2.recover()
        self.assertIsNone(m2.current)
        rec = m2.history()[0]
        self.assertIsNotNone(rec["ended"])
        self.assertIn("interrupted", rec["summary"])

    def test_stopped_job_is_recorded_in_the_ledger(self):
        with self.fake("import time; time.sleep(30)"):
            job = self.m.start("incremental")
            self.m.cancel()
            wait(self.m)
        rec = next(r for r in jobs.runs.read() if r.get("job") == job.id)
        self.assertEqual((rec["status"], rec["trigger"]), ("stopped", "web"))

    def test_kill_tree_kills_children_too(self):
        """Windows venvs launch the real interpreter as a child; Stop must take the child down as well."""
        code = ("import subprocess,sys,time;"
                "c=subprocess.Popen([sys.executable,'-c','import time;time.sleep(60)']);"
                "print(c.pid,flush=True);time.sleep(60)")
        parent = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, text=True, **jobs.spawn_kwargs())
        self.addCleanup(lambda: parent.poll() is None and parent.kill())
        child_pid = int(parent.stdout.readline())
        self.assertTrue(jobs.lock._alive(child_pid))
        self.assertTrue(jobs.kill_tree(parent.pid))
        parent.wait(10)
        end = time.time() + 10
        while jobs.lock._alive(child_pid) and time.time() < end:
            time.sleep(0.1)
        self.assertFalse(jobs.lock._alive(child_pid), "child survived kill_tree")
        parent.stdout.close()

    def test_recover_matches_real_sync_pid_not_launcher_pid(self):
        sleeper = subprocess.Popen([sys.executable, "-c", "import time;time.sleep(30)"])
        self.addCleanup(lambda: (sleeper.kill(), sleeper.wait()))
        j = jobs.Job("incremental")
        j.pid, j.sync_pid = 999999, sleeper.pid  # launcher differs from the lock holder, as on a Windows venv
        j.logfile.parent.mkdir(parents=True, exist_ok=True)
        j.logfile.write_text("crawling...\n")
        self.m._save(j)
        m2 = jobs.Manager()
        with mock.patch.object(jobs.lock, "holder", return_value={"pid": sleeper.pid, "started": j.started}):
            m2.recover()
        self.assertIsNotNone(m2.current)
        self.assertEqual(m2.current.id, j.id)
        sleeper.kill()
        wait(m2)
        self.assertIsNone(m2.current)

    def test_recover_fallback_when_real_pid_was_never_noted(self):
        sleeper = subprocess.Popen([sys.executable, "-c", "import time;time.sleep(30)"])
        self.addCleanup(lambda: (sleeper.kill(), sleeper.wait()))
        j = jobs.Job("incremental")
        j.pid = 999999  # no sync_pid recorded: the app stopped within seconds of the start
        j.logfile.parent.mkdir(parents=True, exist_ok=True)
        j.logfile.write_text("")
        self.m._save(j)
        m2 = jobs.Manager()
        with mock.patch.object(jobs.lock, "holder", return_value={"pid": sleeper.pid, "started": "2999-01-01T00:00:00"}):
            m2.recover()
        self.assertIsNotNone(m2.current)
        sleeper.kill()
        wait(m2)

    def test_recover_does_not_adopt_a_foreign_older_lock(self):
        j = jobs.Job("incremental")
        j.pid = 999999
        self.m._save(j)
        m2 = jobs.Manager()
        with mock.patch.object(jobs.lock, "holder", return_value={"pid": 4242, "started": "2000-01-01T00:00:00"}):
            m2.recover()
        self.assertIsNone(m2.current)
        self.assertIn("interrupted", m2.history()[0]["summary"])

    def test_unknown_kind(self):
        with self.assertRaises(ValueError):
            self.m.start("rm -rf")


@unittest.skipIf(A is None, "web deps missing")
class SecurityTests(unittest.TestCase):
    def setUp(self):
        self.c = TestClient(A.app, base_url="http://127.0.0.1:8787")

    def test_post_requires_token(self):
        self.assertEqual(self.c.post("/sync/start/reindex").status_code, 403)
        self.assertEqual(self.c.post("/sync/cancel", headers={"x-token": "wrong"}).status_code, 403)

    def test_cross_origin_refused(self):
        h = {"x-token": A.TOKEN, "origin": "http://evil.example"}
        self.assertEqual(self.c.post("/sync/cancel", headers=h).status_code, 403)

    def test_sync_panel_does_not_poll(self):
        """A 3s poll re-rendered the live log and reopened its stream mid-run (flicker, lost lines). The stream's
        'done' event refreshes the panel instead."""
        tpl = (Path(A.__file__).parent / "templates" / "_sync_panel.html").read_text("utf-8")
        self.assertNotIn("hx-trigger=\"every", tpl)

    def test_foreign_host_refused(self):
        self.assertEqual(self.c.get("/", headers={"host": "evil.example"}).status_code, 403)
