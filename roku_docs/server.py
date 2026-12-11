"""MCP server (stdio) exposing the local Roku docs mirror."""
import functools
import inspect

from mcp.server.fastmcp import FastMCP

from . import config as C
from . import core, usage

mcp = FastMCP("roku-docs")


def _client_name() -> str | None:
    try:
        return mcp.get_context().session.client_params.clientInfo.name
    except Exception:
        return None


def logged(fn):
    """Record each call in the local usage log (only when run as the MCP server; never affects the tool)."""
    sig = inspect.signature(fn)

    @functools.wraps(fn)
    def wrapper(*a, **kw):
        if not usage.ACTIVE:
            return fn(*a, **kw)
        t0, error = usage.begin(), None
        try:
            return fn(*a, **kw)
        except Exception as e:
            error = f"{type(e).__name__}: {e}"
            raise
        finally:
            try:
                args = dict(sig.bind(*a, **kw).arguments)
            except TypeError:
                args = dict(kw)
            usage.finish(fn.__name__, args, t0, error, _client_name())
    return wrapper


@mcp.tool()
@logged
def search_docs(query: str, limit: int = 8) -> str:
    """Full-text search of Roku developer docs (SceneGraph nodes, BrightScript components/APIs,
    ECP, certification, specs...). Returns slug, title, url and a snippet per hit. Use get_doc for full text."""
    if not core._fts_query(query, "AND"):
        usage.note(0)
        return "Empty query."
    rows = core.search(query, limit, marks=("[", "]"))
    usage.note(len(rows))
    if not rows:
        return "No results."
    return "\n\n".join(
        f"{r['slug']} — {r['title']}\n{C.BASE}/dev/docs/{r['slug']}\n{r['snip']}" for r in rows)


@mcp.tool()
@logged
def get_doc(slug: str, max_chars: int = 30000) -> str:
    """Return the full markdown of one doc page by slug (e.g. 'roarray' or 'label'; full URLs and legacy nested paths are accepted).
    Truncated to max_chars; pass a larger value if needed."""
    d = core.get_doc(slug)
    usage.note(1 if d else 0)
    if not d:
        return f"Not found: {core.normalize_slug(slug)}. Try search_docs or list_docs."
    body = d["body"]
    note = f"\n\n[truncated at {max_chars} of {len(body)} chars]" if len(body) > max_chars else ""
    sec = f"Section: {d['section']}\n" if d["section"] else ""
    return f"# {d['title']}\n{sec}Source: {d['url']} (updated {d['updated_at']})\n\n{body[:max_chars]}{note}"


@mcp.tool()
@logged
def list_docs(prefix: str = "", limit: int = 200) -> str:
    """List doc slugs and titles, optionally under a slug prefix (e.g. 'ro')."""
    rows = core.list_docs(prefix, limit)
    usage.note(len(rows))
    return "\n".join(f"{r['slug']} — {r['title']}" for r in rows) or "No matches."


@mcp.tool()
@logged
def docs_status() -> str:
    """Report how many pages are indexed and when the mirror was last refreshed."""
    s = core.status()
    usage.note(1)
    return f"{s['indexed']} pages indexed; last fetch {s['last_fetch'] or 'never'}. Refresh: python -m roku_docs.sync"


if __name__ == "__main__":
    usage.ACTIVE = True
    mcp.run()
