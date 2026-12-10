"""MCP server (stdio) exposing the local Roku docs mirror."""
import json
import re
import sqlite3

from mcp.server.fastmcp import FastMCP

from . import config as C

mcp = FastMCP("roku-docs")


def _db():
    if not C.DB.exists():
        raise RuntimeError("Index missing. Run: python -m roku_docs.sync")
    db = sqlite3.connect(f"file:{C.DB}?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    return db


def _fts_query(q: str, op: str) -> str:
    toks = re.findall(r"[\w.]+", q)
    return f" {op} ".join(f'"{t}"*' for t in toks)


_NAV = None


def _section(slug: str) -> str:
    """Breadcrumb from the site nav, e.g. 'BrightScript > Components'. Empty if unknown."""
    global _NAV
    if _NAV is None:
        nodes = json.loads(C.NAV.read_text("utf-8")) if C.NAV.exists() else []
        _NAV = {}
        for n in nodes:  # a category header shares its first child's slug; the deeper entry is the page
            if n["slug"] not in _NAV or n["level"] > _NAV[n["slug"]]["level"]:
                _NAV[n["slug"]] = n
    n = _NAV.get(slug)
    return " > ".join(n["crumbs"]) if n else ""


@mcp.tool()
def search_docs(query: str, limit: int = 8) -> str:
    """Full-text search of Roku developer docs (SceneGraph nodes, BrightScript components/APIs,
    ECP, certification, specs...). Returns slug, title, url and a snippet per hit. Use get_doc for full text."""
    db = _db()
    for op in ("AND", "OR"):
        fq = _fts_query(query, op)
        if not fq:
            return "Empty query."
        rows = db.execute(
            "SELECT slug, title, snippet(docs_fts,1,'[',']','...',24) AS s "
            "FROM docs_fts WHERE docs_fts MATCH ? ORDER BY bm25(docs_fts,10.0,1.0) LIMIT ?",
            (fq, limit)).fetchall()
        if rows:
            break
    if not rows:
        return "No results."
    return "\n\n".join(
        f"{r['slug']} — {r['title']}\n{C.BASE}/dev/docs/{r['slug']}\n{r['s']}" for r in rows)


@mcp.tool()
def get_doc(slug: str, max_chars: int = 30000) -> str:
    """Return the full markdown of one doc page by slug (e.g. 'roarray' or 'label'; full URLs and legacy nested paths are accepted).
    Truncated to max_chars; pass a larger value if needed."""
    db = _db()
    slug = slug.strip().removeprefix(C.BASE).removeprefix("/dev").removeprefix("/docs/").removesuffix(".md").strip("/").split("/")[-1].lower()
    r = db.execute("SELECT title, url, updated_at, body FROM docs WHERE slug=?", (slug,)).fetchone()
    if not r:
        return f"Not found: {slug}. Try search_docs or list_docs."
    body = r["body"]
    note = f"\n\n[truncated at {max_chars} of {len(body)} chars]" if len(body) > max_chars else ""
    sec = _section(slug)
    sec = f"Section: {sec}\n" if sec else ""
    return f"# {r['title']}\n{sec}Source: {r['url']} (updated {r['updated_at']})\n\n{body[:max_chars]}{note}"


@mcp.tool()
def list_docs(prefix: str = "", limit: int = 200) -> str:
    """List doc slugs and titles, optionally under a slug prefix (e.g. 'ro')."""
    rows = _db().execute(
        "SELECT slug, title FROM docs WHERE slug LIKE ? ORDER BY slug LIMIT ?",
        (prefix.strip("/") + "%", limit)).fetchall()
    return "\n".join(f"{r['slug']} — {r['title']}" for r in rows) or "No matches."


@mcp.tool()
def docs_status() -> str:
    """Report how many pages are indexed and when the mirror was last refreshed."""
    n = _db().execute("SELECT count(*) FROM docs").fetchone()[0]
    m = json.loads(C.MANIFEST.read_text("utf-8")) if C.MANIFEST.exists() else {}
    last = max((v.get("fetched", "") for v in m.values()), default="never")
    return f"{n} pages indexed; last fetch {last}. Refresh: python -m roku_docs.sync"


if __name__ == "__main__":
    mcp.run()
