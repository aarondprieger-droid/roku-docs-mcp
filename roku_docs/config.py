import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = Path(os.environ.get("ROKU_DOCS_DATA") or ROOT / "data")   # override for scratch copies/tests
PAGES = DATA / "pages"          # one .md file per doc page
MANIFEST = DATA / "manifest.json"
NAV = DATA / "nav.json"        # site sidebar tree: slug, label, level, ancestor path
DB = DATA / "index.db"
LLMS = DATA / "llms.json"      # slugs listed by the site's own llms.txt indexes
PREV = DATA / "prev"            # previous version of each page the last sync changed (for diffs)
USAGE = DATA / "usage.db"       # MCP tool-call log (local only)
USAGE_OFF = DATA / "usage.off"   # marker file: logging paused
RUNS = DATA / "runs.jsonl"     # one JSON record per sync run (any trigger)
GONE = DATA / "gone.json"      # pages listed by the site but served as 404

BASE = "https://developer.roku.com"
FETCH_PREFIX = f"{BASE}/dev/docs/"   # verified to serve raw markdown with a .md suffix
SEEDS = ["features-overview"]
SITEMAP = f"{BASE}/sitemap.xml"   # stale (legacy URLs, some 404): a hint only
# The site's own page index, published in parts (each file says it lists "one part").
# Plain text with markdown links, independent of the sidebar HTML. /dev/llms.txt is an
# HTML shell, not an index, so it is not listed here.
LLMS_PARTS = [f"{BASE}/dev/docs/llms.txt", f"{BASE}/dev/docs/references/llms.txt"]

DELAY_SECONDS = 1.0     # polite delay between requests (site rate-limits)
MAX_RETRIES = 4
USER_AGENT = "roku-docs-mcp/0.1 (local personal docs mirror)"
