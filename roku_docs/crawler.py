"""Crawl developer.roku.com docs as markdown into data/pages, incrementally."""
import hashlib
import html
import json
import re
import time
from collections import deque
from html.parser import HTMLParser

import httpx

from . import config as C

LOCALE = re.compile(r"^(?:[a-z]{2}-[a-z]{2})$")
LINK = re.compile(r"\]\(([^)\s]+)")
LLMS_LINK = re.compile(r"\]\((https?://[^)\s]+)\)")
HREF = re.compile(r'href="([^"]+)"')


def slug_from_url(url: str) -> str | None:
    """Return canonical doc slug (path after /docs/) or None if not a docs page."""
    if url.startswith("/"):
        url = C.BASE + url
    if not url.startswith(C.BASE):
        return None
    path = url[len(C.BASE):].split("#")[0].split("?")[0]
    parts = [p for p in path.split("/") if p]
    if parts and parts[0] == "dev":
        parts = parts[1:]
    if parts and LOCALE.match(parts[0]):
        parts = parts[1:]
    if not parts or parts[0] != "docs" or len(parts) < 2:
        return None
    slug = parts[-1]  # ReadMe slugs are flat; legacy nested paths resolve by last segment
    if slug.endswith(".md"):
        slug = slug[:-3]
    return slug.lower() or None  # lowercase: Windows is case-insensitive, links vary in case


def extract_links(md: str) -> set[str]:
    out = set()
    for raw in LINK.findall(md) + HREF.findall(md):
        if raw.startswith(("http", "/")):
            s = slug_from_url(raw)
            if s:
                out.add(s)
    return out


def parse_front(md: str) -> tuple[dict, str]:
    meta, body = {}, md
    if md.startswith("---"):
        end = md.find("\n---", 3)
        if end != -1:
            for line in md[3:end].splitlines():
                if ":" in line and not line.startswith(" "):
                    k, v = line.split(":", 1)
                    meta[k.strip()] = v.strip()
            body = md[end + 4:].lstrip("\n")
    return meta, body


def fetch(client: httpx.Client, slug: str, etag: str | None):
    headers = {"If-None-Match": etag} if etag else {}
    url = f"{C.FETCH_PREFIX}{slug}.md"
    for attempt in range(C.MAX_RETRIES):
        time.sleep(C.DELAY_SECONDS * (2 ** attempt if attempt else 1))
        try:
            r = client.get(url, headers=headers, follow_redirects=True)
        except httpx.HTTPError:
            continue
        if r.status_code == 304:
            return "unchanged", None, etag
        ctype = r.headers.get("content-type", "")
        if r.status_code == 200 and "html" not in ctype.lower() and not r.text.lstrip().startswith("<"):
            return "ok", r.text, r.headers.get("etag")
        if r.status_code == 404:
            return "missing", None, None
        # 429 / error pages served as 200 HTML -> back off and retry
    return "failed", None, None


class _NavParser(HTMLParser):
    """Reads the docs sidebar (nested ul/li of a.Sidebar-link) into a flat, ordered list."""

    def __init__(self):
        super().__init__()
        self.depth = 0
        self.base = None
        self.last = {}
        self.nodes = []
        self.cur = None

    def handle_starttag(self, tag, attrs):
        at = dict(attrs)
        if tag == "ul":
            self.depth += 1
        elif tag == "a" and "Sidebar-link" in at.get("class", "") and at.get("href", "").startswith("/dev/docs/"):
            slug = slug_from_url(at["href"])
            if not slug:
                return
            if self.base is None:
                self.base = self.depth
            d = self.depth - self.base
            self.last[d] = slug
            self.cur = dict(slug=slug, label="", level=d,
                            path=[self.last[i] for i in range(d) if i in self.last])
            self.nodes.append(self.cur)

    def handle_endtag(self, tag):
        if tag == "ul":
            self.depth -= 1
        elif tag == "a":
            self.cur = None

    def handle_data(self, data):
        if self.cur is not None and not self.cur["label"] and data.strip():
            self.cur["label"] = html.unescape(data.strip())


def parse_nav(page_html: str) -> list[dict]:
    """Ordered nav entries. A category header reuses its first child's slug, so
    breadcrumbs are kept as labels ('crumbs'), not slugs."""
    p = _NavParser()
    p.feed(page_html)
    labels: dict[int, str] = {}
    for n in p.nodes:
        labels[n["level"]] = n["label"]
        n["crumbs"] = [labels[i] for i in range(n["level"]) if i in labels]
        del n["path"]
    return p.nodes


def seed_from_nav(client: httpx.Client, log=print) -> list[dict]:
    """The sidebar on any docs page lists the whole site tree: the authoritative page list."""
    for attempt in range(C.MAX_RETRIES):
        time.sleep(C.DELAY_SECONDS)
        try:
            r = client.get(f"{C.BASE}/dev/docs/{C.SEEDS[0]}", follow_redirects=True)
        except httpx.HTTPError:
            continue
        nodes = parse_nav(r.text) if r.status_code == 200 else []
        if nodes:
            C.NAV.write_text(json.dumps(nodes), "utf-8")
            log(f"  nav: {len(nodes)} entries, {len({n['slug'] for n in nodes})} pages")
            return nodes
    log("  nav: FAILED to read sidebar; falling back to link crawl")
    return json.loads(C.NAV.read_text("utf-8")) if C.NAV.exists() else []


def seed_from_llms(client: httpx.Client, log=print) -> set[str]:
    """Slugs from the site's llms.txt index parts: a published page list that does not
    depend on the sidebar's HTML. Falls back to the last saved copy if every part fails."""
    found: set[str] = set()
    for url in C.LLMS_PARTS:
        for attempt in range(C.MAX_RETRIES):
            time.sleep(C.DELAY_SECONDS * (2 ** attempt if attempt else 1))
            try:
                r = client.get(url, follow_redirects=True)
            except httpx.HTTPError:
                continue
            if r.status_code == 200 and not r.text.lstrip().lower().startswith(("<!doctype", "<html")):
                part = {s for s in map(slug_from_url, LLMS_LINK.findall(r.text)) if s}
                log(f"  llms: {len(part)} pages from {url}")
                found |= part
                break
        else:
            log(f"  llms: FAILED to read {url}")
    if found:
        C.LLMS.write_text(json.dumps(sorted(found)), "utf-8")
        return found
    return set(json.loads(C.LLMS.read_text("utf-8"))) if C.LLMS.exists() else set()


def seed_from_sitemap(client: httpx.Client) -> set[str]:
    try:
        r = client.get(C.SITEMAP, follow_redirects=True)
        locs = re.findall(r"<loc>([^<]+)</loc>", r.text)
        return {s for s in map(slug_from_url, locs) if s}
    except httpx.HTTPError:
        return set()


def crawl(full: bool = False, limit: int | None = None, log=print) -> dict:
    C.PAGES.mkdir(parents=True, exist_ok=True)
    manifest = {}
    if C.MANIFEST.exists() and not full:
        manifest = {}
        for k, v in json.loads(C.MANIFEST.read_text("utf-8")).items():
            manifest.setdefault(k.lower(), v)
    stats = dict(new=0, updated=0, unchanged=0, missing=0, failed=0)
    not_found: set[str] = set()
    with httpx.Client(headers={"User-Agent": C.USER_AGENT}, timeout=30) as client:
        nav = [n["slug"] for n in seed_from_nav(client, log)]
        llms = seed_from_llms(client, log)
        queue = deque(dict.fromkeys(C.SEEDS + nav + sorted(llms) + sorted(seed_from_sitemap(client)) + list(manifest)))
        seen = set(queue)
        n = 0
        while queue:
            if limit and n >= limit:
                break
            slug = queue.popleft()
            n += 1
            entry = manifest.get(slug, {})
            status, text, etag = fetch(client, slug, entry.get("etag"))
            if status == "ok":
                meta, _ = parse_front(text)
                digest = hashlib.sha256(text.encode()).hexdigest()
                links = sorted(extract_links(text))
                is_new = slug not in manifest
                if entry.get("hash") != digest:
                    p = C.PAGES / f"{slug}.md"
                    p.parent.mkdir(parents=True, exist_ok=True)
                    p.write_text(text, "utf-8")
                    stats["new" if is_new else "updated"] += 1
                else:
                    stats["unchanged"] += 1
                manifest[slug] = dict(hash=digest, etag=etag, updatedAt=meta.get("updatedAt"),
                                      links=links, fetched=time.strftime("%Y-%m-%dT%H:%M:%S"))
            elif status == "unchanged":
                stats["unchanged"] += 1
                links = entry.get("links", [])
            elif status == "missing":
                stats["missing"] += 1
                not_found.add(slug)
                manifest.pop(slug, None)
                (C.PAGES / f"{slug}.md").unlink(missing_ok=True)  # page was removed upstream
                continue
            else:
                stats["failed"] += 1
                log(f"  FAILED {slug}")
                links = entry.get("links", [])
            for l in links:
                if l not in seen:
                    seen.add(l)
                    queue.append(l)
            if n % 25 == 0:
                log(f"  {n} fetched, {len(queue)} queued  {stats}")
                C.MANIFEST.write_text(json.dumps(manifest), "utf-8")
    C.MANIFEST.write_text(json.dumps(manifest), "utf-8")
    if not limit:
        stats["uncovered"] = check_coverage(set(nav) | llms, set(manifest), not_found, log)
    return stats


def check_coverage(published: set[str], have: set[str], not_found: set[str], log=print) -> list[str]:
    """Every page the site publishes (sidebar nav + llms.txt) must be mirrored. Pages the
    site lists but serves as 404 are recorded in gone.json and excused. Returns the rest."""
    gone = set(json.loads(C.GONE.read_text("utf-8"))) if C.GONE.exists() else set()
    gone = {s for s in gone | (not_found & published) if s not in have}
    C.GONE.write_text(json.dumps(sorted(gone), indent=1) + "\n", "utf-8")
    if not published:
        log("  coverage: no published page list could be read; cannot verify completeness")
        return ["<no page list>"]
    missing = sorted(published - have - gone)
    log(f"  coverage: {len(published & have)}/{len(published)} published pages mirrored, "
        f"{len(gone & published)} listed-but-404, {len(missing)} missing")
    if missing:
        log(f"  MISSING: {missing[:25]}")
    return missing
