@echo off
REM Run ratefold-for-ynab on Windows without Docker: scripts\run.cmd
if not exist .venv (
  python -m venv .venv
  .venv\Scripts\python -m pip install --quiet --upgrade pip
  .venv\Scripts\pip install --quiet -e .
)
.venv\Scripts\ratefold-for-ynab.exe serve --open %*
