"""Detect what a sync changed (new / updated / removed pages) and keep the previous version of updated pages.

Works from manifest hashes before and after the run, so it covers any trigger and needs nothing from the crawler.
"""
import difflib
import json
from dataclasses import dataclass, field

from . import config as C

MAX_LISTED = 300  # per category in the ledger; counts are always exact


def _hashes() -> dict[str, str]:
    try:
        m = json.loads(C.MANIFEST.read_text("utf-8"))
    except (OSError, ValueError):
        return {}
    return {k.lower(): v.get("hash", "") for k, v in m.items()}


def _page(slug: str):
    return C.PAGES / f"{slug}.md"


@dataclass
class Snapshot:
    hashes: dict = field(default_factory=dict)
    bodies: dict = field(default_factory=dict)


def snapshot() -> Snapshot:
    """Hashes plus page text (about 13 MB) as they were before a crawl overwrites them."""
    snap = Snapshot(hashes=_hashes())
    for slug in snap.hashes:
        try:
            snap.bodies[slug] = _page(slug).read_text("utf-8")
        except OSError:
            pass
    return snap


def _safe(slug: str) -> str:
    return slug.replace("/", "__")


def _index() -> dict:
    try:
        return json.loads((C.PREV / "_index.json").read_text("utf-8"))
    except (OSError, ValueError):
        return {}


def compare(before: Snapshot, run_id: str, at: str) -> dict:
    """Diff against the new manifest, save previous text of updated pages, return the change summary."""
    after = _hashes()
    new = sorted(s for s in after if s not in before.hashes)
    removed = sorted(s for s in before.hashes if s not in after)
    updated = sorted(s for s in after if s in before.hashes and before.hashes[s] != after[s])
    if updated:
        C.PREV.mkdir(parents=True, exist_ok=True)
        idx = _index()
        for s in updated:
            if s in before.bodies:
                (C.PREV / f"{_safe(s)}.md").write_text(before.bodies[s], "utf-8")
                idx[s] = {"run": run_id, "at": at}
        (C.PREV / "_index.json").write_text(json.dumps(idx, indent=1), "utf-8")
    cut = lambda xs: xs[:MAX_LISTED]
    return {"new": cut(new), "updated": cut(updated), "removed": cut(removed),
            "counts": {"new": len(new), "updated": len(updated), "removed": len(removed)},
            "truncated": max(len(new), len(updated), len(removed)) > MAX_LISTED}


def last_changed(slug: str) -> dict | None:
    """{'run', 'at'} if a sync replaced this page and we still hold its previous version."""
    e = _index().get(slug)
    return e if e and (C.PREV / f"{_safe(slug)}.md").exists() else None


def diff_lines(slug: str) -> list[tuple[str, str]] | None:
    """Unified diff of previous -> current as [(kind, text)], kind in '+', '-', ' ', '@'. None if no previous."""
    prev = C.PREV / f"{_safe(slug)}.md"
    cur = _page(slug)
    if not prev.exists() or not cur.exists():
        return None
    a = prev.read_text("utf-8").splitlines()
    b = cur.read_text("utf-8").splitlines()
    out = []
    for l in difflib.unified_diff(a, b, "previous", "current", n=2, lineterm=""):
        if l.startswith(("---", "+++")):
            continue
        out.append(("@" if l.startswith("@@") else l[:1], l[1:] if not l.startswith("@@") else l))
    return out
