@echo off
title Asset Inventory & Node Backup Orchestrator
cd /d "%~dp0"
echo Starting Asset Inventory Orchestrator on http://localhost:8000 ...
start "" http://localhost:8000
python -m uvicorn backend.main:app --host 0.0.0.0 --port 8000
pause
