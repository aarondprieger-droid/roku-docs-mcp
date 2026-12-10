"""Build a SQLite FTS5 index from data/pages."""
import json
import re
import sqlite3

from . import config as C
from .crawler import parse_front

H1 = re.compile(r"^#\s+(.+)$", re.M)


def build(log=print) -> int:
    manifest = json.loads(C.MANIFEST.read_text("utf-8")) if C.MANIFEST.exists() else {}
    tmp = C.DB.with_suffix(".tmp")
    tmp.unlink(missing_ok=True)
    db = sqlite3.connect(tmp)
    db.executescript("""
        CREATE TABLE docs(slug TEXT PRIMARY KEY, title TEXT, url TEXT, updated_at TEXT, body TEXT);
        CREATE VIRTUAL TABLE docs_fts USING fts5(title, body, slug UNINDEXED,
            tokenize="porter unicode61 tokenchars '_'");
    """)
    n = 0
    for p in sorted(C.PAGES.rglob("*.md")):
        slug = p.relative_to(C.PAGES).as_posix()[:-3].lower()
        meta, body = parse_front(p.read_text("utf-8"))
        m = H1.search(body)
        title = m.group(1).strip() if m else slug
        url = f"{C.BASE}/dev/docs/{slug}"
        upd = meta.get("updatedAt") or manifest.get(slug, {}).get("updatedAt")
        if db.execute("SELECT 1 FROM docs WHERE slug=?", (slug,)).fetchone():
            continue
        db.execute("INSERT INTO docs VALUES(?,?,?,?,?)", (slug, title, url, upd, body))
        db.execute("INSERT INTO docs_fts(title,body,slug) VALUES(?,?,?)", (title, body, slug))
        n += 1
    db.commit()
    db.close()
    try:
        tmp.replace(C.DB)
    except PermissionError:
        # Windows: a running MCP server holds index.db open. Copy into it in place instead.
        log("index.db is in use; updating in place")
        live = sqlite3.connect(C.DB, timeout=60)
        live.execute("ATTACH ? AS new", (str(tmp),))
        with live:
            live.execute("DELETE FROM docs")
            live.execute("DELETE FROM docs_fts")
            live.execute("INSERT INTO docs SELECT * FROM new.docs")
            live.execute("INSERT INTO docs_fts(title,body,slug) SELECT title,body,slug FROM new.docs_fts")
        live.execute("DETACH new")
        live.close()
        tmp.unlink(missing_ok=True)
    log(f"indexed {n} pages")
    return n
