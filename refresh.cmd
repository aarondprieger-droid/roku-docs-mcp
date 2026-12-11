@echo off
cd /d "%~dp0"
set ROKU_DOCS_TRIGGER=scheduled
".venv\Scripts\python.exe" -m roku_docs.sync >> data\sync.log 2>&1
