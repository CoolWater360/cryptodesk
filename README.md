# cryptodesk

Hourly scan of new Solana and Base pools: safety filters, score, and 1h/1d/7d outcomes.

- `collector.py`: fetch and judge new tokens, fill in outcomes
- `build_data.py`: build `dashboard/data.json`
- `record_winners.py`: log Solana tokens worth $1M+ within their first week
- `wallets.py`: early buyers of each winner (minute 3 to hour 2, bots skipped), wallets early in 3+ winners into `data/seed_wallets.json`
- `run.sh`: one full cycle (needs `HELIUS_API_KEY`)
- `data/tokens/YYYY-MM-DD.jsonl`: one line per token, by day first seen
