#!/usr/bin/env python3
"""Snapshot the user's own Hyperliquid account and check it against the desk's plans.

  MY_HL_ADDR=0x... python3 ls/me.py [--data data/me]

The address comes from the MY_HL_ADDR environment variable (or data/me/address),
never from the repo: data/me/ and ls_dashboard/me.json are gitignored because the
repo is public.

For each open position: entry, leverage, liquidation price, the stop and target
orders resting on the exchange, the loss at the stop and the gain at the target,
and how it compares with the desk's plan for that coin (same side? stop looser or
tighter? liquidation beyond the stop?). Also keeps a 30-day log of closed trades.
"""
import argparse, collections, json, os, time, urllib.request

INFO = "https://api.hyperliquid.xyz/info"


def post(b):
    for _ in range(3):
        try:
            r = urllib.request.Request(INFO, data=json.dumps(b).encode(), headers={"content-type": "application/json"})
            return json.loads(urllib.request.urlopen(r, timeout=40).read())
        except Exception:
            time.sleep(3)
    return None


def desk_plans(root):
    """All desk plans per (coin, side) from the paper book (every day's pick is logged there),
    plus which coins are on today's list. The plan matched to a position is the one whose
    entry is closest to the position's entry, i.e. the day he most likely took it from."""
    plans = collections.defaultdict(list)
    p = f"{root}/data/ls/book.jsonl"
    if os.path.exists(p):
        for l in open(p):
            b = json.loads(l)
            if b.get("kind") == "single":
                plans[(b["coin"], b["side"])].append({"entry": b["entry"], "stop": b["stop"], "target": b["target"],
                                                      "date": b["date"]})
    scr = json.load(open(f"{root}/data/ls/latest.json")) if os.path.exists(f"{root}/data/ls/latest.json") else {}
    today = {(x["coin"], side) for side, key in (("short", "shorts"), ("long", "longs")) for x in scr.get(key, []) or []}
    return plans, today


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default="data/me")
    ap.add_argument("--root", default=".")
    a = ap.parse_args()
    os.makedirs(a.data, exist_ok=True)
    addr = os.environ.get("MY_HL_ADDR") or (open(f"{a.data}/address").read().strip() if os.path.exists(f"{a.data}/address") else "")
    if not addr:
        print("no address: set MY_HL_ADDR"); return
    addr = addr.lower()
    now = int(time.time())
    plans, today = desk_plans(a.root)

    dexs = [""] + [d["name"] for d in (post({"type": "perpDexs"}) or []) if d]
    pos, equity = [], 0.0
    for dex in dexs:
        s = post({"type": "clearinghouseState", "user": addr, "dex": dex})
        if not s:
            continue
        equity += float(s["marginSummary"]["accountValue"])
        for p in s.get("assetPositions", []):
            q = p["position"]
            szi = float(q["szi"])
            pos.append({"coin": q["coin"], "side": "long" if szi > 0 else "short", "size": abs(szi),
                        "entry": float(q["entryPx"]), "value": float(q["positionValue"]),
                        "margin": float(q["marginUsed"]), "lev": q["leverage"]["value"],
                        "liq": float(q["liquidationPx"]) if q.get("liquidationPx") else None,
                        "upnl": float(q["unrealizedPnl"]), "market": dex or "crypto"})
    spot = post({"type": "spotClearinghouseState", "user": addr}) or {}
    usdc = next((b for b in spot.get("balances", []) if b.get("coin") == "USDC"), None)
    free = float(usdc["total"]) - float(usdc["hold"]) if usdc else 0.0

    orders = collections.defaultdict(dict)
    for o in post({"type": "frontendOpenOrders", "user": addr}) or []:
        t = (o.get("orderType") or "").lower()
        if o.get("triggerPx") and ("stop" in t or "take profit" in t):
            orders[o["coin"]]["stop" if "stop" in t else "target"] = float(o["triggerPx"])

    total_risk = 0.0
    for p in pos:
        sgn = 1 if p["side"] == "short" else -1          # loss per unit when price moves against a short = up
        p["px"] = p["value"] / p["size"] if p["size"] else None
        p["stop"] = orders[p["coin"]].get("stop")
        p["target"] = orders[p["coin"]].get("target")
        p["loss_at_stop"] = round(p["size"] * (p["stop"] - p["entry"]) * sgn, 2) if p["stop"] else None
        p["gain_at_target"] = round(p["size"] * (p["entry"] - p["target"]) * sgn, 2) if p["target"] else None
        flags = []
        if not p["stop"]:
            flags.append("no stop order")
        elif p["liq"] and (p["liq"] - p["stop"]) * sgn <= 0:
            flags.append("liquidation before stop")
        cands = plans.get((p["coin"], p["side"]))
        if cands:
            plan = min(cands, key=lambda c: abs(c["entry"] / p["entry"] - 1))
            p["desk"] = plan
            if p["stop"] and abs(p["stop"] / plan["stop"] - 1) > 0.02:
                looser = (p["stop"] - plan["stop"]) * sgn > 0
                flags.append(f"stop {'looser' if looser else 'tighter'} than desk plan of {plan['date']} ({plan['stop']:.5g})")
            if (p["coin"], p["side"]) not in today:
                flags.append("off today's list: run it to its own stop or time stop, don't add")
        elif plans.get((p["coin"], "long" if p["side"] == "short" else "short")):
            flags.append("desk is on the other side")
        else:
            flags.append("not a desk trade")
        p["flags"] = flags
        total_risk += max(p["loss_at_stop"] or 0, 0)

    fills, start = [], (now - 30 * 86400) * 1000
    while True:
        f = post({"type": "userFillsByTime", "user": addr, "startTime": start, "endTime": now * 1000,
                  "aggregateByTime": True}) or []
        fills += f
        if len(f) < 2000:
            break
        start = max(x["time"] for x in f) + 1
    opened = {}
    for f in sorted(fills, key=lambda x: x["time"]):          # last time each position was opened from flat
        if f["dir"].startswith("Open") and float(f.get("startPosition", 1)) == 0:
            opened[f["coin"]] = f["time"] // 1000
    for p in pos:
        if p["coin"] in opened:
            p["opened"] = opened[p["coin"]]
            p["close_by"] = time.strftime("%Y-%m-%d", time.gmtime(opened[p["coin"]] + 14 * 86400))
            if now > opened[p["coin"]] + 14 * 86400:
                p["flags"].append("past the 14-day time stop: close it")
    closes = [{"ts": f["time"] // 1000, "coin": f["coin"], "dir": f["dir"], "px": float(f["px"]),
               "pnl": round(float(f["closedPnl"]) - float(f["fee"]), 2)} for f in fills if f["dir"].startswith("Close")]
    fees = sum(float(f["fee"]) for f in fills)

    out = {"ts": now, "address": addr, "equity": round(equity, 2), "free_usdc": round(free, 2),
           "risk_at_stops": round(total_risk, 2),
           "risk_pct": round(100 * total_risk / equity, 1) if equity else None,
           "positions": sorted(pos, key=lambda p: -p["value"]),
           "closed_30d": sorted(closes, key=lambda c: -c["ts"])[:40],
           "realised_30d": round(sum(c["pnl"] for c in closes), 2), "fees_30d": round(fees, 2)}
    json.dump(out, open(f"{a.data}/latest.json", "w"), indent=1)
    print(json.dumps({"positions": len(pos), "equity": out["equity"], "risk_at_stops": out["risk_at_stops"],
                      "risk_pct": out["risk_pct"], "flags": {p["coin"]: p["flags"] for p in pos}}))


if __name__ == "__main__":
    main()
