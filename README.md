# roku-docs-mcp

A local [MCP](https://modelcontextprotocol.io) server that gives AI assistants (Claude Code, Claude Desktop, etc.) fast, offline, full-text search over the [Roku developer documentation](https://developer.roku.com/docs/features-overview).

It mirrors the docs as markdown, indexes them in a local SQLite FTS5 database, and serves them over stdio. Assistants get accurate answers about SceneGraph nodes, BrightScript components, ECP, certification, and more, without guessing from memory or scraping the website on every question.

## Purpose

- Ground Roku development work in the current official docs instead of model recall.
- Keep lookups quick and cheap: queries hit a local index, not the network.
- Return source URLs and section breadcrumbs so answers can be verified.

## Tools

| Tool | Description |
| --- | --- |
| `search_docs(query, limit=8)` | Full-text search, ranked by BM25 with title boosted. Tries an AND match first and falls back to OR. Returns slug, title, URL and a snippet per hit. |
| `get_doc(slug, max_chars=30000)` | Full markdown of one page. Accepts a slug (`roarray`), a full URL, or a legacy nested path, case-insensitively. Includes the nav section (e.g. `BrightScript > Components`), source URL and last-updated date. |
| `list_docs(prefix="", limit=200)` | List slugs and titles, optionally filtered by slug prefix (e.g. `ro`). |
| `docs_status()` | Number of indexed pages and when the mirror was last fetched. |

## Installation

Requires Python 3.10+. Windows, macOS and Linux are supported.

### macOS / Linux

```bash
git clone <this repo>
cd roku-docs-mcp
./setup.sh            # creates .venv, installs deps, builds the mirror and index
# or: ./setup.sh --no-sync   to skip the (slow) first crawl and run `make sync` later
```

A `Makefile` wraps the common tasks: `make setup`, `make sync`, `make reindex`, `make test`, `make run`, `make web`. Set `PYTHON=/path/to/python3` if the default interpreter is older than 3.10 (on macOS, `brew install python`).

Register with Claude Code:

```bash
claude mcp add roku-docs -- "$PWD/run-server.sh"
```

### Windows

```powershell
git clone <this repo>
cd roku-docs-mcp
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
```

Build the mirror and index. The crawled pages and the index are not committed, so this is required once:

```powershell
.venv\Scripts\python.exe -m roku_docs.sync
```

The first run fetches every page at roughly one request per second, so expect it to take a while. Later runs are incremental.

## Connecting to Claude

The server speaks MCP over stdio, so the client launches it as a subprocess. Finish the installation steps above first (the mirror and index must exist), then register it with the client you use.

### Claude Code

Pick the command for your platform. Replace the path with the absolute path to your clone.

```powershell
# Windows (PowerShell)
claude mcp add roku-docs --scope user -e PYTHONPATH=C:\path\to\roku-docs-mcp -- C:\path\to\roku-docs-mcp\.venv\Scripts\python.exe -m roku_docs.server
```

```bash
# macOS / Linux
claude mcp add roku-docs --scope user -- "$PWD/run-server.sh"
```

`PYTHONPATH` is needed on Windows because Claude Code does not start the server from the repo folder, so Python would otherwise fail to find the `roku_docs` package. `run-server.sh` handles this itself.

Scope controls where the registration applies:

| Scope | Flag | Effect |
| --- | --- | --- |
| Local | *(default)* | Only the current project, only for you. |
| User | `--scope user` | Every project on your machine. Recommended, since Roku questions come up in any channel repo. |
| Project | `--scope project` | Writes a shared `.mcp.json` in the current project for the whole team. Each person's clone lives in a different place, so use a path that works for everyone or have teammates register it themselves. |

Verify the connection:

```powershell
claude mcp list              # roku-docs should show as connected
claude mcp get roku-docs     # shows the command, args and env it will run
```

Inside a Claude Code session, run `/mcp` to see the server status and its four tools. If you registered it while a session was open, restart the session. Then try: "Use the roku-docs server to look up `roUrlTransfer`." The tools appear as `mcp__roku-docs__search_docs`, `mcp__roku-docs__get_doc`, `mcp__roku-docs__list_docs` and `mcp__roku-docs__docs_status`.

To remove or re-register (for example after moving the repo):

```powershell
claude mcp remove roku-docs
```

If you registered at a different scope, add `--scope user` (or `project`) to match.

### Claude Desktop

Add the server to `claude_desktop_config.json` (Windows: `%APPDATA%\Claude\`, macOS: `~/Library/Application Support/Claude/`), then fully restart Claude Desktop.

```json
{
  "mcpServers": {
    "roku-docs": {
      "command": "C:\\path\\to\\roku-docs-mcp\\.venv\\Scripts\\python.exe",
      "args": ["-m", "roku_docs.server"],
      "env": { "PYTHONPATH": "C:\\path\\to\\roku-docs-mcp" }
    }
  }
}
```

On macOS/Linux, use `"command": "/path/to/roku-docs-mcp/run-server.sh"` and omit `args` and `env`.

### Other MCP clients

Run `python -m roku_docs.server` from the repo's virtualenv (or `run-server.sh` on macOS/Linux) with the repo folder as the working directory, or set `PYTHONPATH` to it.

### Troubleshooting

- **Server shows as failed:** run the command from your registration by hand. A `ModuleNotFoundError: roku_docs` means `PYTHONPATH` is missing or wrong.
- **Searches return nothing or `docs_status` reports 0 pages:** the mirror has not been built. Run the sync step from Installation.
- **Stale answers:** call `docs_status` to see when the mirror was last fetched, then see [Refreshing the mirror](#refreshing-the-mirror).
- **After editing the server code:** restart the client so it relaunches the process.

## Usage

Once registered, just ask the assistant Roku questions. It will call the tools itself. Examples:

- "What fields does the `Label` node support?"
- "How do I use `roUrlTransfer` for an HTTPS POST?"
- "Search the docs for ECP key press commands."

You can also call tools directly from any MCP client: `search_docs`, then `get_doc` on a slug from the results.

### Refreshing the mirror

```powershell
.venv\Scripts\python.exe -m roku_docs.sync [--full] [--limit N] [--index-only]
```

On macOS/Linux, use `.venv/bin/python` in place of `.venv\Scripts\python.exe`.

| Flag | Effect |
| --- | --- |
| *(none)* | Incremental crawl (uses ETags and content hashes), then rebuild the index. |
| `--full` | Ignore the manifest and refetch everything. |
| `--limit N` | Fetch at most N pages (for testing). |
| `--index-only` | Skip the crawl and rebuild the index from `data/pages/`. |

[refresh.cmd](refresh.cmd) runs an incremental sync and appends output to `data/sync.log`. It is suitable for Windows Task Scheduler. On macOS/Linux, [refresh.sh](refresh.sh) does the same; schedule it with cron.

To schedule a weekly sync (Sundays at 03:00 by default), run the helper for your platform after setup:

```powershell
# Windows (Task Scheduler)
.\schedule.ps1                           # or: .\schedule.ps1 -Day Monday -Time 4:30AM
.\schedule.ps1 -Remove
```

```bash
# macOS / Linux (cron)
./schedule.sh                            # or: ./schedule.sh 1 4  (Mondays at 04:00)
./schedule.sh --remove
```

Both are safe to re-run; they replace the existing job. The Windows task starts a missed run when the machine next wakes. Cron does not catch up, so on a laptop that sleeps overnight, pick a time when it is awake. Output is appended to `data/sync.log`.

On macOS, a launchd agent works too, but cron is still available and simpler.

### Tests

The health tests start the real server over stdio and exercise every tool. They are read-only and never crawl. The web UI tests use mocked schedulers, a mocked `claude` CLI and a temp Desktop config, so they never change your real settings.

```powershell
.venv\Scripts\python.exe -m unittest discover -s tests -v
```

On macOS/Linux: `make test`.

They check the tool contract, index size, mirror freshness (fails if older than 60 days), search and `get_doc` behavior, and that every page in the site's sidebar nav is indexed.

The web UI also has a browser smoke test (headless Chromium via Playwright, not part of `discover`): it clicks through every page, the live search, the Sync log stream, the history, changes, health and usage pages, and the Connect "Test the server" button, fails on any browser console error, and saves screenshots. It works on a scratch copy of `data/` seeded with demo history, so your real data, jobs and sync lock are never touched, and it never registers, removes or reschedules anything.

```powershell
.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.venv\Scripts\python.exe -m playwright install chromium
.venv\Scripts\python.exe tests\ui_check.py [--no-sync] [--shots DIR]
```

## Web manager

A local web UI for everything above: search and browse the docs, run and monitor syncs, manage the weekly schedule, and register the MCP server with Claude. It runs as its own process, separate from the stdio MCP server, and shares the same `data/` folder.

```powershell
.venv\Scripts\python.exe -m roku_docs.web      # or run-web.cmd
```

On macOS/Linux: `make web` or `./run-web.sh`. It opens http://127.0.0.1:8787/ (use `--port N` to change, `--no-browser` to skip opening one).

| Page | What it does |
| --- | --- |
| Dashboard | Pages indexed, index size, last fetch, last sync result, next scheduled sync. Alerts appear as a banner on every page: mirror older than 10 days, last sync failed or incomplete, no schedule, or a failing scheduled task. |
| Search / Browse | Live full-text search, the site's nav tree, and rendered doc pages (with a "changed" badge and diff when a sync replaced the page). |
| Sync | Incremental, full, or reindex-only runs with a live log, a Stop button, and a history of every run, whether started from the web, the scheduler, or the command line. |
| Changes | What each sync found different on developer.roku.com: new, updated and removed pages, with a diff against the previous version of updated pages. |
| Health | Crawl completeness: indexed vs listed in the nav and llms.txt, known 404s, files vs index mismatches, and page age. |
| Usage | What assistants ask the MCP server: call counts, top searches, searches that found nothing, docs requested that do not exist, slowest calls, and a live recent-calls feed. |
| Schedule | Create, change, remove or run the weekly sync (Task Scheduler on Windows, cron elsewhere; it wraps `schedule.ps1` / `schedule.sh`). |
| Connect | Register or remove `roku-docs` in Claude Code and Claude Desktop, flag stale registrations, and test that the server starts. |
| Playground | Call the four MCP tools and see exactly what Claude receives. |

Notes:

- **Local only.** It binds to `127.0.0.1`, rejects other `Host` headers, and requires a per-launch token on every action that changes something, so a web page in your browser can't trigger syncs or edit your config.
- **Syncs survive a restart.** A sync writes straight to its log file, so closing or restarting the web app doesn't interrupt it; the app re-attaches to a running sync on startup and finishes recording its result.
- **One sync at a time.** `data/sync.lock` is shared by the CLI, the scheduled task and the web UI. A second sync exits with code 2 and says which process holds the lock; a lock left by a crashed run is cleared automatically.
- **Claude Desktop edits** keep your other settings and save a timestamped `.bak-` copy of the config first. The Microsoft Store build of Claude Desktop keeps its config under `%LOCALAPPDATA%\Packages\Claude_*`; the page finds it. Fully restart Desktop afterwards.
- **Run history.** `sync.py` itself appends one record per run to `data/runs.jsonl` (trigger, result, crawl stats, changed pages, last output lines), so scheduled and command-line runs show up too. The scheduled scripts set `ROKU_DOCS_TRIGGER=scheduled`. History starts from the first run after this feature.
- **Usage log.** The MCP server records each tool call (tool, query, number of results, time, client name) in `data/usage.db` on this machine only, keeping 90 days. Pause or clear it on the Usage page, or set `ROKU_DOCS_LOG=0`. Calls made from the web Playground are never logged. Because every Claude session runs its own server process, a session only starts logging after it is restarted.
- **Environment variables.** `ROKU_DOCS_DATA` (use another data folder), `ROKU_DOCS_LOG=0` (no usage log), `ROKU_DOCS_STALE_DAYS` (age that raises the stale-mirror alert, default 10).
- **Slow lookups are cached.** The Schedule and Connect status checks (PowerShell, the `claude` CLI) are cached for 30 seconds and refreshed in the background, so switching tabs stays fast. Anything slower than 1 second is noted in `data/web.log`.
- **Stop kills the whole sync.** On Windows the venv's `python.exe` starts the real interpreter as a child; Stop ends both.
- **cron runs on the hour.** On macOS/Linux the schedule time is rounded to a whole hour, matching `schedule.sh`.

## How it works

1. **Seed**: read the sidebar nav from a docs page (the authoritative page list), plus the sitemap and any previously known pages.
2. **Crawl**: fetch each page as raw markdown (`/dev/docs/<slug>.md`), following links to discover more. Pages are saved to `data/pages/`; `data/manifest.json` tracks hashes, ETags and links.
3. **Index**: build a SQLite FTS5 database at `data/index.db`.
4. **Serve**: the MCP server opens the index read-only and answers tool calls.

| Path | Purpose | Committed |
| --- | --- | --- |
| `roku_docs/` | Crawler, indexer, sync CLI, MCP server, web manager (`roku_docs/web/`) | yes |
| `data/manifest.json`, `nav.json`, `gone.json` | Crawl state, site nav tree, known-404 pages | yes |
| `data/pages/`, `data/index.db` | Mirrored markdown and search index | no (rebuilt by sync) |
| `data/runs.jsonl`, `data/prev/`, `data/usage.db`, `data/jobs.json`, `data/joblogs/`, `data/sync.lock`, `data/web.log` | Run history, previous page versions for diffs, MCP usage log, web job logs, sync lock, slow-request log | no |

## Limits

- **Local snapshot, not live.** Answers are only as current as the last sync. Run `docs_status` to check, and refresh periodically.
- **Developer docs only.** Only pages under `developer.roku.com/dev/docs/` are mirrored. Forums, blog posts, sample repos and non-English locales are not.
- **Depends on site behavior.** The crawler relies on the site serving markdown via a `.md` suffix and on the sidebar's HTML structure. A site redesign can break it. Nav pages that return 404 are tracked in `data/gone.json`.
- **Slow, polite crawling.** About 1 request per second with exponential backoff on rate limiting, so a full crawl is slow by design.
- **Keyword search, not semantic.** FTS5 matches terms (with prefix matching), not meaning. Use exact API or node names for best results.
- **Output truncation.** `get_doc` truncates at 30,000 characters by default; pass a larger `max_chars` for long pages.
- **Flat slugs.** Pages are keyed by their final path segment, lowercased. Two pages sharing a final segment would collide.
- **Read-only.** The MCP server cannot modify docs or trigger a refresh; syncing is a separate step (CLI, schedule or the web manager).
- **Unofficial.** Not affiliated with or endorsed by Roku. Roku's documentation remains subject to Roku's terms. The mirror is for personal local use, so don't redistribute it.

## Goals

- Reliable, always-available Roku reference for AI-assisted channel development.
- Stay complete: every page in the site nav indexed, enforced by the test suite.
- Stay fresh: cheap incremental refreshes that can run unattended.
- Stay small and dependency-light. The MCP server and crawler need only `mcp` and `httpx`; the web manager adds `fastapi`, `uvicorn`, `jinja2` and `markdown-it-py`.

Possible future work:

- Better ranking and result grouping by section.
- Optional semantic search alongside FTS.
- Extra tools such as `get_related_docs` using the crawled link graph.
