"""Crawl health: how complete and fresh is the mirror, and what is known to be missing."""
import json
from datetime import datetime

from . import config as C


def _json(path, default):
    try:
        return json.loads(path.read_text("utf-8"))
    except (OSError, ValueError):
        return default


def report(now: datetime | None = None) -> dict:
    now = now or datetime.now()
    nav = {n["slug"].lower() for n in _json(C.NAV, [])}
    llms = {s.lower() for s in _json(C.LLMS, [])}
    gone = {s.lower() for s in _json(C.GONE, [])}
    manifest = {k.lower(): v for k, v in _json(C.MANIFEST, {}).items()}
    on_disk = {p.relative_to(C.PAGES).as_posix()[:-3].lower() for p in C.PAGES.rglob("*.md")} if C.PAGES.exists() else set()
    indexed = set()
    if C.DB.exists():
        import sqlite3
        con = sqlite3.connect(f"file:{C.DB}?mode=ro", uri=True, timeout=30)
        try:
            indexed = {r[0] for r in con.execute("SELECT slug FROM docs")}
        finally:
            con.close()
    listed = nav | llms
    ages = []
    for v in manifest.values():
        try:
            ages.append((now - datetime.fromisoformat(v["fetched"][:19])).days)
        except (KeyError, ValueError):
            pass
    return {
        "counts": {"nav": len(nav), "llms": len(llms), "manifest": len(manifest), "on_disk": len(on_disk),
                   "indexed": len(indexed), "gone": len(gone)},
        "listed_not_indexed": sorted(listed - indexed - gone),
        "indexed_not_listed": sorted(indexed - listed),
        "disk_not_indexed": sorted(on_disk - indexed),
        "index_not_on_disk": sorted(indexed - on_disk),
        "gone": sorted(gone),
        "age": {"oldest_days": max(ages) if ages else None, "newest_days": min(ages) if ages else None,
                "older_than_30d": sum(1 for a in ages if a > 30)},
        "ok": not (listed - indexed - gone) and on_disk == indexed,
    }
