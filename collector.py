#!/usr/bin/env python3
"""Crypto desk collector: new/moving pools on Solana and Base.

Usage:
  HELIUS_API_KEY=... python3 collector.py [--data data]

Keeps one JSON line per token in data/tokens/YYYY-MM-DD.jsonl (day first seen),
fills in T+1h / T+1d / T+7d outcomes on later runs, logs each run to
data/runs.jsonl. Sources: GeckoTerminal, DexScreener, GoPlus, RugCheck,
Helius RPC (Solana holders; falls back to the public RPC without a key).
"""
import argparse, calendar, json, os, time, urllib.request, urllib.error

UA = {"User-Agent": "Mozilla/5.0 cryptodesk", "Accept": "application/json"}
CHAINS = {"solana": {"gt": "solana", "ds": "solana"},
          "base":   {"gt": "base",   "ds": "base"}}

# ---- filter settings (edit here) ------------------------------------------
MIN_LIQ_USD = 10_000        # pool liquidity floor at first sight
MAX_AGE_H = 72              # only pools younger than this
MAX_TOP10_PCT = 40          # top 10 holders, pool excluded
MIN_LP_LOCKED_PCT = 80      # share of LP burned or locked
MAX_SELL_TAX = 0.10         # Base only
MIN_AGE_H = 1.0             # cooling-off: younger pools are "too hot", re-checked each run
MAX_PC_H1 = 100             # cooling-off: up more than this % in the last hour is "too hot"
MAX_LAUNCH_WALLETS = 20     # Solana: this many wallets buying in the first 3 blocks = bundled launch
SNAPSHOTS = {"1h": 3600, "1d": 86400, "7d": 7 * 86400}
SNAP_TOLERANCE = {"1h": 3 * 3600, "1d": 12 * 3600, "7d": 2 * 86400}

STATS = {"calls": 0, "errors": 0, "rate_limited": 0}


def get(url, data=None, retries=1, pause=0.0):
    for attempt in range(retries + 1):
        try:
            STATS["calls"] += 1
            body = json.dumps(data).encode() if data is not None else None
            headers = dict(UA)
            if body:
                headers["Content-Type"] = "application/json"
            req = urllib.request.Request(url, data=body, headers=headers)
            with urllib.request.urlopen(req, timeout=10) as r:
                out = json.loads(r.read())
            if pause:
                time.sleep(pause)
            return out
        except urllib.error.HTTPError as e:
            if e.code == 429 and attempt < retries:
                STATS["rate_limited"] += 1
                time.sleep(8)
                continue
            STATS["errors"] += 1
            return None
        except Exception:
            if attempt < retries:
                time.sleep(2)
                continue
            STATS["errors"] += 1
            return None


def fnum(x, default=None):
    try:
        return float(x)
    except (TypeError, ValueError):
        return default


# ---- candidate discovery ---------------------------------------------------
def gecko_candidates(chain):
    """Token addresses from GeckoTerminal new pools (3 pages) and 1h trending."""
    net = CHAINS[chain]["gt"]
    addrs = []
    urls = [f"https://api.geckoterminal.com/api/v2/networks/{net}/new_pools?page={p}" for p in (1, 2, 3)]
    urls += [f"https://api.geckoterminal.com/api/v2/networks/{net}/trending_pools?duration={d}" for d in ("5m", "1h", "6h")]
    for u in urls:
        d = get(u, pause=4.0)
        if not d or "data" not in d:
            continue
        for p in d["data"]:
            a = p.get("attributes", {})
            if fnum(a.get("reserve_in_usd"), 0) < MIN_LIQ_USD:
                continue
            base = p.get("relationships", {}).get("base_token", {}).get("data", {}).get("id", "")
            if "_" in base:
                addrs.append(base.split("_", 1)[1])
    return addrs


def dexscreener_candidates():
    """Tokens that paid for a DexScreener profile or boost recently."""
    out = {"solana": set(), "base": set()}
    flags = {}
    for u, kind in (("https://api.dexscreener.com/token-profiles/latest/v1", "profile"),
                    ("https://api.dexscreener.com/token-boosts/latest/v1", "boost"),
                    ("https://api.dexscreener.com/token-boosts/top/v1", "boost")):
        d = get(u) or []
        for t in d:
            c = t.get("chainId")
            if c in out:
                a = t.get("tokenAddress")
                out[c].add(a)
                flags.setdefault((c, a), set()).add(kind)
    return out, flags


def jupiter_candidates():
    """Solana tokens under 72h old from Jupiter's recent and ranked lists, with organic score."""
    out, organic = set(), {}
    now = time.time()
    urls = ["https://lite-api.jup.ag/tokens/v2/recent"]
    urls += [f"https://lite-api.jup.ag/tokens/v2/{c}/{iv}?limit=100" for c in ("toptrending", "toptraded", "toporganicscore") for iv in ("5m", "1h", "6h")]
    for u in urls:
        for t in get(u, pause=0.3) or []:
            fp = (t.get("firstPool") or {}).get("createdAt") or t.get("createdAt")
            if not fp:
                continue
            try:
                age_h = (now - calendar.timegm(time.strptime(fp[:19], "%Y-%m-%dT%H:%M:%S"))) / 3600
            except ValueError:
                continue
            if age_h <= MAX_AGE_H and (t.get("liquidity") or 0) >= MIN_LIQ_USD:
                out.add(t["id"])
                organic[t["id"]] = round(t.get("organicScore") or 0)
    return out, organic


# ---- market data -----------------------------------------------------------
def best_pairs(chain, addrs):
    """DexScreener: most liquid pair per token, batched 30 at a time."""
    res = {}
    addrs = list(dict.fromkeys(addrs))
    for i in range(0, len(addrs), 30):
        chunk = addrs[i:i + 30]
        canon = {x.lower() if chain != "solana" else x: x for x in chunk}   # EVM addresses: match case-insensitively
        d = get(f"https://api.dexscreener.com/tokens/v1/{CHAINS[chain]['ds']}/{','.join(chunk)}") or []
        for p in d:
            a = p.get("baseToken", {}).get("address")
            a = canon.get(a.lower() if a and chain != "solana" else a)
            if not a:
                continue
            liq = fnum((p.get("liquidity") or {}).get("usd"), 0)
            if a not in res or liq > fnum((res[a].get("liquidity") or {}).get("usd"), 0):
                res[a] = p
    return res


# ---- safety checks ---------------------------------------------------------
def goplus_solana(addr):
    d = get(f"https://api.gopluslabs.io/api/v1/solana/token_security?contract_addresses={addr}", pause=1.0)
    r = ((d or {}).get("result") or {}).get(addr)
    if not r:
        return {}
    st = lambda k: (r.get(k) or {}).get("status") == "1"
    return {"mintable": st("mintable"), "freezable": st("freezable"),
            "balance_mutable": st("balance_mutable_authority"),
            "transfer_fee": bool(r.get("transfer_fee")),
            "transfer_hook": bool(r.get("transfer_hook"))}


def goplus_base(addr):
    d = get(f"https://api.gopluslabs.io/api/v1/token_security/8453?contract_addresses={addr}", pause=1.0)
    res = (d or {}).get("result") or {}
    r = res.get(addr.lower()) or res.get(addr)
    if not r:
        return {}
    one = lambda k: str(r.get(k)) == "1"
    holders = r.get("holders") or []
    # top 10 non-contract, non-locked holders
    ppl = [fnum(h.get("percent"), 0) for h in holders
           if str(h.get("is_contract")) != "1" and str(h.get("is_locked")) != "1"]
    top10 = sum(sorted(ppl, reverse=True)[:10]) * 100
    lp = r.get("lp_holders") or []
    lp_locked = sum(fnum(h.get("percent"), 0) for h in lp
                    if str(h.get("is_locked")) == "1"
                    or (h.get("address") or "").lower().startswith("0x000000000000000000000000000000000000dead")
                    or (h.get("address") or "") == "0x0000000000000000000000000000000000000000") * 100
    return {"honeypot": one("is_honeypot"), "mintable": one("is_mintable"),
            "hidden_owner": one("hidden_owner"), "owner_change_balance": one("owner_change_balance"),
            "cannot_sell_all": one("cannot_sell_all"), "transfer_pausable": one("transfer_pausable"),
            "sell_tax": fnum(r.get("sell_tax"), 0.0), "buy_tax": fnum(r.get("buy_tax"), 0.0),
            "top10_pct": round(top10, 1) if ppl else None,
            "lp_locked_pct": round(lp_locked, 1) if lp else None,
            "holder_count": int(fnum(r.get("holder_count"), 0) or 0)}


def rugcheck(addr):
    d = get(f"https://api.rugcheck.xyz/v1/tokens/{addr}/report/summary", pause=0.5)
    if not d:
        return {}
    return {"rug_score": d.get("score_normalised"),
            "lp_locked_pct": round(fnum(d.get("lpLockedPct"), 0), 1) if d.get("lpLockedPct") is not None else None,
            "rug_risks": [f"{x.get('name')} ({x.get('level')})" for x in d.get("risks") or []]}


def solana_top10(addr, pool_base_amount):
    key = os.environ.get("HELIUS_API_KEY")
    rpc = f"https://mainnet.helius-rpc.com/?api-key={key}" if key else "https://api.mainnet-beta.solana.com"
    sup = get(rpc, {"jsonrpc": "2.0", "id": 1, "method": "getTokenSupply", "params": [addr]}, pause=0.1)
    big = get(rpc, {"jsonrpc": "2.0", "id": 1, "method": "getTokenLargestAccounts", "params": [addr]}, pause=0.1)
    try:
        supply = fnum(sup["result"]["value"]["uiAmount"])
        accts = [fnum(a["uiAmount"], 0) for a in big["result"]["value"]]
    except Exception:
        return None
    if not supply:
        return None
    # drop the pool's own token account (matches DexScreener liquidity.base)
    if pool_base_amount:
        for i, amt in enumerate(accts):
            if abs(amt - pool_base_amount) <= 0.03 * pool_base_amount:
                accts.pop(i)
                break
    return round(sum(sorted(accts, reverse=True)[:10]) / supply * 100, 1)


def launch_bundle(mint, slots=3):
    """Solana: wallets that bought in the first `slots` blocks, and the share of supply they took.
    Many distinct wallets in the launch block means one operator split a bundle across fresh wallets."""
    key = os.environ.get("HELIUS_API_KEY")
    if not key:
        return {}
    rpc = f"https://mainnet.helius-rpc.com/?api-key={key}"
    r = get(rpc, {"jsonrpc": "2.0", "id": 1, "method": "getTransactionsForAddress",
                  "params": [mint, {"transactionDetails": "full", "sortOrder": "asc", "limit": 100,
                                    "encoding": "jsonParsed", "maxSupportedTransactionVersion": 1,
                                    "filters": {"status": "succeeded"}}]}, pause=0.1)
    txs = ((r or {}).get("result") or {}).get("data") or []
    sup = get(rpc, {"jsonrpc": "2.0", "id": 1, "method": "getTokenSupply", "params": [mint]}, pause=0.1)
    try:
        supply = float(sup["result"]["value"]["uiAmount"])
    except Exception:
        return {}
    if not txs or not supply:
        return {}
    s0, got = txs[0]["slot"], {}
    for tx in txs:
        if tx["slot"] - s0 >= slots:
            break
        m = tx.get("meta") or {}
        pre = {b.get("owner"): float(b["uiTokenAmount"]["uiAmount"] or 0) for b in m.get("preTokenBalances", []) if b.get("mint") == mint}
        for b in m.get("postTokenBalances", []):
            o = b.get("owner")
            d = float(b["uiTokenAmount"]["uiAmount"] or 0) - pre.get(o, 0)
            if b.get("mint") == mint and d > 0:
                got[o] = got.get(o, 0) + d
    vals = sorted(got.values(), reverse=True)
    if vals and vals[0] / supply > 0.5:      # the bonding curve / pool receiving supply is not a buyer
        vals = vals[1:]
    return {"launch_wallets": len(vals), "launch_share": round(sum(vals) / supply * 100, 1)}


# ---- verdict and score -----------------------------------------------------
def judge(t):
    fails = []
    if (t.get("liq_usd") or 0) < MIN_LIQ_USD:
        fails.append("liquidity under $10k")
    if t.get("age_h") is not None and t["age_h"] > MAX_AGE_H:
        fails.append("older than 72h")
    if (t.get("launch_wallets") or 0) >= MAX_LAUNCH_WALLETS:
        fails.append(f"bundled launch: {t['launch_wallets']} wallets bought in the first 3 blocks")
    if t.get("mintable"):
        fails.append("mint authority live")
    if t.get("freezable"):
        fails.append("freeze authority live")
    if t.get("balance_mutable") or t.get("owner_change_balance"):
        fails.append("owner can change balances")
    if t.get("transfer_fee") or t.get("transfer_hook"):
        fails.append("transfer fee or hook")
    if t.get("honeypot") or t.get("cannot_sell_all"):
        fails.append("honeypot")
    if t.get("hidden_owner") or t.get("transfer_pausable"):
        fails.append("owner can pause or is hidden")
    if (t.get("sell_tax") or 0) > MAX_SELL_TAX:
        fails.append("sell tax over 10%")
    if t.get("top10_pct") is not None and t["top10_pct"] > MAX_TOP10_PCT:
        fails.append(f"top 10 hold {t['top10_pct']:.0f}%")
    if t.get("lp_locked_pct") is not None and t["lp_locked_pct"] < MIN_LP_LOCKED_PCT:
        fails.append(f"LP only {t['lp_locked_pct']:.0f}% locked")
    if t.get("top10_pct") is None:
        fails.append("holder data missing")
    if t.get("lp_locked_pct") is None and t["chain"] == "base":
        fails.append("LP lock unknown")
    if any("danger" in r for r in t.get("rug_risks") or []):
        fails.append("RugCheck danger flag")
    return fails


def hot(t):
    """Cooling-off: not a fail, re-checked on later runs."""
    h = []
    if t.get("age_h") is not None and t["age_h"] < MIN_AGE_H:
        h.append("too hot: under 1h old")
    if (t.get("pc_h1") or 0) > MAX_PC_H1:
        h.append(f"too hot: up {t['pc_h1']:.0f}% in the last hour")
    return h


def score(t):
    """0-100. Activity relative to size, steady buy pressure, holder spread, no sudden spike."""
    liq = max(t.get("liq_usd") or 1, 1)
    turnover = min((t.get("vol_h1") or 0) / liq, 3) / 3                       # 1h volume vs liquidity
    b, s_ = (t.get("buys_h6") or t.get("buys_h1") or 0), (t.get("sells_h6") or t.get("sells_h1") or 0)
    pressure = b / (b + s_) if b + s_ >= 20 else 0.5                         # buyer share over 6h
    spread = 1 - min((t.get("top10_pct") or 40) / 40, 1)                     # lower concentration is better
    h6 = (t.get("vol_h6") or 0) / 6
    spike = (t.get("vol_h1") or 0) / h6 if h6 else 1                         # last hour vs 6h hourly average
    steady = 1 - min(max(spike - 1, 0) / 4, 1)                               # 1x = steady, 5x+ = spike
    raw = 0.30 * turnover + 0.30 * pressure + 0.25 * spread + 0.15 * steady
    return round(raw * 100)


# ---- main ------------------------------------------------------------------
def build_doc(chain, addr, pair, now, flags):
    liq = pair.get("liquidity") or {}
    tx = (pair.get("txns") or {}).get("h1") or {}
    created = (pair.get("pairCreatedAt") or 0) / 1000
    t = {"id": f"{chain}_{addr}", "chain": chain, "address": addr,
         "symbol": (pair.get("baseToken") or {}).get("symbol"),
         "name": (pair.get("baseToken") or {}).get("name"),
         "pair": pair.get("pairAddress"), "dex": pair.get("dexId"), "url": pair.get("url"),
         "first_seen": int(now), "pair_created": int(created) if created else None,
         "age_h": round((now - created) / 3600, 1) if created else None,
         "price0": fnum(pair.get("priceUsd")), "liq_usd": fnum(liq.get("usd")),
         "fdv": fnum(pair.get("fdv")), "mcap": fnum(pair.get("marketCap")),
         "vol_h1": fnum((pair.get("volume") or {}).get("h1")),
         "vol_h24": fnum((pair.get("volume") or {}).get("h24")),
         "buys_h1": tx.get("buys"), "sells_h1": tx.get("sells"),
         "buys_h6": ((pair.get("txns") or {}).get("h6") or {}).get("buys"),
         "sells_h6": ((pair.get("txns") or {}).get("h6") or {}).get("sells"),
         "vol_h6": fnum((pair.get("volume") or {}).get("h6")),
         "pc_h1": fnum((pair.get("priceChange") or {}).get("h1")),
         "pc_h24": fnum((pair.get("priceChange") or {}).get("h24")),
         "socials": len(((pair.get("info") or {}).get("socials")) or []),
         "paid_profile": "profile" in flags.get((chain, addr), set()),
         "boosted": "boost" in flags.get((chain, addr), set())}
    if chain == "solana":
        t.update(goplus_solana(addr))
        t.update(rugcheck(addr))
        t["top10_pct"] = solana_top10(addr, fnum(liq.get("base")))
    else:
        t.update(goplus_base(addr))
    t["fails"] = judge(t)
    if chain == "solana" and not t["fails"]:          # bundle check only where it can still change the verdict
        t.update(launch_bundle(addr))
        t["fails"] = judge(t)
    t["hot"] = hot(t)
    t["verdict"] = "fail" if t["fails"] else "hot" if t["hot"] else "pass"
    t["score"] = score(t)
    if t["verdict"] == "pass":
        t["passed_at"], t["price_pass"] = int(now), t["price0"]
    return t


def recheck_hot(tracked, now):
    """Re-judge tokens parked as too hot, with fresh market data; safety results are kept."""
    out, by_chain = [], {}
    for t in tracked:
        if t.get("verdict") == "hot" and now - t["first_seen"] <= MAX_AGE_H * 3600:
            by_chain.setdefault(t["chain"], []).append(t)
    for chain, ts in by_chain.items():
        pairs = best_pairs(chain, [t["address"] for t in ts])
        for t in ts:
            p = pairs.get(t["address"])
            if not p:
                continue
            fresh = build_market(t, p, now)
            u = {"id": t["id"], **fresh}
            merged = {**t, **fresh}
            if chain == "solana" and "launch_wallets" not in t:
                u.update(launch_bundle(t["address"]))
                merged.update(u)
            u["fails"] = judge(merged)
            u["hot"] = hot(merged)
            u["verdict"] = "fail" if u["fails"] else "hot" if u["hot"] else "pass"
            u["score"] = score(merged)
            if u["verdict"] == "pass":
                u["passed_at"], u["price_pass"] = int(now), fnum(p.get("priceUsd"))
            out.append(u)
    return out


def build_market(t, pair, now):
    liq = pair.get("liquidity") or {}
    tx1 = (pair.get("txns") or {}).get("h1") or {}
    tx6 = (pair.get("txns") or {}).get("h6") or {}
    created = (pair.get("pairCreatedAt") or 0) / 1000
    return {"age_h": round((now - created) / 3600, 1) if created else t.get("age_h"),
            "liq_usd": fnum(liq.get("usd")), "fdv": fnum(pair.get("fdv")),
            "vol_h1": fnum((pair.get("volume") or {}).get("h1")), "vol_h6": fnum((pair.get("volume") or {}).get("h6")),
            "buys_h1": tx1.get("buys"), "sells_h1": tx1.get("sells"), "buys_h6": tx6.get("buys"), "sells_h6": tx6.get("sells"),
            "pc_h1": fnum((pair.get("priceChange") or {}).get("h1")), "rechecked_at": int(now)}


def snapshots(tracked, now):
    """Outcome snapshots for tokens whose 1h/1d/7d mark has come."""
    due = {}
    for t in tracked:
        age = now - (t.get("passed_at") or t.get("first_seen") or now)
        for k, secs in SNAPSHOTS.items():
            if t.get(f"ret_{k}") is None and secs <= age <= secs + SNAP_TOLERANCE[k]:
                due.setdefault(t["chain"], []).append((t, k))
    updates = {}
    for chain, items in due.items():
        pairs = best_pairs(chain, [t["address"] for t, _ in items])
        for t, k in items:
            p = pairs.get(t["address"])
            u = updates.setdefault(t["id"], {"id": t["id"]})
            if not p:
                u[f"ret_{k}"] = -100.0
                u[f"liq_{k}"] = 0.0
                u["dead"] = True
                continue
            px = fnum(p.get("priceUsd"))
            liq = fnum((p.get("liquidity") or {}).get("usd"), 0)
            p0 = t.get("price_pass") or t.get("price0")
            u[f"liq_{k}"] = liq
            u[f"ret_{k}"] = round((px / p0 - 1) * 100, 1) if px and p0 else None
            if liq < 1000:
                u["dead"] = True
    return list(updates.values())


def load_tracked(data_dir, now):
    """Tokens first seen in the last 10 days, from the per-day files."""
    import glob
    tracked, files = [], {}
    for f in sorted(glob.glob(os.path.join(data_dir, "tokens", "*.jsonl"))):
        day = os.path.basename(f)[:10]
        if time.mktime(time.strptime(day, "%Y-%m-%d")) < now - 10 * 86400:
            continue
        rows = [json.loads(l) for l in open(f) if l.strip()]
        files[f] = rows
        tracked += rows
    return tracked, files


def save(data_dir, files, new, updates, log):
    by_id = {u["id"]: u for u in updates}
    for f, rows in files.items():
        for r in rows:
            if r["id"] in by_id:
                r.update({k: v for k, v in by_id[r["id"]].items() if k != "id"})
    for t in new:
        f = os.path.join(data_dir, "tokens", time.strftime("%Y-%m-%d", time.gmtime(t["first_seen"])) + ".jsonl")
        files.setdefault(f, [json.loads(l) for l in open(f)] if os.path.exists(f) else []).append(t)
    for f, rows in files.items():
        with open(f, "w") as fh:
            for r in rows:
                fh.write(json.dumps(r, ensure_ascii=False, separators=(",", ":")) + "\n")
    with open(os.path.join(data_dir, "runs.jsonl"), "a") as fh:
        fh.write(json.dumps(log) + "\n")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default="data")
    ap.add_argument("--max-new", type=int, default=100)
    a = ap.parse_args()
    now = time.time()
    os.makedirs(os.path.join(a.data, "tokens"), exist_ok=True)
    tracked, files = load_tracked(a.data, now)
    known = {t["id"] for t in tracked}

    ds, flags = dexscreener_candidates()
    jup, organic = jupiter_candidates()
    new, per_chain = [], {}
    for chain in CHAINS:
        extra = list(jup) if chain == "solana" else []
        cands = list(dict.fromkeys(gecko_candidates(chain) + list(ds[chain]) + extra))
        cands = [c for c in cands if f"{chain}_{c}" not in known]
        pairs = best_pairs(chain, cands)
        keep = []
        for addr, p in pairs.items():
            created = (p.get("pairCreatedAt") or 0) / 1000
            age_h = (now - created) / 3600 if created else 999
            if fnum((p.get("liquidity") or {}).get("usd"), 0) >= MIN_LIQ_USD and age_h <= MAX_AGE_H:
                keep.append((addr, p))
        keep.sort(key=lambda x: -fnum((x[1].get("liquidity") or {}).get("usd"), 0))
        per_chain[chain] = {"candidates": len(cands), "young_liquid": len(keep)}
        for addr, p in keep[: a.max_new // len(CHAINS)]:
            doc = build_doc(chain, addr, p, now, flags)
            if addr in organic:
                doc["organic"] = organic[addr]
            new.append(doc)

    rechecks = recheck_hot(tracked, now)
    updates = snapshots(tracked, now)
    ids = {u["id"]: u for u in updates}
    for r in rechecks:
        ids.setdefault(r["id"], {"id": r["id"]}).update(r)
    updates = list(ids.values())
    log = {"ts": int(now), "per_chain": per_chain, "new": len(new),
           "passed": sum(t["verdict"] == "pass" for t in new),
           "hot": sum(t["verdict"] == "hot" for t in new),
           "rechecked": len(rechecks), "passed_on_recheck": sum(r["verdict"] == "pass" for r in rechecks),
           "snapshots": len(updates), **STATS}
    save(a.data, files, new, updates, log)
    print(json.dumps(log))


if __name__ == "__main__":
    main()
