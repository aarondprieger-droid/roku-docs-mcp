@echo off
rem Starts the Roku Docs MCP Manager web UI (http://127.0.0.1:8787).
cd /d "%~dp0"
".venv\Scripts\python.exe" -m roku_docs.web %*
