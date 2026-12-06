#!/bin/sh
# Run fx-for-ynab without Docker: ./scripts/run.sh
# Needs python3 (3.10+). Creates a local virtualenv on first run.
set -e
cd "$(dirname "$0")/.."
if [ ! -d .venv ]; then
  python3 -m venv .venv
  ./.venv/bin/pip install --quiet --upgrade pip
  ./.venv/bin/pip install --quiet -e .
fi
exec ./.venv/bin/fx-for-ynab serve --open "$@"
