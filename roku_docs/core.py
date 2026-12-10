"""Structured read-only access to the docs mirror (used by the web app).

Mirrors the logic in server.py but returns data instead of formatted text.
"""
import json
import re
import sqlite3

from . import config as C


class IndexMissing(RuntimeError):
    pass


def db():
    if not C.DB.exists():
        raise IndexMissing("Index missing. Run a sync first.")
    con = sqlite3.connect(f"file:{C.DB}?mode=ro", uri=True, timeout=30)
    con.row_factory = sqlite3.Row
    return con


def normalize_slug(slug: str) -> str:
    return (slug.strip().removeprefix(C.BASE).removeprefix("/dev").removeprefix("/docs/")
            .removesuffix(".md").strip("/").split("/")[-1].lower())


def _fts_query(q: str, op: str) -> str:
    return f" {op} ".join(f'"{t}"*' for t in re.findall(r"[\w.]+", q))


def search(query: str, limit: int = 20, marks: tuple[str, str] = ("\x02", "\x03")) -> list[dict]:
    con = db()
    try:
        for op in ("AND", "OR"):
            fq = _fts_query(query, op)
            if not fq:
                return []
            rows = con.execute(
                "SELECT slug, title, snippet(docs_fts,1,?,?,'...',24) AS snip "
                "FROM docs_fts WHERE docs_fts MATCH ? ORDER BY bm25(docs_fts,10.0,1.0) LIMIT ?",
                (marks[0], marks[1], fq, limit)).fetchall()
            if rows:
                return [dict(r) for r in rows]
        return []
    finally:
        con.close()


def get_doc(slug: str) -> dict | None:
    slug = normalize_slug(slug)
    con = db()
    try:
        r = con.execute("SELECT slug, title, url, updated_at, body FROM docs WHERE slug=?", (slug,)).fetchone()
    finally:
        con.close()
    if not r:
        return None
    d = dict(r)
    d["section"] = section(slug)
    return d


def list_docs(prefix: str = "", limit: int = 200) -> list[dict]:
    con = db()
    try:
        return [dict(r) for r in con.execute(
            "SELECT slug, title FROM docs WHERE slug LIKE ? ORDER BY slug LIMIT ?",
            (prefix.strip("/") + "%", limit))]
    finally:
        con.close()


def _nav() -> list[dict]:
    return json.loads(C.NAV.read_text("utf-8")) if C.NAV.exists() else []


def section(slug: str) -> str:
    best = None
    for n in _nav():
        if n["slug"] == slug and (best is None or n["level"] > best["level"]):
            best = n
    return " > ".join(best["crumbs"]) if best else ""


def nav_tree() -> list[dict]:
    """Flat nav list (document order) annotated with has_children, for rendering a collapsible tree."""
    nav = _nav()
    for i, n in enumerate(nav):
        n["has_children"] = i + 1 < len(nav) and nav[i + 1]["level"] > n["level"]
    return nav


def status() -> dict:
    out = {"indexed": 0, "last_fetch": None, "pages_on_disk": 0, "index_bytes": 0,
           "index_ok": C.DB.exists(), "last_sync_line": None}
    if C.DB.exists():
        con = db()
        try:
            out["indexed"] = con.execute("SELECT count(*) FROM docs").fetchone()[0]
        finally:
            con.close()
        out["index_bytes"] = C.DB.stat().st_size
    if C.MANIFEST.exists():
        m = json.loads(C.MANIFEST.read_text("utf-8"))
        out["last_fetch"] = max((v.get("fetched", "") for v in m.values()), default=None)
    if C.PAGES.exists():
        out["pages_on_disk"] = sum(1 for _ in C.PAGES.rglob("*.md"))
    log = C.DATA / "sync.log"
    if log.exists():
        lines = [l for l in log.read_text("utf-8", errors="replace").splitlines() if l.strip()]
        out["last_sync_line"] = lines[-1] if lines else None
    return out
