"""Register / inspect / test the roku-docs MCP server with Claude Code (via its CLI) and Claude Desktop (JSON config)."""
import asyncio
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path

from .. import config as C

NAME = "roku-docs"
WIN = sys.platform == "win32"


class RegError(RuntimeError):
    pass


def server_spec() -> dict:
    """The command a client should run. Clients don't start from the repo folder, so Windows needs PYTHONPATH."""
    if WIN:
        return {"command": str(C.ROOT / ".venv" / "Scripts" / "python.exe"),
                "args": ["-m", "roku_docs.server"], "env": {"PYTHONPATH": str(C.ROOT)}}
    return {"command": str(C.ROOT / "run-server.sh"), "args": [], "env": {}}


def _same(spec: dict, other: dict) -> bool:
    n = lambda p: os.path.normcase(os.path.normpath(str(p)))
    return (n(spec["command"]) == n(other.get("command", "")) and list(spec["args"]) == list(other.get("args") or [])
            and {k: n(v) for k, v in spec["env"].items()} == {k: n(v) for k, v in (other.get("env") or {}).items()})


# ---- snippets ---------------------------------------------------------
def code_add_command() -> str:
    s = server_spec()
    env = "".join(f' -e {k}="{v}"' for k, v in s["env"].items())
    return f'claude mcp add {NAME} --scope user{env} -- "{s["command"]}" ' + " ".join(s["args"])


def desktop_snippet() -> str:
    return json.dumps({"mcpServers": {NAME: {k: v for k, v in server_spec().items() if v}}}, indent=2)


# ---- Claude Code ------------------------------------------------------
def _claude() -> str | None:
    return shutil.which("claude")


def _cli(*args: str, timeout: int = 90) -> subprocess.CompletedProcess:
    exe = _claude()
    if not exe:
        raise RegError("The `claude` CLI was not found on PATH.")
    try:
        return subprocess.run([exe, *args], capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=timeout, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise RegError(f"{type(e).__name__}: {e}")


def parse_get(text: str) -> dict:
    """Parse `claude mcp get <name>` output."""
    d = {"env": {}, "args": []}
    in_env = False
    for line in text.splitlines():
        m = re.match(r"^\s+(Scope|Status|Type|Command|Args|URL):\s*(.*)$", line)
        if m:
            in_env = False
            k, v = m.group(1).lower(), m.group(2).strip()
            d[k] = v.split() if k == "args" else v
            continue
        if re.match(r"^\s+Environment:\s*$", line):
            in_env = True
            continue
        m = re.match(r"^\s{4,}([A-Za-z_][\w]*)=(.*)$", line)
        if in_env and m:
            d["env"][m.group(1)] = m.group(2)
    s = d.get("scope", "").lower()
    d["scope_flag"] = "user" if s.startswith("user") else "project" if s.startswith("project") else "local" if s.startswith("local") else None
    return d


def code_status() -> dict:
    out = {"available": bool(_claude()), "registered": False}
    if not out["available"]:
        return out
    try:
        r = _cli("mcp", "get", NAME)
    except RegError as e:
        out["error"] = str(e)
        return out
    if r.returncode != 0:
        return out  # "No MCP server named ..." is the normal not-registered case
    d = parse_get(r.stdout)
    out.update(registered=True, detail=d, connected="Connected" in d.get("status", ""),
               current=_same(server_spec(), {"command": d.get("command"), "args": d.get("args"), "env": d["env"]}))
    return out


def _code_add(command: str, args: list[str], env: dict, scope: str = "user"):
    cmd = ["mcp", "add", NAME, "--scope", scope]
    for k, v in env.items():
        cmd += ["-e", f"{k}={v}"]
    r = _cli(*cmd, "--", command, *args)
    if r.returncode != 0:
        raise RegError((r.stderr or r.stdout).strip() or f"claude mcp add exited {r.returncode}")


def code_register() -> str:
    st = code_status()
    if not st["available"]:
        raise RegError("The `claude` CLI was not found on PATH.")
    old = st.get("detail") if st["registered"] else None
    if old:
        code_remove()
    s = server_spec()
    try:
        _code_add(s["command"], s["args"], s["env"])
    except RegError as e:
        if old and old.get("command"):  # put the previous registration back rather than leave none
            try:
                _code_add(old["command"], old.get("args") or [], old.get("env") or {}, old.get("scope_flag") or "user")
                raise RegError(f"{e} (the previous registration was restored)")
            except RegError as e2:
                if "previous registration was restored" in str(e2):
                    raise
                raise RegError(f"{e}. Restoring the previous registration also failed ({e2}); "
                               f"re-add it manually with: {code_add_command()}")
        raise
    return "Registered with Claude Code (user scope). Restart open Claude Code sessions to pick it up."


def code_remove() -> str:
    st = code_status()
    if not st["registered"]:
        return "Not registered with Claude Code."
    flag = st["detail"].get("scope_flag") or "user"
    r = _cli("mcp", "remove", NAME, "-s", flag)
    if r.returncode != 0:
        raise RegError((r.stderr or r.stdout).strip())
    return f"Removed from Claude Code ({flag} scope)."


# ---- Claude Desktop ---------------------------------------------------
def desktop_config_candidates() -> list[Path]:
    home = Path.home()
    if WIN:
        c = []
        appdata = os.environ.get("APPDATA")
        if appdata:
            c.append(Path(appdata) / "Claude" / "claude_desktop_config.json")
        local = os.environ.get("LOCALAPPDATA")
        if local:  # Microsoft Store / MSIX install redirects AppData into the package folder
            pk = Path(local) / "Packages"
            if pk.exists():
                for p in pk.glob("Claude_*"):
                    c.append(p / "LocalCache" / "Roaming" / "Claude" / "claude_desktop_config.json")
        return c
    if sys.platform == "darwin":
        return [home / "Library" / "Application Support" / "Claude" / "claude_desktop_config.json"]
    return [home / ".config" / "Claude" / "claude_desktop_config.json"]


def desktop_path() -> Path | None:
    c = desktop_config_candidates()
    return next((p for p in c if p.exists()), c[0] if c else None)


def _load(p: Path) -> dict:
    if not p.exists():
        return {}
    try:
        d = json.loads(p.read_text("utf-8-sig") or "{}")
    except ValueError as e:
        raise RegError(f"{p} is not valid JSON ({e}); fix it by hand before using this page.")
    if not isinstance(d, dict):
        raise RegError(f"{p} does not contain a JSON object.")
    return d


def desktop_status() -> dict:
    p = desktop_path()
    out = {"path": str(p) if p else None, "file_exists": bool(p and p.exists()), "registered": False}
    if not p:
        return out
    try:
        entry = (_load(p).get("mcpServers") or {}).get(NAME)
    except RegError as e:
        out["error"] = str(e)
        return out
    if entry is not None:
        out.update(registered=True, entry=entry, current=_same(server_spec(), entry))
    return out


def _write(p: Path, data: dict) -> str | None:
    """Back up then atomically write. Returns the backup path (None if the file was new)."""
    p.parent.mkdir(parents=True, exist_ok=True)
    backup = None
    if p.exists():
        backup = p.with_name(f"{p.name}.bak-{datetime.now():%Y%m%d%H%M%S}")
        shutil.copy2(p, backup)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", "utf-8")
    tmp.replace(p)
    return str(backup) if backup else None


def desktop_register() -> str:
    p = desktop_path()
    if not p:
        raise RegError("Could not determine the Claude Desktop config location.")
    data = _load(p)
    servers = data.get("mcpServers")
    if servers is not None and not isinstance(servers, dict):
        raise RegError("`mcpServers` in the config is not an object; fix it by hand.")
    data.setdefault("mcpServers", {})[NAME] = {k: v for k, v in server_spec().items() if v}
    b = _write(p, data)
    return f"Registered in {p}" + (f" (backup: {Path(b).name})" if b else "") + ". Fully restart Claude Desktop."


def desktop_remove() -> str:
    p = desktop_path()
    if not p or not p.exists():
        return "Not registered with Claude Desktop."
    data = _load(p)
    if NAME not in (data.get("mcpServers") or {}):
        return "Not registered with Claude Desktop."
    del data["mcpServers"][NAME]
    b = _write(p, data)
    return f"Removed from {p} (backup: {Path(b).name}). Fully restart Claude Desktop."


# ---- Test the server --------------------------------------------------
async def test_server(timeout: float = 45) -> dict:
    """Launch the server exactly as a client would (from a neutral cwd) and call each tool."""
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    s = server_spec()
    # ROKU_DOCS_LOG=0: this test must not show up in the usage log
    params = StdioServerParameters(command=s["command"], args=s["args"], env={**s["env"], "ROKU_DOCS_LOG": "0"},
                                   cwd=tempfile.gettempdir())
    t0 = time.time()

    async def go():
        async with stdio_client(params) as (r, w):
            async with ClientSession(r, w) as session:
                await session.initialize()
                tools = [t.name for t in (await session.list_tools()).tools]
                st = await session.call_tool("docs_status", {})
                return tools, "".join(getattr(c, "text", "") for c in st.content)

    try:
        tools, status = await asyncio.wait_for(go(), timeout)
    except Exception as e:
        return {"ok": False, "error": f"{type(e).__name__}: {e}", "command": [s["command"], *s["args"]]}
    return {"ok": True, "tools": tools, "status": status, "seconds": round(time.time() - t0, 1),
            "command": [s["command"], *s["args"]]}
