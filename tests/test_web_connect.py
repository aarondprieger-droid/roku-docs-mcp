r"""Tests for MCP registration. Uses a temp Desktop config and a mocked `claude` CLI: never touches real settings."""
import asyncio
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

try:
    from fastapi.testclient import TestClient
    from roku_docs.web import app as A, mcpreg as M
except ImportError:
    A = None

GET_OUT = """roku-docs:
  Scope: User config (available in all your projects)
  Status: \u2714 Connected
  Type: stdio
  Command: C:\\x\\python.exe
  Args: -m roku_docs.server
  Environment:
    PYTHONPATH=C:\\x

To remove this server, run: claude mcp remove roku-docs -s user
"""


def cp(code=0, out="", err=""):
    return subprocess.CompletedProcess([], code, out, err)


@unittest.skipIf(A is None, "web deps missing")
class ConnectTests(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.cfg = self.dir / "claude_desktop_config.json"
        p = mock.patch.object(M, "desktop_path", return_value=self.cfg)
        p.start()
        self.addCleanup(p.stop)

    def test_parse_get(self):
        d = M.parse_get(GET_OUT)
        self.assertEqual(d["scope_flag"], "user")
        self.assertEqual(d["args"], ["-m", "roku_docs.server"])
        self.assertEqual(d["env"], {"PYTHONPATH": "C:\\x"})
        self.assertIn("Connected", d["status"])

    def test_desktop_register_preserves_other_settings_and_backs_up(self):
        self.cfg.write_text(json.dumps({"preferences": {"a": 1}, "mcpServers": {"other": {"command": "x"}}}))
        msg = M.desktop_register()
        d = json.loads(self.cfg.read_text())
        self.assertEqual(d["preferences"], {"a": 1})
        self.assertEqual(d["mcpServers"]["other"], {"command": "x"})
        self.assertEqual(d["mcpServers"]["roku-docs"]["args"], M.server_spec()["args"])
        self.assertEqual(len(list(self.dir.glob("*.bak-*"))), 1)
        self.assertIn("backup", msg)
        self.assertTrue(M.desktop_status()["current"])

    def test_desktop_register_creates_missing_file_and_remove_roundtrip(self):
        M.desktop_register()
        self.assertTrue(M.desktop_status()["registered"])
        M.desktop_remove()
        self.assertEqual(json.loads(self.cfg.read_text())["mcpServers"], {})
        self.assertFalse(M.desktop_status()["registered"])

    def test_invalid_json_is_not_overwritten(self):
        self.cfg.write_text("{ not json")
        with self.assertRaises(M.RegError):
            M.desktop_register()
        self.assertEqual(self.cfg.read_text(), "{ not json")

    def test_stale_entry_flagged(self):
        self.cfg.write_text(json.dumps({"mcpServers": {"roku-docs": {"command": "C:\\old\\python.exe", "args": []}}}))
        st = M.desktop_status()
        self.assertTrue(st["registered"])
        self.assertFalse(st["current"])

    def test_code_status_not_registered(self):
        with mock.patch.object(M, "_claude", return_value="claude"), mock.patch.object(M, "_cli", return_value=cp(1, "", "No MCP server")):
            self.assertFalse(M.code_status()["registered"])

    def test_code_register_removes_stale_then_adds(self):
        calls = []

        def fake(*a, **k):
            calls.append(a)
            return cp(0, GET_OUT) if a[:2] == ("mcp", "get") else cp(0)
        with mock.patch.object(M, "_claude", return_value="claude"), mock.patch.object(M, "_cli", side_effect=fake):
            M.code_register()
        verbs = [c[1] for c in calls]
        self.assertEqual(verbs, ["get", "get", "remove", "add"])
        add = calls[-1]
        self.assertIn("--", add)
        self.assertEqual(add[add.index("--") + 1], M.server_spec()["command"])

    def test_failed_add_restores_previous_registration(self):
        calls = []

        def fake(*a, **k):
            calls.append(a)
            if a[:2] == ("mcp", "get"):
                return cp(0, GET_OUT)
            if a[:2] == ("mcp", "add") and len(calls) < 5:  # first add (new spec) fails
                return cp(1, "", "boom")
            return cp(0)
        with mock.patch.object(M, "_claude", return_value="claude"), mock.patch.object(M, "_cli", side_effect=fake):
            with self.assertRaises(M.RegError) as cm:
                M.code_register()
        self.assertIn("restored", str(cm.exception))
        adds = [c for c in calls if c[:2] == ("mcp", "add")]
        self.assertEqual(len(adds), 2)
        self.assertEqual(adds[1][adds[1].index("--") + 1], "C:\\x\\python.exe")  # old command re-added

    def test_failed_add_with_no_previous_registration_just_raises(self):
        def fake(*a, **k):
            return cp(1, "", "No MCP server") if a[:2] == ("mcp", "get") else cp(1, "", "boom")
        with mock.patch.object(M, "_claude", return_value="claude"), mock.patch.object(M, "_cli", side_effect=fake):
            with self.assertRaisesRegex(M.RegError, "boom"):
                M.code_register()

    def test_routes_need_token(self):
        c = TestClient(A.app, base_url="http://127.0.0.1:8787")
        for a in ("code-register", "desktop-register", "desktop-remove", "code-remove", "test"):
            self.assertEqual(c.post(f"/connect/{a}").status_code, 403, a)
        self.assertEqual(c.post("/connect/bogus", headers={"x-token": A.TOKEN}).status_code, 404)

    def test_server_test_runs_real_server(self):
        r = asyncio.run(M.test_server())
        self.assertTrue(r["ok"], r)
        self.assertEqual(sorted(r["tools"]), ["docs_status", "get_doc", "list_docs", "search_docs"])
