"""Local log of MCP tool calls, so the web UI can show what assistants ask for and what they fail to find.

Stored only in data/usage.db on this machine. Many Claude sessions each run their own server process, so this
uses SQLite WAL with a short busy timeout, and logging can never raise into (or slow down) a tool call.
Off switches: ROKU_DOCS_LOG=0, or the data/usage.off marker file (the web UI's Pause button).
"""
import contextvars
import json
import os
import random
import sqlite3
import time
from datetime import datetime, timedelta

from . import config as C

ACTIVE = False          # only the MCP server process turns this on, so the web playground is never logged
RETENTION_DAYS = 90
MAX_ROWS = 100_000

_hits: contextvars.ContextVar = contextvars.ContextVar("hits", default=None)

SCHEMA = """
CREATE TABLE IF NOT EXISTS calls(
  id INTEGER PRIMARY KEY, ts TEXT NOT NULL, tool TEXT NOT NULL, q TEXT, args TEXT,
  hits INTEGER, ms INTEGER, ok INTEGER NOT NULL DEFAULT 1, error TEXT, client TEXT);
CREATE INDEX IF NOT EXISTS calls_ts ON calls(ts);
CREATE INDEX IF NOT EXISTS calls_tool_q ON calls(tool, q);
"""
KEY_ARG = {"search_docs": "query", "get_doc": "slug", "list_docs": "prefix"}


def enabled() -> bool:
    return os.environ.get("ROKU_DOCS_LOG") != "0" and not C.USAGE_OFF.exists()


def _connect(timeout: float = 1.0) -> sqlite3.Connection:
    C.USAGE.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(C.USAGE, timeout=timeout)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")
    con.executescript(SCHEMA)
    return con


# ---- writing (called from the MCP server) --------------------------------
def note(hits: int):
    """A tool calls this to say how many results it returned."""
    _hits.set(hits)


def begin():
    _hits.set(None)
    return time.perf_counter()


def finish(tool: str, args: dict, t0: float, error: str | None = None, client: str | None = None):
    """Record one call. Swallows every error: logging must not affect the tool."""
    try:
        if not enabled():
            return
        q = args.get(KEY_ARG.get(tool, ""), None)
        q = str(q).strip()[:300] if q is not None else None
        hits = _hits.get()
        con = _connect()
        try:
            with con:
                con.execute("INSERT INTO calls(ts,tool,q,args,hits,ms,ok,error,client) VALUES(?,?,?,?,?,?,?,?,?)",
                            (datetime.now().isoformat(timespec="seconds"), tool, q,
                             json.dumps(args, default=str)[:1000], hits, round((time.perf_counter() - t0) * 1000),
                             0 if error else 1, error, client))
                if random.random() < 0.01:
                    prune(con)
        finally:
            con.close()
    except Exception:
        pass


def prune(con: sqlite3.Connection):
    cutoff = (datetime.now() - timedelta(days=RETENTION_DAYS)).isoformat(timespec="seconds")
    con.execute("DELETE FROM calls WHERE ts < ?", (cutoff,))
    con.execute("DELETE FROM calls WHERE id <= (SELECT max(id) FROM calls) - ?", (MAX_ROWS,))


# ---- reading (web UI) ------------------------------------------------------
def _since(days: int) -> str:
    return (datetime.now() - timedelta(days=days)).isoformat(timespec="seconds")


def _rows(sql: str, params=()) -> list[dict]:
    if not C.USAGE.exists():
        return []
    con = _connect(timeout=5)
    try:
        return [dict(r) for r in con.execute(sql, params)]
    finally:
        con.close()


def summary(days: int = 7) -> dict:
    s = _since(days)
    tools = _rows("SELECT tool, count(*) n, sum(ok=0) errors, round(avg(ms)) avg_ms, "
                  "sum(hits=0) empty FROM calls WHERE ts>=? GROUP BY tool ORDER BY n DESC", (s,))
    total = sum(t["n"] for t in tools)
    searches = next((t for t in tools if t["tool"] == "search_docs"), None)
    clients = _rows("SELECT coalesce(client,'unknown') client, count(*) n FROM calls WHERE ts>=? "
                    "GROUP BY 1 ORDER BY n DESC", (s,))
    return {"total": total, "tools": tools, "clients": clients,
            "search_empty_rate": (searches["empty"] or 0) / searches["n"] if searches and searches["n"] else 0.0,
            "errors": sum(t["errors"] or 0 for t in tools)}


def daily(days: int = 14) -> list[dict]:
    rows = {r["d"]: r["n"] for r in _rows(
        "SELECT substr(ts,1,10) d, count(*) n FROM calls WHERE ts>=? GROUP BY 1", (_since(days),))}
    out = []
    for i in range(days - 1, -1, -1):
        d = (datetime.now() - timedelta(days=i)).date().isoformat()
        out.append({"day": d, "n": rows.get(d, 0)})
    return out


def top(tool: str, days: int = 7, limit: int = 15, only_empty: bool = False) -> list[dict]:
    having = "AND hits=0" if only_empty else ""
    return _rows(f"SELECT lower(q) q, count(*) n, max(ts) last, round(avg(hits),1) avg_hits FROM calls "
                 f"WHERE tool=? AND ts>=? AND q IS NOT NULL AND q!='' {having} GROUP BY lower(q) "
                 f"ORDER BY n DESC, last DESC LIMIT ?", (tool, _since(days), limit))


def slowest(days: int = 7, limit: int = 8) -> list[dict]:
    return _rows("SELECT ts, tool, q, ms, hits FROM calls WHERE ts>=? ORDER BY ms DESC LIMIT ?", (_since(days), limit))


def recent(limit: int = 25) -> list[dict]:
    return _rows("SELECT ts, tool, q, hits, ms, ok, error, client FROM calls ORDER BY id DESC LIMIT ?", (limit,))


def clear() -> int:
    if not C.USAGE.exists():
        return 0
    con = _connect(timeout=5)
    try:
        with con:
            n = con.execute("SELECT count(*) FROM calls").fetchone()[0]
            con.execute("DELETE FROM calls")
        con.execute("VACUUM")
        return n
    finally:
        con.close()


def set_paused(paused: bool):
    if paused:
        C.USAGE_OFF.parent.mkdir(parents=True, exist_ok=True)
        C.USAGE_OFF.write_text("paused from the web UI\n")
    else:
        C.USAGE_OFF.unlink(missing_ok=True)
