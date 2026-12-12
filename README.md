# cryptodesk

Hourly scan of new Solana and Base pools: safety filters, score, and 1h/1d/7d outcomes.

- `collector.py`: fetch and judge new tokens, fill in outcomes
- `build_data.py`: build `dashboard/data.json`
- `record_winners.py`: log Solana tokens worth $1M+ within their first week
- `wallets.py`: early buyers of each winner (minute 3 to hour 2, bots skipped), wallets early in 3+ winners into `data/seed_wallets.json`
- `run.sh`: one full cycle (needs `HELIUS_API_KEY`)
- `data/tokens/YYYY-MM-DD.jsonl`: one line per token, by day first seen

## L/S desk (Hyperliquid perps)

- `ls/ls_screen.py`: daily screen of liquid Hyperliquid alts: regime, long/short scores, plans, sector pairs, paper book in `data/ls/book.jsonl`
- `ls/k4rl.py`: hourly snapshot of the reference trader's Hyperliquid book, changes in `data/k4rl/changes.jsonl`
- `data/ls/notes/latest.json`: daily research notes on the top picks (written by the daily run)
- `ls/build_ls_data.py` builds `ls_dashboard/data.json`; `ls/run_ls.sh` runs the daily cycle
