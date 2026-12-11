r"""Tests for the run ledger, sync.main's recording, and the dashboard alerts. Temp paths only: no crawling."""
import contextlib
import io
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

from roku_docs import lock, runs, sync
from roku_docs.web import health
from roku_docs.web.cache import cache


class LedgerBase(unittest.TestCase):
    def setUp(self):
        d = Path(tempfile.mkdtemp())
        self.dir = d
        for p in (mock.patch.object(runs.C, "RUNS", d / "runs.jsonl"), mock.patch.object(runs.C, "DATA", d),
                  mock.patch.object(lock, "LOCK", d / "sync.lock"), mock.patch.object(health.C, "DB", d / "index.db"),
                  mock.patch.object(health.C, "MANIFEST", d / "manifest.json"),
                  mock.patch.object(health.C, "PAGES", d / "pages"), mock.patch.object(health.C, "PREV", d / "prev")):
            p.start()
            self.addCleanup(p.stop)
        (d / "index.db").write_bytes(b"x")
        cache.clear()
        self.addCleanup(cache.clear)


class SyncRecordingTests(LedgerBase):
    def run_main(self, argv, crawl=None, build=None, env=None):
        crawl = crawl or (lambda **k: {"new": 1, "updated": 2, "unchanged": 3, "missing": 0, "failed": 0})
        with mock.patch.object(sys, "argv", ["sync", *argv]), \
                mock.patch.object(sync.crawler, "crawl", side_effect=crawl), \
                mock.patch.object(sync.indexer, "build", side_effect=build or (lambda: 7)), \
                mock.patch.dict("os.environ", env or {}, clear=False):
            with self.assertRaises(SystemExit) as cm, contextlib.redirect_stdout(io.StringIO()), \
                    contextlib.redirect_stderr(io.StringIO()):
                sync.main()
        return cm.exception.code

    def test_ok_run_recorded_with_trigger_stats_and_tail(self):
        code = self.run_main([], env={"ROKU_DOCS_TRIGGER": "scheduled"})
        self.assertEqual(code, 0)
        r = runs.read()[0]
        self.assertEqual((r["status"], r["trigger"], r["kind"], r["indexed"]), ("ok", "scheduled", "incremental", 7))
        self.assertEqual(r["stats"]["updated"], 2)
        self.assertTrue(any("done in" in l for l in r["tail"]))
        self.assertFalse(lock.LOCK.exists())

    def test_kinds(self):
        self.run_main(["--full"])
        self.run_main(["--index-only"])
        self.assertEqual([r["kind"] for r in runs.read()], ["reindex", "full"])

    def test_incomplete_run(self):
        code = self.run_main([], crawl=lambda **k: {"new": 0, "updated": 0, "unchanged": 5, "failed": 2})
        self.assertEqual(code, 1)
        self.assertEqual(runs.read()[0]["status"], "incomplete")

    def test_exception_is_recorded_and_reraised(self):
        def boom(**k):
            raise RuntimeError("network down")
        with mock.patch.object(sys, "argv", ["sync"]), mock.patch.object(sync.crawler, "crawl", side_effect=boom), \
                contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaises(RuntimeError):
                sync.main()
        r = runs.read()[0]
        self.assertEqual(r["status"], "failed")
        self.assertIn("network down", r["note"])
        self.assertFalse(lock.LOCK.exists())

    def test_busy_is_recorded_not_run(self):
        with lock.acquire():
            # same process holds the lock, so a second acquire raises SyncBusy
            code = self.run_main([])
        self.assertEqual(code, 2)
        self.assertEqual(runs.read()[0]["status"], "busy")


class LedgerTests(LedgerBase):
    def test_newest_first_and_get(self):
        for k in ("a", "b", "c"):
            runs.Run(k).finish("ok", 0)
        got = runs.read()
        self.assertEqual([r["kind"] for r in got], ["c", "b", "a"])
        self.assertEqual(runs.get(got[1]["id"])["kind"], "b")
        self.assertIsNone(runs.get("nope"))

    def test_corrupt_line_skipped_and_file_trimmed(self):
        runs.Run("a").finish("ok", 0)
        with open(runs.C.RUNS, "a", encoding="utf-8") as f:
            f.write("{not json\n")
        self.assertEqual(len(runs.read()), 1)
        with mock.patch.object(runs, "MAX_BYTES", 500), mock.patch.object(runs, "KEEP_AFTER_TRIM", 3):
            for _ in range(12):
                runs.Run("x").finish("ok", 0, note="n" * 50)
        self.assertLessEqual(len(runs.C.RUNS.read_text("utf-8").splitlines()), 12)

    def test_tail_is_capped(self):
        r = runs.Run("x")
        with contextlib.redirect_stdout(io.StringIO()), r.capture:
            for i in range(200):
                print(f"line {i}")
        rec = r.finish("ok", 0)
        self.assertEqual(len(rec["tail"]), runs.TAIL_LINES)
        self.assertEqual(rec["tail"][-1], "line 199")


class AlertTests(LedgerBase):
    NOW = datetime(2026, 12, 20, 12, 0, 0)

    def rec(self, status, days_ago, trigger="scheduled", note=""):
        runs.append({"id": f"r{days_ago}{status}", "kind": "incremental", "trigger": trigger,
                     "started": (self.NOW - timedelta(days=days_ago)).isoformat(timespec="seconds"),
                     "ended": (self.NOW - timedelta(days=days_ago)).isoformat(timespec="seconds"),
                     "status": status, "note": note, "tail": []})

    def texts(self, **kw):
        return [a["text"] for a in health.alerts(now=self.NOW, **kw)]

    def test_fresh_ok_run_has_no_alerts(self):
        self.rec("ok", 2)
        self.assertEqual(self.texts(), [])

    def test_stale_mirror(self):
        self.rec("ok", 15)
        self.assertTrue(any("15 days old" in t for t in self.texts()))
        self.assertEqual(self.texts(stale_days=30), [])

    def test_failed_last_run_flagged_even_if_mirror_is_fresh(self):
        self.rec("ok", 3)
        self.rec("failed", 0, note="network down")
        t = self.texts()
        self.assertTrue(any("failed" in x and "network down" in x for x in t), t)

    def test_busy_run_is_not_a_failure(self):
        self.rec("ok", 1)
        self.rec("busy", 0)
        self.assertEqual(self.texts(), [])

    def test_no_schedule_and_bad_task_result(self):
        self.rec("ok", 1)
        cache.get("sched", lambda: {"installed": False})
        self.assertTrue(any("No weekly sync" in t for t in self.texts()))
        cache.get("sched", lambda: {"installed": True, "result": 1}, force=True)
        self.assertTrue(any("last result was 1" in t for t in self.texts()))
        cache.get("sched", lambda: {"installed": True, "result": 267011}, force=True)  # "not yet run" is fine
        self.assertEqual(self.texts(), [])

    def test_missing_index(self):
        health.C.DB.unlink()
        self.assertTrue(any("no search index" in t for t in self.texts()))

    def test_fallback_to_manifest_when_ledger_is_empty(self):
        health.C.MANIFEST.write_text('{"a": {"fetched": "2026-10-01T00:00:00"}}')
        self.assertTrue(any("days old" in t for t in self.texts()))


try:
    from fastapi.testclient import TestClient
    from roku_docs.web import app as A
except ImportError:
    A = None


@unittest.skipIf(A is None, "web deps missing")
class WebHistoryTests(LedgerBase):
    def setUp(self):
        super().setUp()
        self.c = TestClient(A.app, base_url="http://127.0.0.1:8787")

    def test_history_lists_all_triggers_and_detail_page(self):
        r1 = runs.Run("incremental", trigger="scheduled")
        r1.capture.feed("crawl: {}\ndone in 3s\n")
        rec = r1.finish("ok", 0, stats={"new": 2, "updated": 1, "unchanged": 9})
        runs.Run("full", trigger="cli").finish("failed", 1, note="boom <b>x</b>")
        page = self.c.get("/sync").text
        self.assertIn("scheduled", page)
        self.assertIn("2 new, 1 updated, 9 unchanged", page)
        d = self.c.get(f"/sync/run/{rec['id']}")
        self.assertEqual(d.status_code, 200)
        self.assertIn("done in 3s", d.text)
        self.assertEqual(self.c.get("/sync/run/nope").status_code, 404)

    def test_notes_are_escaped(self):
        rec = runs.Run("full", trigger="cli").finish("failed", 1, note="<script>alert(1)</script>")
        self.assertNotIn("<script>alert", self.c.get(f"/sync/run/{rec['id']}").text)

    def test_banner_shows_on_every_page(self):
        runs.Run("incremental", trigger="scheduled").finish("failed", 1, note="network down")
        for u in ("/browse", "/search", "/sync"):  # not "/": the fake index.db here would fail its DB read
            self.assertIn("network down", self.c.get(u).text, u)
