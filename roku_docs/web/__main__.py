"""python -m roku_docs.web [--port 8787] [--no-browser]"""
import argparse
import threading
import webbrowser

import uvicorn


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8787)
    ap.add_argument("--no-browser", action="store_true")
    a = ap.parse_args()
    url = f"http://127.0.0.1:{a.port}/"
    if not a.no_browser:
        threading.Timer(1.0, webbrowser.open, args=(url,)).start()
    print(f"Roku Docs MCP Manager: {url}  (Ctrl+C to stop)")
    uvicorn.run("roku_docs.web.app:app", host="127.0.0.1", port=a.port, log_level="warning")


if __name__ == "__main__":
    main()
