#!/usr/bin/env python3
"""Daily long/short screen on Hyperliquid perps.

  python3 ls/ls_screen.py [--data data/ls] [--risk 0.5]

Universe: live Hyperliquid perps (main market) with >= $3M open interest and
>= $2M average daily volume over the last 7 days, at least 40 days of history.
For each coin: strength vs BTC (7d, 30d), trend (EMA20/EMA50), 20-day breakout,
ATR, beta to BTC, funding, open interest (and its change once history exists),
plus market cap / FDV from CoinGecko and fees / revenue from DefiLlama.
Writes data/ls/latest.json and data/ls/daily/<date>.json, logs the day's picks
to data/ls/book.jsonl and settles older picks (stop or target first, 14-day cap).
"""
import argparse, json, math, os, statistics, time, urllib.error, urllib.request

INFO = "https://api.hyperliquid.xyz/info"
H = {"User-Agent": "Mozilla/5.0", "Accept": "application/json"}
MIN_OI, MIN_VOL7 = 3e6, 2e6
STOP_ATR, TARGET_R, MAX_DAYS = 2.0, 2.0, 14
HERE = os.path.dirname(os.path.abspath(__file__))


def post(body):
    for i in range(3):
        try:
            r = urllib.request.Request(INFO, data=json.dumps(body).encode(), headers={"content-type": "application/json"})
            return json.loads(urllib.request.urlopen(r, timeout=30).read())
        except Exception:
            time.sleep(2 + 3 * i)
    return None


def get(url, tries=4):
    for i in range(tries):
        try:
            return json.loads(urllib.request.urlopen(urllib.request.Request(url, headers=H), timeout=60).read())
        except urllib.error.HTTPError as e:
            if e.code == 429 and i < tries - 1:
                time.sleep(20 * (i + 1))      # CoinGecko's free tier throttles hard
                continue
            return None
        except Exception:
            time.sleep(3)
    return None


def ema(xs, n):
    k, e = 2 / (n + 1), xs[0]
    for x in xs[1:]:
        e = x * k + e * (1 - k)
    return e


def pct_rank(vals):
    s = sorted(v for v in vals if v is not None)
    return [None if v is None else (sum(x < v for x in s) + 0.5 * (sum(x == v for x in s) - 1)) / max(len(s) - 1, 1) for v in vals]


def candles(coin, days=200):
    c = post({"type": "candleSnapshot", "req": {"coin": coin, "interval": "1d",
              "startTime": int((time.time() - days * 86400) * 1000)}}) or []
    return [{"t": x["t"] // 1000, "o": float(x["o"]), "h": float(x["h"]), "l": float(x["l"]),
             "c": float(x["c"]), "v": float(x["v"])} for x in c]


def fundamentals():
    """symbol -> mcap, fdv (CoinGecko top 500) and 30d fees / revenue (DefiLlama)."""
    out = {}
    for page in (1, 2):
        for t in get(f"https://api.coingecko.com/api/v3/coins/markets?vs_currency=usd&order=market_cap_desc&per_page=250&page={page}") or []:
            sym = (t.get("symbol") or "").upper()
            if sym and sym not in out:                      # largest market cap wins on symbol clashes
                out[sym] = {"mcap": t.get("market_cap"), "fdv": t.get("fully_diluted_valuation"), "cg_id": t.get("id")}
        time.sleep(2)
    # DefiLlama: fees/revenue rows are per protocol version; map them to a token via /protocols
    sym_of = {}
    for p in get("https://api.llama.fi/protocols") or []:
        sym = (p.get("symbol") or "").upper()
        if not sym or sym == "-":
            continue
        sym_of[str(p.get("id"))] = sym
        if p.get("parentProtocol"):
            sym_of.setdefault(p["parentProtocol"], sym)
    for kind, dt in (("fees", "dailyFees"), ("revenue", "dailyRevenue")):
        d = get(f"https://api.llama.fi/overview/fees?excludeTotalDataChart=true&excludeTotalDataChartBreakdown=true&dataType={dt}") or {}
        tot = {}
        for p in d.get("protocols", []):
            sym = sym_of.get(p.get("parentProtocol") or "") or sym_of.get(str(p.get("defillamaId")))
            if sym and p.get("total30d"):
                tot[sym] = tot.get(sym, 0) + p["total30d"]
        for sym, v in tot.items():
            out.setdefault(sym, {})[f"{kind}_30d"] = round(v)
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default="data/ls")
    ap.add_argument("--risk", type=float, default=0.5, help="% of equity risked per trade")
    a = ap.parse_args()
    os.makedirs(os.path.join(a.data, "daily"), exist_ok=True)
    now = time.time()
    today = time.strftime("%Y-%m-%d", time.gmtime(now))
    sectors = json.load(open(os.path.join(HERE, "sectors.json")))

    meta, ctx = post({"type": "metaAndAssetCtxs"})
    live = []
    for m, c in zip(meta["universe"], ctx):
        if m.get("isDelisted") or sectors.get(m["name"]) == "Exclude":
            continue
        px = float(c.get("markPx") or 0)
        oi = float(c["openInterest"]) * px
        if oi >= MIN_OI:
            live.append((m, c, px, oi))

    # yesterday's snapshot, for open-interest change
    prev = {}
    for back in (1, 7):
        f = os.path.join(a.data, "daily", time.strftime("%Y-%m-%d", time.gmtime(now - back * 86400)) + ".json")
        if os.path.exists(f):
            prev[back] = {r["coin"]: r for r in json.load(open(f))["coins"]}

    hist = {"BTC": candles("BTC")}
    rows = []
    for m, c, px, oi in live:
        name = m["name"]
        k = hist.get(name) or candles(name)
        hist[name] = k
        time.sleep(0.15)
        done = k[:-1]                       # completed days; today's candle is partial
        if len(done) < 40:
            continue
        vol7 = statistics.mean(x["v"] * x["c"] for x in done[-7:])
        if vol7 < MIN_VOL7:
            continue
        closes = [x["c"] for x in done] + [px]
        trs = [max(x["h"] - x["l"], abs(x["h"] - p["c"]), abs(x["l"] - p["c"])) for p, x in zip(done[-15:-1], done[-14:])]
        rows.append({"coin": name, "sector": sectors.get(name, "Other"), "px": px, "oi_usd": round(oi),
                     "vol7_usd": round(vol7), "funding_ann": round(float(c["funding"]) * 24 * 365 * 100, 1),
                     "max_lev": m.get("maxLeverage"),
                     "r7": px / closes[-8] - 1, "r30": px / closes[-31] - 1,
                     "ema20": ema(closes[-60:], 20), "ema50": ema(closes[-120:], 50),
                     "hi20": max(x["h"] for x in done[-20:]), "lo20": min(x["l"] for x in done[-20:]),
                     "atr_pct": statistics.mean(trs) / px, "_closes": closes,
                     "oi_chg_1d": round(oi / prev[1][name]["oi_usd"] - 1, 3) if 1 in prev and name in prev[1] else None,
                     "oi_chg_7d": round(oi / prev[7][name]["oi_usd"] - 1, 3) if 7 in prev and name in prev[7] else None})

    btc = next(r for r in rows if r["coin"] == "BTC")
    bret = [math.log(b / a) for a, b in zip(btc["_closes"][-61:-1], btc["_closes"][-60:])]
    for r in rows:
        r["rs7"] = (1 + r["r7"]) / (1 + btc["r7"]) - 1
        r["rs30"] = (1 + r["r30"]) / (1 + btc["r30"]) - 1
        cr = [math.log(b / a) for a, b in zip(r["_closes"][-61:-1], r["_closes"][-60:])]
        n = min(len(cr), len(bret))
        x, y = bret[-n:], cr[-n:]
        mx, my = statistics.mean(x), statistics.mean(y)
        vx = sum((v - mx) ** 2 for v in x)
        r["beta"] = round(sum((u - mx) * (v - my) for u, v in zip(x, y)) / vx, 2) if vx else 1.0
        r["trend"] = 1 if r["px"] > r["ema20"] > r["ema50"] else -1 if r["px"] < r["ema20"] < r["ema50"] else 0
        r["breakout"] = 1 if r["px"] > r["hi20"] else -1 if r["px"] < r["lo20"] else 0

    alts = [r for r in rows if r["sector"] != "Majors"]
    p30, p7 = pct_rank([r["rs30"] for r in rows]), pct_rank([r["rs7"] for r in rows])
    for r, a30, a7 in zip(rows, p30, p7):
        mom = 0.6 * a30 + 0.4 * a7
        f = r["funding_ann"]
        oi_up = (r["oi_chg_7d"] or 0) > 0.1
        r["long_score"] = round(100 * max(0, 0.55 * mom + 0.25 * (r["trend"] == 1) + 0.10 * (r["breakout"] == 1)
                                  + 0.10 * (f < 20) - 0.15 * (f > 50) + 0.05 * (oi_up and r["r7"] > 0)))
        r["short_score"] = round(100 * max(0, 0.55 * (1 - mom) + 0.25 * (r["trend"] == -1) + 0.10 * (r["breakout"] == -1)
                                   + 0.10 * (f > -10) - 0.15 * (f < -40) + 0.05 * (oi_up and r["r7"] < 0)))

    # regime
    breadth = sum(r["px"] > r["ema50"] for r in alts) / max(len(alts), 1)
    b_up, b_up20 = btc["px"] > btc["ema50"], btc["px"] > btc["ema20"]
    regime = "risk-on" if b_up and breadth >= 0.55 else "risk-off" if not b_up and breadth <= 0.45 else "mixed"
    # Sizing from the backtest (Jun 2023 - Dec 2026, see ls/backtest): shorting the weakest alts only had an
    # edge in mixed markets; in risk-off it did no better than random; outright longs lost money.
    lean = {"risk-on": "No outright trades: longs lost in the backtest and shorts fight the trend. Pairs only",
            "risk-off": "Half-size shorts as a market bet: the ranking did no better than random here. No pairs",
            "mixed": "Full-size shorts: the one regime where the ranking had a real edge. Pairs allowed"}[regime]

    fund = fundamentals()
    cache_p = os.path.join(a.data, "fundamentals_cache.json")
    cache = json.load(open(cache_p)) if os.path.exists(cache_p) else {}
    for sym, f in fund.items():                 # keep the last good value for each field
        cache.setdefault(sym, {}).update({k: v for k, v in f.items() if v is not None})
    json.dump(cache, open(cache_p, "w"), separators=(",", ":"))
    fund = cache
    for r in rows:
        f = fund.get(r["coin"].lstrip("k").upper()) or {}
        r["mcap"], r["fdv"] = f.get("mcap"), f.get("fdv")
        r["fdv_mcap"] = round(f["fdv"] / f["mcap"], 2) if f.get("fdv") and f.get("mcap") else None
        r["fees_30d"], r["revenue_30d"] = f.get("fees_30d"), f.get("revenue_30d")
        r["mcap_to_rev"] = round(f["mcap"] / (f["revenue_30d"] * 12), 1) if f.get("mcap") and f.get("revenue_30d") else None

    def plan(r, side):
        stop_d = STOP_ATR * r["atr_pct"]
        if side == "long":
            mult, note = 0.0, "not traded outright: longs lost in the backtest"
        elif regime == "mixed":
            mult, note = 1.0, "full size"
        elif regime == "risk-off":
            mult, note = 0.5, "half size, market bet"
        else:
            mult, note = 0.0, "no outright shorts in risk-on"
        sgn = 1 if side == "long" else -1
        return {"coin": r["coin"], "side": side, "entry": r["px"],
                "stop": round(r["px"] * (1 - sgn * stop_d), 8),
                "target": round(r["px"] * (1 + sgn * stop_d * TARGET_R), 8),
                "stop_pct": round(100 * stop_d, 1), "size_mult": mult,
                "notional_pct": round(a.risk / stop_d * mult, 1) if stop_d else 0, "size_note": note}

    longs = sorted(alts, key=lambda r: -r["long_score"])[:5]
    shorts = sorted(alts, key=lambda r: -r["short_score"])[:5]
    pairs = []
    by_sec = {}
    for r in alts:
        by_sec.setdefault(r["sector"], []).append(r)
    for sec, rs in by_sec.items():
        if sec == "Other" or len(rs) < 2:
            continue
        lo = max(rs, key=lambda r: r["long_score"])
        sh = max((r for r in rs if r is not lo), key=lambda r: r["short_score"])
        gap = lo["long_score"] - (100 - sh["short_score"])
        if gap >= 25:
            pairs.append({"sector": sec, "long": lo["coin"], "short": sh["coin"], "gap": gap,
                          "hedge_ratio": round(lo["beta"] / sh["beta"], 2) if lo["beta"] > 0.2 and sh["beta"] > 0.2 else 1.0,
                          "long_entry": lo["px"], "short_entry": sh["px"],
                          "stop_pct": round(100 * STOP_ATR * math.sqrt(lo["atr_pct"] ** 2 + sh["atr_pct"] ** 2) * 0.7, 1)})
    pairs.sort(key=lambda p: -p["gap"])
    pairs = pairs[:4] if regime != "risk-off" else []   # strong-minus-weak lost ~2% a week in risk-off

    clean = [{k: (round(v, 4) if isinstance(v, float) else v) for k, v in r.items() if not k.startswith("_")} for r in rows]
    snap = {"date": today, "ts": int(now), "regime": regime, "lean": lean, "breadth": round(breadth, 2),
            "btc": {"px": btc["px"], "above_ema50": b_up, "above_ema20": b_up20, "r7": round(btc["r7"], 4), "r30": round(btc["r30"], 4)},
            "risk_pct": a.risk, "coins": clean,
            "longs": [plan(r, "long") for r in longs], "shorts": [plan(r, "short") for r in shorts], "pairs": pairs}
    json.dump(snap, open(os.path.join(a.data, "daily", today + ".json"), "w"), separators=(",", ":"))
    json.dump(snap, open(os.path.join(a.data, "latest.json"), "w"), indent=1)

    # paper book: log today's picks once, settle open ones
    bpath = os.path.join(a.data, "book.jsonl")
    book = [json.loads(l) for l in open(bpath)] if os.path.exists(bpath) else []
    if not any(b["date"] == today for b in book):
        for p in snap["longs"] + snap["shorts"]:
            if p["size_mult"] > 0:              # the book tests the rules: only trades the desk would take
                book.append({"date": today, "ts": int(now), "kind": "single", **p, "status": "open"})
        for p in pairs:
            book.append({"date": today, "ts": int(now), "kind": "pair", "coin": f"{p['long']}/{p['short']}", "side": "pair",
                         "long": p["long"], "short": p["short"], "long_entry": p["long_entry"],
                         "short_entry": p["short_entry"], "hedge_ratio": p["hedge_ratio"],
                         "stop_pct": p["stop_pct"], "status": "open"})
    for b in book:
        if b["status"] != "open":
            continue
        if b["kind"] == "single":
            k = [x for x in hist.get(b["coin"]) or candles(b["coin"]) if x["t"] + 86400 > b["ts"]]
            res = None
            for x in k:
                hit_stop = x["l"] <= b["stop"] if b["side"] == "long" else x["h"] >= b["stop"]
                hit_tgt = x["h"] >= b["target"] if b["side"] == "long" else x["l"] <= b["target"]
                if hit_stop:                       # same-day ambiguity counts as a stop
                    res = ("stop", -1.0, x["t"]); break
                if hit_tgt:
                    res = ("target", TARGET_R, x["t"]); break
            if not res and now - b["ts"] > MAX_DAYS * 86400 and k:
                last = k[-1]["c"]
                r_mult = (last / b["entry"] - 1) / (b["stop_pct"] / 100) * (1 if b["side"] == "long" else -1)
                res = ("time", round(r_mult, 2), k[-1]["t"])
            if res:
                b.update({"status": res[0], "r": res[1], "closed_ts": res[2]})
            elif k:
                last = k[-1]["c"]
                b["r_open"] = round((last / b["entry"] - 1) / (b["stop_pct"] / 100) * (1 if b["side"] == "long" else -1), 2)
        else:
            kl, ks = hist.get(b["long"]) or candles(b["long"]), hist.get(b["short"]) or candles(b["short"])
            if kl and ks:
                spread = (kl[-1]["c"] / b["long_entry"] - 1) - b["hedge_ratio"] * (ks[-1]["c"] / b["short_entry"] - 1)
                r_mult = round(spread / (b["stop_pct"] / 100), 2)
                if r_mult <= -1:
                    b.update({"status": "stop", "r": -1.0, "closed_ts": int(now)})
                elif r_mult >= TARGET_R:
                    b.update({"status": "target", "r": TARGET_R, "closed_ts": int(now)})
                elif now - b["ts"] > MAX_DAYS * 86400:
                    b.update({"status": "time", "r": r_mult, "closed_ts": int(now)})
                else:
                    b["r_open"] = r_mult
    with open(bpath, "w") as f:
        for b in book:
            f.write(json.dumps(b, separators=(",", ":")) + "\n")
    closed = [b for b in book if b["status"] != "open"]
    print(json.dumps({"date": today, "regime": regime, "breadth": round(breadth, 2), "universe": len(rows),
                      "longs": [p["coin"] for p in snap["longs"]], "shorts": [p["coin"] for p in snap["shorts"]],
                      "pairs": [f"{p['long']}/{p['short']}" for p in pairs],
                      "book_open": len(book) - len(closed), "book_closed": len(closed)}))


if __name__ == "__main__":
    main()
