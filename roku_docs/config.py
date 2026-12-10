from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
PAGES = DATA / "pages"          # one .md file per doc page
MANIFEST = DATA / "manifest.json"
NAV = DATA / "nav.json"        # site sidebar tree: slug, label, level, ancestor path
DB = DATA / "index.db"

BASE = "https://developer.roku.com"
FETCH_PREFIX = f"{BASE}/dev/docs/"   # verified to serve raw markdown with a .md suffix
SEEDS = ["features-overview"]
SITEMAP = f"{BASE}/sitemap.xml"

DELAY_SECONDS = 1.0     # polite delay between requests (site rate-limits)
MAX_RETRIES = 4
USER_AGENT = "roku-docs-mcp/0.1 (local personal docs mirror)"
