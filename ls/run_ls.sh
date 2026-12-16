#!/usr/bin/env bash
# Daily L/S cycle: screen, reference trader, dashboard data. Research notes are
# written to data/ls/notes/latest.json by the daily session before build_ls_data runs.
set -euo pipefail
cd "$(dirname "$0")/.."
git pull --quiet --rebase origin main 2>/dev/null || true
timeout 600 python3 ls/ls_screen.py --data data/ls
timeout 120 python3 ls/k4rl.py --data data/k4rl || echo "k4rl step failed"
timeout 120 python3 ls/me.py --data data/me || echo "own-account step skipped"
python3 ls/build_ls_data.py
