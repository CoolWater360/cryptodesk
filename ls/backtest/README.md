# L/S screen backtest

`fetch.py`-style download of daily candles for every Hyperliquid perp (delisted included) into `candles/`, then `python3 backtest.py 100` replays the daily screen (no funding or OI signals: no free history) with next-day-open entries, 2 x ATR stops, 2R targets, 14-day cap, 0.1% fee per side, against 100 random-pick runs. `variants.py` splits 2023-24 (train) and 2025-26 (test).

Results of 12 Dec 2026 (Jun 2023 - Dec 2026, 1,819 trades): +0.036R per trade overall (89th percentile vs random, not significant); shorts +0.12R but random alt shorts +0.10R; in risk-off the ranking adds nothing; in mixed regimes shorting the weakest made +0.20R in both halves; longs lose outright. See results_2026-12-12.json.
