#!/usr/bin/env bash
# One-time setup on macOS / Linux (development).
set -euo pipefail
cd "$(dirname "$0")/.."
[ -d .venv ] || python3 -m venv .venv
.venv/bin/pip install -q -r requirements.txt
.venv/bin/python -m unittest discover -s tests
echo "Try it:  .venv/bin/python -m omni_vision demo"
