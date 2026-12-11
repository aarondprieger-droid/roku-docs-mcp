r"""Tests for the schedule manager. All subprocess calls are mocked: never touches the real scheduler."""
import json
import unittest
from unittest import mock

try:
    from fastapi.testclient import TestClient
    from roku_docs.web import app as A, scheduler as S
except ImportError:
    A = None


@unittest.skipIf(A is None, "web deps missing")
class ScheduleTests(unittest.TestCase):
    def test_days_bitmask(self):
        self.assertEqual(S._days("1"), "Sunday")
        self.assertEqual(S._days("2"), "Monday")
        self.assertEqual(S._days("65"), "Sunday, Saturday")
        self.assertEqual(S._days("Tuesday"), "Tuesday")

    def test_validation_rejects_bad_input(self):
        for day, t in [("Funday", "03:00"), ("Sunday", "3am"), ("Sunday", "24:00"), ("Sunday", "03:00'; rm")]:
            with self.assertRaises(S.ScheduleError):
                S.validate(day, t)
        self.assertEqual(S.validate("Monday", "04:30"), ("Monday", "04:30"))

    def test_install_windows_command(self):
        with mock.patch.object(S, "WIN", True), mock.patch.object(S, "_run", return_value="ok\n") as r:
            S.install("Monday", "04:30")
        cmd = r.call_args[0][0]
        self.assertEqual(cmd[-4:], ["-Day", "Monday", "-Time", "04:30"])
        self.assertTrue(any(c.endswith("schedule.ps1") for c in cmd))

    def test_install_posix_command_uses_day_index_and_hour(self):
        with mock.patch.object(S, "WIN", False), mock.patch.object(S, "_run", return_value="") as r:
            S.install("Monday", "04:30")
        self.assertEqual(r.call_args[0][0][-2:], ["1", "4"])

    def test_posix_info_parses_crontab(self):
        tab = "0 4 * * 1 /home/u/roku-docs-mcp/refresh.sh # roku-docs-mcp refresh\n"
        with mock.patch.object(S, "WIN", False), mock.patch.object(S, "_run", return_value=tab):
            i = S.info()
        self.assertTrue(i["installed"])
        self.assertEqual((i["day"], i["time"]), ("Monday", "04:00"))

    def test_windows_info(self):
        d = {"installed": True, "state": "Ready", "day": "1", "start": "2026-12-06T03:00:00",
             "next": "2026-12-13T03:00:00", "last": None, "result": 0}
        with mock.patch.object(S, "WIN", True), mock.patch.object(S, "_run", return_value=json.dumps(d)):
            i = S.info()
        self.assertEqual((i["day"], i["time"]), ("Sunday", "03:00"))

    def test_routes_need_token_and_surface_errors(self):
        from roku_docs.web.cache import cache
        cache.clear()
        c = TestClient(A.app, base_url="http://127.0.0.1:8787")
        self.assertEqual(c.post("/schedule/set", data={"day": "Monday", "time": "04:00"}).status_code, 403)
        self.assertEqual(c.post("/schedule/remove").status_code, 403)
        with mock.patch.object(S, "info", return_value={"installed": False, "platform": "x", "venv_ok": True}):
            r = c.post("/schedule/set", data={"day": "Funday", "time": "04:00"}, headers={"x-token": A.TOKEN})
        self.assertEqual(r.status_code, 200)
        self.assertIn("Bad day", r.text)
