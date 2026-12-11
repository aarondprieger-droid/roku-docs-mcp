r"""Tests for change detection, crawl-health coverage and their web pages. Temp data only."""
import contextlib
import io
import json
import sqlite3
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

from roku_docs import changes, coverage, lock, runs, sync

try:
    from fastapi.testclient import TestClient
    from roku_docs.web import app as A
except ImportError:
    A = None


class DataBase(unittest.TestCase):
    def setUp(self):
        d = self.dir = Path(tempfile.mkdtemp())
        C = changes.C
        for name, val in dict(DATA=d, PAGES=d / "pages", PREV=d / "prev", MANIFEST=d / "manifest.json", RUNS=d / "runs.jsonl",
                              NAV=d / "nav.json", LLMS=d / "llms.json", GONE=d / "gone.json", DB=d / "index.db").items():
            p = mock.patch.object(C, name, val)
            p.start()
            self.addCleanup(p.stop)
        p = mock.patch.object(lock, "LOCK", d / "sync.lock")
        p.start()
        self.addCleanup(p.stop)
        (d / "pages").mkdir()

    def put(self, pages: dict):
        """Write pages + a manifest with a hash per page (the hash is what the crawler would store)."""
        m = {}
        for slug, body in pages.items():
            (self.dir / "pages" / f"{slug}.md").write_text(body, "utf-8")
            m[slug] = {"hash": str(hash(body)), "fetched": "2026-12-01T00:00:00"}
        (self.dir / "manifest.json").write_text(json.dumps(m))


class ChangeTests(DataBase):
    def test_new_updated_removed_and_previous_text_kept(self):
        self.put({"a": "one\ntwo\n", "b": "same\n", "c": "gone soon\n"})
        snap = changes.snapshot()
        self.put({"a": "one\nTWO\nthree\n", "b": "same\n", "d": "brand new\n"})
        ch = changes.compare(snap, "run1", "2026-12-10T10:00:00")
        self.assertEqual((ch["new"], ch["updated"], ch["removed"]), (["d"], ["a"], ["c"]))
        self.assertEqual(ch["counts"], {"new": 1, "updated": 1, "removed": 1})
        self.assertEqual(changes.last_changed("a")["run"], "run1")
        self.assertIsNone(changes.last_changed("b"))
        kinds = [k for k, _ in changes.diff_lines("a")]
        self.assertIn("+", kinds)
        self.assertIn("-", kinds)
        text = {t for k, t in changes.diff_lines("a") if k == "+"}
        self.assertIn("TWO", text)

    def test_nothing_changed_writes_nothing(self):
        self.put({"a": "x\n"})
        ch = changes.compare(changes.snapshot(), "r", "t")
        self.assertEqual(ch["counts"], {"new": 0, "updated": 0, "removed": 0})
        self.assertFalse((self.dir / "prev").exists())

    def test_second_update_replaces_previous_version(self):
        self.put({"a": "v1\n"})
        s1 = changes.snapshot()
        self.put({"a": "v2\n"})
        changes.compare(s1, "r1", "t1")
        s2 = changes.snapshot()
        self.put({"a": "v3\n"})
        changes.compare(s2, "r2", "t2")
        self.assertEqual(changes.last_changed("a")["run"], "r2")
        self.assertIn(("-", "v2"), changes.diff_lines("a"))

    def test_lists_are_capped_but_counts_exact(self):
        self.put({})
        snap = changes.snapshot()
        with mock.patch.object(changes, "MAX_LISTED", 5):
            self.put({f"p{i}": str(i) for i in range(12)})
            ch = changes.compare(snap, "r", "t")
        self.assertEqual((len(ch["new"]), ch["counts"]["new"], ch["truncated"]), (5, 12, True))

    def test_sync_records_changes_in_the_ledger(self):
        self.put({"a": "old\n"})

        def crawl(**k):
            self.put({"a": "new text\n", "b": "fresh\n"})
            return {"new": 1, "updated": 1, "unchanged": 0, "failed": 0}
        with mock.patch.object(sys, "argv", ["sync"]), mock.patch.object(sync.crawler, "crawl", side_effect=crawl), \
                mock.patch.object(sync.indexer, "build", return_value=2), \
                contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaises(SystemExit):
                sync.main()
        r = runs.read()[0]
        self.assertEqual((r["changes"]["new"], r["changes"]["updated"]), (["b"], ["a"]))
        self.assertIsNotNone(changes.diff_lines("a"))


class CoverageTests(DataBase):
    def make_db(self, slugs):
        con = sqlite3.connect(self.dir / "index.db")
        con.execute("CREATE TABLE docs(slug TEXT PRIMARY KEY, title TEXT, url TEXT, updated_at TEXT, body TEXT)")
        for s in slugs:
            con.execute("INSERT INTO docs VALUES(?,?,?,?,?)", (s, s.upper(), "u", "t", f"body of {s}"))
        con.commit()
        con.close()

    def test_complete_mirror(self):
        self.put({"a": "x", "b": "y"})
        (self.dir / "nav.json").write_text(json.dumps([{"slug": "a"}, {"slug": "b"}]))
        (self.dir / "llms.json").write_text(json.dumps(["a", "b"]))
        self.make_db(["a", "b"])
        r = coverage.report(now=datetime(2026, 12, 10))
        self.assertTrue(r["ok"])
        self.assertEqual(r["counts"]["indexed"], 2)
        self.assertEqual(r["age"]["oldest_days"], 9)

    def test_gaps_are_reported(self):
        self.put({"a": "x", "extra": "z"})
        (self.dir / "nav.json").write_text(json.dumps([{"slug": "a"}, {"slug": "missing"}, {"slug": "dead"}]))
        (self.dir / "llms.json").write_text("[]")
        (self.dir / "gone.json").write_text(json.dumps(["dead"]))
        self.make_db(["a"])
        r = coverage.report()
        self.assertFalse(r["ok"])
        self.assertEqual(r["listed_not_indexed"], ["missing"])   # 'dead' is a known 404, not missing
        self.assertEqual(r["disk_not_indexed"], ["extra"])
        self.assertEqual(r["gone"], ["dead"])


@unittest.skipIf(A is None, "web deps missing")
class ChangeWebTests(CoverageTests):
    def setUp(self):
        super().setUp()
        self.c = TestClient(A.app, base_url="http://127.0.0.1:8787")

    def test_changes_diff_and_health_pages(self):
        self.put({"a": "line one\nline two\n"})
        snap = changes.snapshot()
        self.put({"a": "line one\nline <b>2</b>\n"})
        ch = changes.compare(snap, "r1", "2026-12-10T10:00:00")
        runs.Run("incremental", trigger="scheduled").finish("ok", 0, changes=ch)
        self.make_db(["a"])
        (self.dir / "nav.json").write_text(json.dumps([{"slug": "a", "label": "A", "level": 0, "crumbs": []}]))
        (self.dir / "llms.json").write_text('["a"]')
        page = self.c.get("/changes").text
        self.assertIn("1 updated", page)
        self.assertIn("/doc/a/diff", page)
        d = self.c.get("/doc/a/diff")
        self.assertEqual(d.status_code, 200)
        self.assertIn("&lt;b&gt;2&lt;/b&gt;", d.text)       # escaped, not injected
        self.assertNotIn("<b>2</b>", d.text)
        self.assertIn("View what changed", self.c.get("/doc/a").text)
        self.assertEqual(self.c.get("/health").status_code, 200)
        self.assertEqual(self.c.get("/doc/zzz/diff").status_code, 404)

    def test_changes_page_empty(self):
        self.make_db([])
        self.assertIn("No changes recorded yet", self.c.get("/changes").text)
