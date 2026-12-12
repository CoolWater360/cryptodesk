#!/usr/bin/env python3
"""Track a reference trader's Hyperliquid book (k4rl on FOMO).

  python3 ls/k4rl.py [--data data/k4rl]

Snapshots open positions on every Hyperliquid market (main + builder markets),
logs opens, closes, flips and size changes of 25%+ since the last snapshot, and
keeps a 30-day realised P&L summary from his fills.
"""
import argparse, collections, json, os, time, urllib.request

ADDR = "0x1338a67b37aeaf796357d78501a0c3695c51c48e"
INFO = "https://api.hyperliquid.xyz/info"


def post(b):
    for i in range(3):
        try:
            r = urllib.request.Request(INFO, data=json.dumps(b).encode(), headers={"content-type": "application/json"})
            return json.loads(urllib.request.urlopen(r, timeout=40).read())
        except Exception:
            time.sleep(3)
    return None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default="data/k4rl")
    a = ap.parse_args()
    os.makedirs(a.data, exist_ok=True)
    now = int(time.time())
    dexs = [""] + [d["name"] for d in (post({"type": "perpDexs"}) or []) if d]
    pos, equity = {}, 0.0
    for dex in dexs:
        s = post({"type": "clearinghouseState", "user": ADDR, "dex": dex})
        if not s:
            continue
        equity += float(s["marginSummary"]["accountValue"])
        for p in s.get("assetPositions", []):
            q = p["position"]
            szi = float(q["szi"])
            pos[q["coin"]] = {"coin": q["coin"], "side": "long" if szi > 0 else "short", "size": abs(szi),
                              "value": round(float(q["positionValue"])), "margin": round(float(q["marginUsed"])),
                              "lev": q["leverage"]["value"], "entry": float(q["entryPx"]),
                              "upnl": round(float(q["unrealizedPnl"])), "market": dex or "crypto"}
    spot = post({"type": "spotClearinghouseState", "user": ADDR}) or {}
    usdc = sum(float(b["total"]) for b in spot.get("balances", []) if b.get("coin") == "USDC")

    latest_p = os.path.join(a.data, "latest.json")
    prev = json.load(open(latest_p))["positions"] if os.path.exists(latest_p) else {}
    changes = []
    for c, p in pos.items():
        o = prev.get(c)
        if not o:
            changes.append({"ts": now, "coin": c, "event": f"opened {p['side']}", "value": p["value"], "lev": p["lev"]})
        elif o["side"] != p["side"]:
            changes.append({"ts": now, "coin": c, "event": f"flipped to {p['side']}", "value": p["value"], "lev": p["lev"]})
        elif o["size"] and abs(p["size"] / o["size"] - 1) >= 0.25:
            changes.append({"ts": now, "coin": c, "event": f"{'added to' if p['size'] > o['size'] else 'cut'} {p['side']}",
                            "value": p["value"], "lev": p["lev"], "change_pct": round(100 * (p["size"] / o["size"] - 1))})
    for c, o in prev.items():
        if c not in pos:
            changes.append({"ts": now, "coin": c, "event": f"closed {o['side']}", "value": o["value"], "lev": o["lev"]})
    if prev or not os.path.exists(latest_p):
        with open(os.path.join(a.data, "changes.jsonl"), "a") as f:
            for ch in changes if prev else []:
                f.write(json.dumps(ch) + "\n")

    fills, start = [], (now - 30 * 86400) * 1000
    while True:                                   # the API returns at most 2000 fills per call
        f = post({"type": "userFillsByTime", "user": ADDR, "startTime": start,
                  "endTime": now * 1000, "aggregateByTime": True}) or []
        fills += f
        if len(f) < 2000:
            break
        start = max(x["time"] for x in f) + 1
    by_coin = collections.defaultdict(float)
    closes = [f for f in fills if f["dir"].startswith("Close")]
    for f in fills:
        by_coin[f["coin"]] += float(f["closedPnl"])
    wins = sum(float(f["closedPnl"]) > 0 for f in closes)
    summary = {"realised_30d": round(sum(by_coin.values())), "fees_30d": round(sum(float(f["fee"]) for f in fills)),
               "fills_30d": len(fills), "closing_fills_30d": len(closes),
               "win_rate_closes": round(wins / len(closes), 2) if closes else None,
               "best": sorted(((k, round(v)) for k, v in by_coin.items()), key=lambda x: -x[1])[:5],
               "worst": sorted(((k, round(v)) for k, v in by_coin.items()), key=lambda x: x[1])[:5]}
    json.dump({"ts": now, "address": ADDR, "equity": round(equity), "usdc_spot_included": round(usdc),
               "positions": pos, "summary_30d": summary}, open(latest_p, "w"), indent=1)
    print(json.dumps({"positions": len(pos), "changes": len(changes) if prev else "first snapshot",
                      "equity": round(equity), "realised_30d": summary["realised_30d"]}))


if __name__ == "__main__":
    main()
