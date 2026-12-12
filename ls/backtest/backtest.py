#!/usr/bin/env python3
"""Replay the L/S desk's daily screen over Hyperliquid history.

Same signals as ls/ls_screen.py except two that have no free history: funding
and open-interest change (both small weights). Universe each day: perps with
40+ days of history and $2M+ average daily volume over the prior 7 days,
delisted coins included. Picks: top 5 long and short scores among alts.
Trades: enter at the next day's open, stop 2 x ATR, target 2R, exit after
14 days, a stop and target on the same day count as a stop, 0.1% fee per side.
No new trade in a coin already held on the same side.
"""
import json, glob, os, random, statistics, sys, time, math
from collections import defaultdict

HERE = os.path.dirname(os.path.abspath(__file__))
SECT = json.load(open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "sectors.json")))
FEE = 0.001                 # per side: Hyperliquid taker ~0.045% + FOMO 0.05%
STOP_ATR, TGT_R, MAX_D = 2.0, 2.0, 14
MIN_VOL7, MIN_HIST = 2e6, 40
START = "2023-06-01"

# ---- load -------------------------------------------------------------------
data = {}
for f in glob.glob(os.path.join(HERE, "candles", "*.json")):
    name = os.path.basename(f)[:-5]
    rows = json.load(open(f))
    if len(rows) >= MIN_HIST + 15 and SECT.get(name) != "Exclude":
        data[name] = {r[0] // 86400: r[1:] for r in rows}      # day -> o,h,l,c,v
days = sorted(set().union(*[set(d) for d in data.values()]))
last_day = days[-1]                                            # today's candle is partial
days = days[:-1]
start = int(time.mktime(time.strptime(START, "%Y-%m-%d")) // 86400)


def ema(xs, n):
    k, e = 2 / (n + 1), xs[0]
    for x in xs[1:]:
        e = x * k + e * (1 - k)
    return e


def pct_rank(vals):
    s = sorted(vals)
    n = len(s)
    import bisect
    return [(bisect.bisect_left(s, v) + 0.5 * (bisect.bisect_right(s, v) - bisect.bisect_left(s, v) - 1)) / max(n - 1, 1) for v in vals]


# ---- daily screen -------------------------------------------------------------
def screen(d):
    rows = []
    for name, ser in data.items():
        if d not in ser:
            continue
        hist = [ser[x] for x in range(d - 130, d + 1) if x in ser]
        if len(hist) < MIN_HIST + 1 or hist[-1] is not ser[d]:
            continue
        done, px = hist[:-1], ser[d][3]
        if len(done) < MIN_HIST or (d - 1) not in ser:
            continue
        vol7 = statistics.mean(x[4] * x[3] for x in done[-7:])
        if vol7 < MIN_VOL7 or px <= 0:
            continue
        closes = [x[3] for x in done] + [px]
        if len(closes) < 32:
            continue
        trs = [max(x[1] - x[2], abs(x[1] - p[3]), abs(x[2] - p[3])) for p, x in zip(done[-15:-1], done[-14:])]
        rows.append({"coin": name, "sector": SECT.get(name, "Other"), "px": px,
                     "r7": px / closes[-8] - 1, "r30": px / closes[-31] - 1,
                     "ema20": ema(closes[-60:], 20), "ema50": ema(closes[-120:], 50),
                     "hi20": max(x[1] for x in done[-20:]), "lo20": min(x[2] for x in done[-20:]),
                     "atr": statistics.mean(trs) / px})
    btc = next((r for r in rows if r["coin"] == "BTC"), None)
    if not btc:
        return None
    for r in rows:
        r["rs7"] = (1 + r["r7"]) / (1 + btc["r7"]) - 1
        r["rs30"] = (1 + r["r30"]) / (1 + btc["r30"]) - 1
        r["trend"] = 1 if r["px"] > r["ema20"] > r["ema50"] else -1 if r["px"] < r["ema20"] < r["ema50"] else 0
        r["brk"] = 1 if r["px"] > r["hi20"] else -1 if r["px"] < r["lo20"] else 0
    p30, p7 = pct_rank([r["rs30"] for r in rows]), pct_rank([r["rs7"] for r in rows])
    for r, a, b in zip(rows, p30, p7):
        mom = 0.6 * a + 0.4 * b
        r["L"] = 0.55 * mom + 0.25 * (r["trend"] == 1) + 0.10 * (r["brk"] == 1) + 0.10
        r["S"] = 0.55 * (1 - mom) + 0.25 * (r["trend"] == -1) + 0.10 * (r["brk"] == -1) + 0.10
    alts = [r for r in rows if r["sector"] != "Majors"]
    if len(alts) < 12:
        return None
    breadth = sum(r["px"] > r["ema50"] for r in alts) / len(alts)
    up = btc["px"] > btc["ema50"]
    regime = "risk-on" if up and breadth >= 0.55 else "risk-off" if (not up and breadth <= 0.45) else "mixed"
    return {"regime": regime, "breadth": breadth, "alts": alts,
            "longs": sorted(alts, key=lambda r: -r["L"])[:5], "shorts": sorted(alts, key=lambda r: -r["S"])[:5]}


# ---- trade simulation ---------------------------------------------------------
def simulate(coin, side, d, atr):
    ser = data[coin]
    if d + 1 not in ser:
        return None
    entry = ser[d + 1][0]
    stop_d = STOP_ATR * atr
    sgn = 1 if side == "long" else -1
    stop, tgt = entry * (1 - sgn * stop_d), entry * (1 + sgn * stop_d * TGT_R)
    fee_r = 2 * FEE / stop_d
    for k in range(1, MAX_D + 1):
        x = ser.get(d + k)
        if x is None or d + k > days[-1]:
            return None if k == 1 else {"r": None, "open": True}
        o, h, l, c, v = x
        hit_s = l <= stop if side == "long" else h >= stop
        hit_t = h >= tgt if side == "long" else l <= tgt
        if hit_s:
            # a gap through the stop fills at the open, not at the stop
            fill = min(o, stop) if side == "long" else max(o, stop)
            return {"r": sgn * (fill / entry - 1) / stop_d - fee_r, "exit": d + k, "how": "stop"}
        if hit_t:
            return {"r": TGT_R - fee_r, "exit": d + k, "how": "target"}
    c = ser[d + MAX_D][3]
    return {"r": sgn * (c / entry - 1) / stop_d - fee_r, "exit": d + MAX_D, "how": "time"}


def run(picker, use_regime=True, seed=None):
    rng = random.Random(seed)
    open_until = {}                 # (coin, side) -> exit day
    trades = []
    for d in days:
        if d < start or d + 1 > days[-1]:
            continue
        sc = SCREENS.get(d)
        if not sc:
            continue
        for side in ("long", "short"):
            mult = 1.0
            if use_regime:
                if (side == "long" and sc["regime"] == "risk-off") or (side == "short" and sc["regime"] == "risk-on"):
                    continue
                mult = 1.0 if (side == "long") == (sc["regime"] == "risk-on") else 0.5
            for r in picker(sc, side, rng):
                key = (r["coin"], side)
                if open_until.get(key, -1) >= d:
                    continue
                t = simulate(r["coin"], side, d, r["atr"])
                if not t or t.get("open"):
                    continue
                open_until[key] = t["exit"]
                trades.append({"day": d, "coin": r["coin"], "side": side, "regime": sc["regime"],
                               "mult": mult, **t})
    return trades


def top_picker(sc, side, rng):
    return sc["longs"] if side == "long" else sc["shorts"]


def random_picker(sc, side, rng):
    return rng.sample(sc["alts"], 5)


def stats(tr, risk=0.5):
    if not tr:
        return {"n": 0}
    rs = [t["r"] for t in tr]
    w = [r for r in rs if r > 0]
    l = [r for r in rs if r <= 0]
    # equity in % of account: each trade risks risk% x size multiplier, booked on its exit day
    eq, peak, dd = 0.0, 0.0, 0.0
    for t in sorted(tr, key=lambda t: t["exit"]):
        eq += t["r"] * risk * t["mult"]
        peak = max(peak, eq)
        dd = min(dd, eq - peak)
    return {"n": len(rs), "win": round(len(w) / len(rs), 3), "avg_r": round(statistics.mean(rs), 3),
            "total_r": round(sum(rs), 1), "pf": round(sum(w) / -sum(l), 2) if l and sum(l) < 0 else None,
            "ret_pct": round(eq, 1), "max_dd_pct": round(dd, 1),
            "exits": {k: sum(1 for t in tr if t["how"] == k) for k in ("target", "stop", "time")}}


if __name__ == "__main__":
    t0 = time.time()
    SCREENS = {}
    for d in days:
        if d >= start - 1:
            s = screen(d)
            if s:
                for side in ("longs", "shorts"):
                    for r in s[side]:
                        pass
                SCREENS[d] = s
    print(f"screened {len(SCREENS)} days in {time.time()-t0:.0f}s; universe size median "
          f"{statistics.median(len(s['alts']) for s in SCREENS.values())}", flush=True)
    # forward-return check without stops: does the score rank coins at all?
    fwd = defaultdict(list)
    for d, s in SCREENS.items():
        if d < start:
            continue
        def f7(r):
            ser = data[r["coin"]]
            return ser[d + 7][3] / r["px"] - 1 if d + 7 in ser else None
        allr = [x for x in (f7(r) for r in s["alts"]) if x is not None]
        lr = [x for x in (f7(r) for r in s["longs"]) if x is not None]
        sr = [x for x in (f7(r) for r in s["shorts"]) if x is not None]
        if allr and lr and sr:
            fwd["all"].append(statistics.mean(allr)); fwd["long"].append(statistics.mean(lr)); fwd["short"].append(statistics.mean(sr))
            fwd[s["regime"] + "_ls"].append(statistics.mean(lr) - statistics.mean(sr))
    out = {"fwd7": {k: {"mean_pct": round(100 * statistics.mean(v), 2), "days": len(v)} for k, v in fwd.items()}}

    trades = run(top_picker, use_regime=True)
    trades_all = run(top_picker, use_regime=False)
    out["desk"] = {"all": stats(trades),
                   "long": stats([t for t in trades if t["side"] == "long"]),
                   "short": stats([t for t in trades if t["side"] == "short"]),
                   "by_regime": {g: stats([t for t in trades if t["regime"] == g]) for g in ("risk-on", "mixed", "risk-off")},
                   "by_year": {y: stats([t for t in trades if time.gmtime(t["day"] * 86400).tm_year == y]) for y in (2023, 2024, 2025, 2026)}}
    out["by_regime_side"] = {f"{g}_{sd}": stats([t for t in trades if t["regime"] == g and t["side"] == sd])
                             for g in ("risk-on", "mixed", "risk-off") for sd in ("long", "short")}
    out["no_regime_filter"] = {"long": stats([t for t in trades_all if t["side"] == "long"]),
                               "short": stats([t for t in trades_all if t["side"] == "short"])}
    # random baseline: same days, same regime rules, same number of picks
    rnd = []
    for i in range(int(sys.argv[1]) if len(sys.argv) > 1 else 100):
        tr = run(random_picker, use_regime=True, seed=i)
        rnd.append({"total": sum(t["r"] for t in tr), "avg": statistics.mean(t["r"] for t in tr),
                    "long_avg": statistics.mean([t["r"] for t in tr if t["side"] == "long"] or [0]),
                    "short_avg": statistics.mean([t["r"] for t in tr if t["side"] == "short"] or [0])})
    def pctile(x, xs):
        return round(100 * sum(v < x for v in xs) / len(xs))
    d_all, d_l, d_s = out["desk"]["all"], out["desk"]["long"], out["desk"]["short"]
    out["random"] = {"runs": len(rnd), "avg_r_median": round(statistics.median(r["avg"] for r in rnd), 3),
                     "avg_r_p5_p95": [round(sorted(r["avg"] for r in rnd)[int(.05 * len(rnd))], 3), round(sorted(r["avg"] for r in rnd)[int(.95 * len(rnd)) - 1], 3)],
                     "long_avg_median": round(statistics.median(r["long_avg"] for r in rnd), 3),
                     "short_avg_median": round(statistics.median(r["short_avg"] for r in rnd), 3),
                     "desk_percentile_all": pctile(d_all["avg_r"], [r["avg"] for r in rnd]),
                     "desk_percentile_long": pctile(d_l["avg_r"], [r["long_avg"] for r in rnd]) if d_l["n"] else None,
                     "desk_percentile_short": pctile(d_s["avg_r"], [r["short_avg"] for r in rnd]) if d_s["n"] else None}
    regimes = defaultdict(int)
    for d, s in SCREENS.items():
        if d >= start:
            regimes[s["regime"]] += 1
    out["regime_days"] = dict(regimes)
    out["period"] = [time.strftime("%Y-%m-%d", time.gmtime(start * 86400)), time.strftime("%Y-%m-%d", time.gmtime(days[-1] * 86400))]
    out["run_at"] = time.strftime("%Y-%m-%d")
    json.dump(out, open(os.path.join(HERE, "results_latest.json"), "w"), indent=1)
    print(json.dumps(out, indent=1))
    print(f"done in {time.time()-t0:.0f}s")
