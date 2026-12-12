#!/usr/bin/env python3
"""Build dashboard/data.json from data/ (last 7 days of tokens, runs, filter scorecard)."""
import glob, json, os, statistics, time

KEEP = ["id", "chain", "address", "symbol", "name", "dex", "url", "first_seen", "age_h",
        "liq_usd", "fdv", "vol_h1", "buys_h1", "sells_h1", "pc_h1", "top10_pct",
        "lp_locked_pct", "rug_score", "paid_profile", "boosted", "verdict", "fails", "score",
        "ret_1h", "ret_1d", "ret_7d", "dead", "organic", "hot", "launch_wallets", "launch_share", "passed_at"]


def main(data="data", out="dashboard/data.json"):
    now = time.time()
    rows = []
    for f in sorted(glob.glob(os.path.join(data, "tokens", "*.jsonl"))):
        rows += [json.loads(l) for l in open(f) if l.strip()]
    recent = [{k: r.get(k) for k in KEEP} for r in rows if r.get("first_seen", 0) >= now - 7 * 86400]
    runs = [json.loads(l) for l in open(os.path.join(data, "runs.jsonl"))] if os.path.exists(os.path.join(data, "runs.jsonl")) else []

    # scorecard over ALL history: does passing the filter change outcomes?
    card = {}
    for h in ("1h", "1d", "7d"):
        card[h] = {}
        for grp in ("pass", "fail"):
            rets = [r[f"ret_{h}"] for r in rows if r.get("verdict") == grp and r.get(f"ret_{h}") is not None]
            if not rets:
                card[h][grp] = {"n": 0}
                continue
            card[h][grp] = {"n": len(rets),
                            "median": round(statistics.median(rets), 1),
                            "up": round(100 * sum(x > 0 for x in rets) / len(rets)),
                            "doubled": round(100 * sum(x >= 100 for x in rets) / len(rets)),
                            "wiped": round(100 * sum(x <= -80 for x in rets) / len(rets))}
    fail_counts = {}
    for r in rows:
        for f in (r.get("fails") or []) + (r.get("hot") or []):
            key = f.split(" hold ")[0].split(" only ")[0].split(":")[0]
            fail_counts[key] = fail_counts.get(key, 0) + 1

    os.makedirs(os.path.dirname(out), exist_ok=True)
    json.dump({"built": int(now), "total_tracked": len(rows), "tokens": recent,
               "runs": runs[-48:], "scorecard": card,
               "fail_reasons": sorted(fail_counts.items(), key=lambda x: -x[1])},
              open(out, "w"), separators=(",", ":"), ensure_ascii=False)
    print(f"data.json: {len(recent)} tokens (7d), {len(rows)} total, {len(runs)} runs")


if __name__ == "__main__":
    main()
