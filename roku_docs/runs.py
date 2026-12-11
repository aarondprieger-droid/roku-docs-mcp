"""Run ledger: one JSON line per sync run, written by sync.py itself, so CLI, scheduled and web-started
runs all show up in the UI. Trigger comes from ROKU_DOCS_TRIGGER (scheduled | web | cli)."""
import json
import os
import sys
import uuid
from collections import deque
from datetime import datetime

from . import config as C

TAIL_LINES = 40
MAX_BYTES = 1_000_000
KEEP_AFTER_TRIM = 300


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


class _Tee:
    """File-like wrapper: writes through to the real stream and remembers the last lines."""

    def __init__(self, orig, sink):
        self._orig, self._sink = orig, sink

    def write(self, s):
        self._sink.feed(s)
        return self._orig.write(s)

    def flush(self):
        self._orig.flush()

    def __getattr__(self, name):
        return getattr(self._orig, name)


class Capture:
    def __init__(self):
        self.lines: deque[str] = deque(maxlen=TAIL_LINES)
        self._buf = ""

    def feed(self, s: str):
        self._buf += s
        *done, self._buf = self._buf.split("\n")
        for l in done:
            if l.strip():
                self.lines.append(l.rstrip("\r")[:300])

    def tail(self) -> list[str]:
        out = list(self.lines)
        if self._buf.strip():
            out.append(self._buf.strip()[:300])
        return out

    def __enter__(self):
        self._saved = (sys.stdout, sys.stderr)
        sys.stdout, sys.stderr = _Tee(sys.stdout, self), _Tee(sys.stderr, self)
        return self

    def __exit__(self, *exc):
        sys.stdout, sys.stderr = self._saved


class Run:
    def __init__(self, kind: str, trigger: str | None = None, job: str | None = None):
        self.rec = {"id": uuid.uuid4().hex[:10], "kind": kind,
                    "trigger": trigger or os.environ.get("ROKU_DOCS_TRIGGER") or "cli",
                    "job": job or os.environ.get("ROKU_DOCS_JOB") or None,
                    "started": _now(), "ended": None, "seconds": None, "code": None,
                    "status": "running", "stats": {}, "indexed": None, "changes": None, "note": "", "tail": []}
        self._t0 = datetime.now()
        self.capture = Capture()

    def finish(self, status: str, code: int, **fields):
        self.rec.update(fields)
        self.rec.update(status=status, code=code, ended=_now(),
                        seconds=round((datetime.now() - self._t0).total_seconds()),
                        tail=self.capture.tail())
        append(self.rec)
        return self.rec


def append(rec: dict):
    try:
        C.RUNS.parent.mkdir(parents=True, exist_ok=True)
        with open(C.RUNS, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False, default=str) + "\n")
        if C.RUNS.stat().st_size > MAX_BYTES:
            lines = C.RUNS.read_text("utf-8").splitlines()[-KEEP_AFTER_TRIM:]
            C.RUNS.write_text("\n".join(lines) + "\n", "utf-8")
    except OSError:
        pass  # the ledger is informational; never fail a sync over it


def read(limit: int = 100) -> list[dict]:
    """Newest first."""
    try:
        lines = C.RUNS.read_text("utf-8").splitlines()
    except OSError:
        return []
    out = []
    for l in reversed(lines):
        try:
            out.append(json.loads(l))
        except ValueError:
            continue
        if len(out) >= limit:
            break
    return out


def get(run_id: str) -> dict | None:
    return next((r for r in read(500) if r["id"] == run_id), None)


def append_if_missing(job_id: str, rec: dict):
    """The web app records runs whose process was killed before it could write its own entry."""
    if not any(r.get("job") == job_id for r in read(50)):
        append(rec)
