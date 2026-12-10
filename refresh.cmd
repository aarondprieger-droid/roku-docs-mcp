@echo off
cd /d "%~dp0"
".venv\Scripts\python.exe" -m roku_docs.sync >> data\sync.log 2>&1
