#!/usr/bin/env bash
# One hourly cycle: pull, collect, rebuild dashboard data, push.
# Needs HELIUS_API_KEY in the environment (or in .env next to this file).
set -euo pipefail
cd "$(dirname "$0")"
[ -f .env ] && set -a && . ./.env && set +a
git pull --quiet --rebase origin main 2>/dev/null || true
timeout 600 python3 collector.py --data data
timeout 60 python3 record_winners.py || echo "winners step failed"
timeout 600 python3 wallets.py --data data --min-hits 3 || echo "wallets step failed"
python3 build_data.py
git add data dashboard/data.json
git -c user.name="cryptodesk bot" -c user.email="bot@cryptodesk.local" \
    commit --quiet -m "run $(date -u +%Y-%m-%dT%H:%MZ)" || echo "nothing to commit"
git -c push.negotiate=true push --quiet origin main
