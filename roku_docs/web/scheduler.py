"""Manage the weekly sync schedule: Windows Task Scheduler (schedule.ps1) or cron (schedule.sh)."""
import json
import re
import subprocess
import sys

from .. import config as C

DAYS = ["Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"]
TASK = "RokuDocsRefresh"
WIN = sys.platform == "win32"
_TIME = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")
_CRON = re.compile(r"^(\d+)\s+(\d+)\s+\*\s+\*\s+(\d)\s+(.*refresh\.sh)\s+# roku-docs-mcp refresh\s*$")
_PS = ["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass"]


class ScheduleError(RuntimeError):
    pass


def _run(cmd: list[str], timeout: int = 60) -> str:
    try:
        r = subprocess.run(cmd, cwd=C.ROOT, capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise ScheduleError(f"{type(e).__name__}: {e}")
    if r.returncode != 0:
        raise ScheduleError((r.stderr or r.stdout).strip() or f"exit {r.returncode}")
    return r.stdout


def validate(day: str, time: str) -> tuple[str, str]:
    if day not in DAYS:
        raise ScheduleError(f"Bad day: {day!r}")
    if not _TIME.match(time):
        raise ScheduleError("Time must be HH:MM (24h).")
    return day, time


_WIN_STATUS = f"""
$t = Get-ScheduledTask -TaskName '{TASK}' -ErrorAction SilentlyContinue
if (-not $t) {{ '{{"installed":false}}'; return }}
$i = Get-ScheduledTaskInfo -TaskName '{TASK}'
$tr = $t.Triggers | Select-Object -First 1
function D($d) {{ if ($d -and $d.Year -gt 2000) {{ $d.ToString('s') }} else {{ $null }} }}
[pscustomobject]@{{installed=$true; state=[string]$t.State; day=[string]$tr.DaysOfWeek;
  start=[string]$tr.StartBoundary; next=(D $i.NextRunTime); last=(D $i.LastRunTime);
  result=[int]$i.LastTaskResult}} | ConvertTo-Json -Compress
"""


def _days(v: str) -> str:
    """PowerShell serialises DaysOfWeek as a bitmask (Sunday=1 ... Saturday=64) or as names."""
    if str(v).isdigit():
        return ", ".join(d for i, d in enumerate(DAYS) if int(v) >> i & 1)
    return str(v)


def info() -> dict:
    out = {"supported": True, "platform": "Windows Task Scheduler" if WIN else "cron",
           "installed": False, "venv_ok": True}
    try:
        if WIN:
            out["venv_ok"] = (C.ROOT / ".venv" / "Scripts" / "python.exe").exists()
            d = json.loads(_run(_PS + ["-Command", _WIN_STATUS]) or "{}")
            if d.get("installed"):
                out.update(installed=True, state=d["state"], day=_days(d["day"]),
                           time=d["start"][11:16] if len(d["start"]) >= 16 else "",
                           next=d["next"], last=d["last"], result=d["result"])
        else:
            out["venv_ok"] = (C.ROOT / ".venv" / "bin" / "python").exists()
            try:
                tab = _run(["crontab", "-l"])
            except ScheduleError:
                tab = ""  # "no crontab for user" exits non-zero
            for line in tab.splitlines():
                m = _CRON.match(line)
                if m:
                    out.update(installed=True, state="cron", day=DAYS[int(m.group(3)) % 7],
                               time=f"{int(m.group(2)):02d}:{int(m.group(1)):02d}", line=line)
    except (ScheduleError, ValueError, KeyError) as e:
        out["error"] = str(e)
    return out


def install(day: str, time: str) -> str:
    day, time = validate(day, time)
    if WIN:
        return _run(_PS + ["-File", str(C.ROOT / "schedule.ps1"), "-Day", day, "-Time", time]).strip()
    # schedule.sh installs at minute 0 of the chosen hour
    return _run(["bash", str(C.ROOT / "schedule.sh"), str(DAYS.index(day)), str(int(time[:2]))]).strip()


def remove() -> str:
    if WIN:
        return _run(_PS + ["-File", str(C.ROOT / "schedule.ps1"), "-Remove"]).strip()
    return _run(["bash", str(C.ROOT / "schedule.sh"), "--remove"]).strip()


def run_now() -> str:
    """Start the task via the scheduler itself (Windows only); on cron use the Sync page instead."""
    if not WIN:
        raise ScheduleError("Use the Sync page to run a sync now.")
    _run(_PS + ["-Command", f"Start-ScheduledTask -TaskName '{TASK}'"])
    return f"Started '{TASK}'. Output goes to data/sync.log."
