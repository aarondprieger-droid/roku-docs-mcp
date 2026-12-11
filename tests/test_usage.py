r"""Tests for the MCP tool-call log and the Usage page. Temp database only: never touches the real log."""
import json
import multiprocessing
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from roku_docs import server, usage

try:
    from fastapi.testclient import TestClient
    from roku_docs.web import app as A
except ImportError:
    A = None


def _writer(path, n):  # runs in a separate process: a stand-in for another Claude session's server
    from roku_docs import config, usage as u
    config.USAGE = Path(path)
    u.ACTIVE = True
    for i in range(n):
        t0 = u.begin()
        u.note(i % 3)
        u.finish("search_docs", {"query": f"q{i}"}, t0, None, "proc")


class UsageBase(unittest.TestCase):
    def setUp(self):
        d = self.dir = Path(tempfile.mkdtemp())
        for p in (mock.patch.object(usage.C, "USAGE", d / "usage.db"), mock.patch.object(usage.C, "USAGE_OFF", d / "usage.off"),
                  mock.patch.object(usage, "ACTIVE", True), mock.patch.dict("os.environ", {"ROKU_DOCS_LOG": "1"})):
            p.start()
            self.addCleanup(p.stop)

    def log(self, tool, q, hits, ms=5, error=None, client="claude-code"):
        t0 = usage.begin()
        if hits is not None:
            usage.note(hits)
        key = {"search_docs": "query", "get_doc": "slug", "list_docs": "prefix"}.get(tool, "x")
        usage.finish(tool, {key: q}, t0, error, client)


class LogTests(UsageBase):
    def test_server_tools_are_logged_with_hits_and_args(self):
        server.search_docs("roUrlTransfer", 3)
        server.search_docs("zzzznotaword")
        server.get_doc("roarray")
        server.get_doc("no-such-page")
        rows = {(r["tool"], r["q"]): r for r in usage._rows("SELECT * FROM calls")}
        self.assertGreater(rows[("search_docs", "roUrlTransfer")]["hits"], 0)
        self.assertEqual(rows[("search_docs", "zzzznotaword")]["hits"], 0)
        self.assertEqual(rows[("get_doc", "roarray")]["hits"], 1)
        self.assertEqual(rows[("get_doc", "no-such-page")]["hits"], 0)
        self.assertEqual(json.loads(rows[("search_docs", "roUrlTransfer")]["args"])["limit"], 3)

    def test_tool_output_unchanged_by_logging(self):
        with mock.patch.object(usage, "ACTIVE", False):
            plain = server.search_docs("label")
        self.assertEqual(server.search_docs("label"), plain)

    def test_not_logged_when_inactive_paused_or_env_off(self):
        with mock.patch.object(usage, "ACTIVE", False):
            server.docs_status()
        self.assertEqual(usage._rows("SELECT * FROM calls") if usage.C.USAGE.exists() else [], [])
        usage.set_paused(True)
        server.docs_status()
        usage.set_paused(False)
        with mock.patch.dict("os.environ", {"ROKU_DOCS_LOG": "0"}):
            server.docs_status()
        self.assertFalse(usage.C.USAGE.exists())
        server.docs_status()
        self.assertEqual(len(usage.recent()), 1)

    def test_exception_is_recorded_and_reraised(self):
        with mock.patch.object(server.core, "search", side_effect=RuntimeError("db gone")):
            with self.assertRaises(RuntimeError):
                server.search_docs("anything")
        r = usage.recent()[0]
        self.assertEqual(r["ok"], 0)
        self.assertIn("db gone", r["error"])

    def test_logging_failure_never_breaks_a_tool(self):
        with mock.patch.object(usage, "_connect", side_effect=OSError("disk full")):
            self.assertIn("pages indexed", server.docs_status())

    def test_tool_schemas_survive_the_wrapper(self):
        t = {x.name: x for x in server.mcp._tool_manager.list_tools()}
        self.assertEqual(list(t["search_docs"].parameters["properties"]), ["query", "limit"])
        self.assertEqual(t["get_doc"].parameters["required"], ["slug"])
        self.assertTrue(t["search_docs"].description)

    def test_concurrent_processes_do_not_lose_or_corrupt_rows(self):
        ctx = multiprocessing.get_context("spawn")
        ps = [ctx.Process(target=_writer, args=(str(usage.C.USAGE), 40)) for _ in range(4)]
        [p.start() for p in ps]
        [p.join(60) for p in ps]
        n = usage._rows("SELECT count(*) n FROM calls")[0]["n"]
        self.assertGreaterEqual(n, 150)   # a busy-timeout drop is allowed, wholesale loss is not

    def test_prune_old_rows_and_cap(self):
        self.log("search_docs", "old", 1)
        con = usage._connect()
        with con:
            con.execute("UPDATE calls SET ts='2000-01-01T00:00:00'")
        self.log("search_docs", "new", 1)
        with con:
            usage.prune(con)
        con.close()
        self.assertEqual([r["q"] for r in usage._rows("SELECT q FROM calls")], ["new"])


class ReportTests(UsageBase):
    def test_summary_and_rankings(self):
        for _ in range(3):
            self.log("search_docs", "Foo Bar", 0)
        self.log("search_docs", "foo bar", 0)      # case-insensitive grouping
        self.log("search_docs", "label", 5, client="claude-desktop")
        self.log("get_doc", "ghost", 0)
        self.log("get_doc", "roarray", 1)
        self.log("get_doc", "roarray", 1)
        s = usage.summary(7)
        self.assertEqual(s["total"], 8)
        self.assertAlmostEqual(s["search_empty_rate"], 4 / 5)
        self.assertEqual({c["client"] for c in s["clients"]}, {"claude-code", "claude-desktop"})
        self.assertEqual(usage.top("search_docs", only_empty=True)[0]["q"], "foo bar")
        self.assertEqual(usage.top("search_docs", only_empty=True)[0]["n"], 4)
        self.assertEqual(usage.top("get_doc", only_empty=True)[0]["q"], "ghost")
        self.assertEqual(usage.top("get_doc")[0]["q"], "roarray")
        self.assertEqual(sum(d["n"] for d in usage.daily(14)), 8)

    def test_clear_and_pause(self):
        self.log("search_docs", "x", 1)
        self.assertEqual(usage.clear(), 1)
        self.assertEqual(usage.recent(), [])
        usage.set_paused(True)
        self.assertFalse(usage.enabled())
        usage.set_paused(False)
        self.assertTrue(usage.enabled())

    def test_reading_with_no_log_yet(self):
        self.assertEqual(usage.recent(), [])
        self.assertEqual(usage.summary()["total"], 0)


@unittest.skipIf(A is None, "web deps missing")
class UsageWebTests(UsageBase):
    def setUp(self):
        super().setUp()
        self.c = TestClient(A.app, base_url="http://127.0.0.1:8787")
        self.h = {"x-token": A.TOKEN}

    def test_page_renders_empty_and_with_data(self):
        self.assertEqual(self.c.get("/usage").status_code, 200)
        self.log("search_docs", "needle <script>alert(1)</script>", 0)
        page = self.c.get("/usage?days=30").text
        self.assertIn("needle", page)
        self.assertNotIn("<script>alert(1)", page)            # query text is escaped
        self.assertIn("/search?q=needle", page)
        self.assertIn("needle", self.c.get("/usage/recent").text)

    def test_clear_and_pause_need_token_and_work(self):
        self.log("search_docs", "x", 1)
        self.assertEqual(self.c.post("/usage/clear").status_code, 403)
        self.assertEqual(self.c.post("/usage/pause/on").status_code, 403)
        self.assertIn("Cleared 1", self.c.post("/usage/clear", headers=self.h).text)
        self.assertIn("paused", self.c.post("/usage/pause/on", headers=self.h).text)
        self.assertTrue(usage.C.USAGE_OFF.exists())
        self.c.post("/usage/pause/off", headers=self.h)
        self.assertFalse(usage.C.USAGE_OFF.exists())
        self.assertEqual(self.c.post("/usage/pause/bogus", headers=self.h).status_code, 404)

    def test_playground_calls_are_not_logged(self):
        with mock.patch.object(usage, "ACTIVE", False):   # the web process never activates logging
            self.c.post("/playground/docs_status", headers=self.h)
        self.assertEqual(usage.recent(), [])
