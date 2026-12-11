"""Dashboard/banner alerts: stale mirror, failed or incomplete last sync, missing or failing schedule."""
import json
import os
from datetime import datetime

from .. import config as C
from .. import runs
from .cache import cache

STALE_DAYS = float(os.environ.get("ROKU_DOCS_STALE_DAYS", "10"))
NEVER_RUN = 267011  # Task Scheduler's "task has not yet run"


def _last_fetch() -> str | None:
    try:
        m = json.loads(C.MANIFEST.read_text("utf-8"))
    except (OSError, ValueError):
        return None
    return max((v.get("fetched", "") for v in m.values()), default=None) or None


def _parse(ts: str | None):
    try:
        return datetime.fromisoformat(ts[:19]) if ts else None
    except ValueError:
        return None


def alerts(now: datetime | None = None, stale_days: float | None = None) -> list[dict]:
    try:
        return _alerts(now or datetime.now(), STALE_DAYS if stale_days is None else stale_days)
    except Exception:  # an alert bug must never take a page down
        return []


def _alerts(now: datetime, stale_days: float) -> list[dict]:
    out = []
    if not C.DB.exists():
        out.append({"level": "error", "text": "There is no search index yet.", "href": "/sync", "label": "Run a sync"})
    rs = runs.read(20)
    last = next((r for r in rs if r["status"] != "busy"), None)
    ok = next((r for r in rs if r["status"] == "ok"), None)
    ref = _parse(ok["ended"]) if ok else _parse(cache.get("last_fetch", _last_fetch, ttl=60)[0])
    if ref and (now - ref).total_seconds() > stale_days * 86400:
        days = int((now - ref).total_seconds() // 86400)
        out.append({"level": "warn", "text": f"The docs mirror is {days} days old.", "href": "/sync", "label": "Sync now"})
    if last and last["status"] in ("incomplete", "failed", "interrupted"):
        why = last.get("note") or (last.get("tail") or [""])[-1]
        out.append({"level": "warn", "href": f"/sync/run/{last['id']}", "label": "Details",
                    "text": f"The last sync ({last['started'].replace('T', ' ')}, {last['trigger']}) {last['status']}"
                            + (f": {why[:140]}" if why else ".")})
    sched = cache.peek("sched")
    if sched and not sched.get("error"):
        if not sched.get("installed"):
            out.append({"level": "info", "text": "No weekly sync is scheduled.", "href": "/schedule", "label": "Schedule one"})
        elif sched.get("result") not in (0, None, NEVER_RUN):
            out.append({"level": "warn", "text": f"The scheduled task's last result was {sched['result']}.",
                        "href": "/schedule", "label": "Check it"})
    return out
