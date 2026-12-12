#!/usr/bin/env python3
"""Seed wallets: who keeps buying early into winners.

  HELIUS_API_KEY=... python3 wallets.py [--min-hits 3]

Reads data/winners.jsonl (one token per line: mint, symbol, launch, dev, ...).
For each winner not yet processed, pulls its earliest transactions from Helius
(oldest first), keeps the first ~300 distinct buyers after the launch blocks,
and caches them in data/early_buyers/<mint>.json. Then ranks wallets by how
many different winners they bought early, and writes data/seed_wallets.json.
"""
import argparse, glob, json, os, statistics, time, urllib.request, urllib.error

KEY = os.environ.get("HELIUS_API_KEY")
RPC = f"https://mainnet.helius-rpc.com/?api-key={KEY}"
SKIP_SLOTS = 3          # launch block + 2: creator bundles and sniper bots
SAMPLE_AT = (180, 600, 1800, 3600, 7200)  # seconds after launch: skip the bot rush, then spread out
PAGES_PER_SAMPLE = 5
MIN_SOL = 0.05          # ignore dust buys
WSOL = "So11111111111111111111111111111111111111112"
MAX_DELAY_S = 6 * 3600  # only count buys within 6h of launch
CALLS = {"n": 0}


def rpc(method, params):
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}).encode()
    for attempt in range(3):
        try:
            CALLS["n"] += 1
            req = urllib.request.Request(RPC, data=body, headers={"content-type": "application/json"})
            r = json.loads(urllib.request.urlopen(req, timeout=40).read())
            if "error" in r and r["error"].get("code") == 429:
                time.sleep(5); continue
            return r
        except urllib.error.HTTPError as e:
            if e.code == 429:
                time.sleep(5); continue
            return {"error": {"code": e.code}}
        except Exception:
            time.sleep(2)
    return {"error": {"code": "timeout"}}


def key_of(k):
    return k["pubkey"] if isinstance(k, dict) else k


def early_buyers(mint, dev=None):
    """First MAX_BUYERS distinct signer wallets whose balance of mint rose, after the launch blocks."""
    buyers, token, first_slot, first_time, pages = {}, None, None, None, 0
    insiders = set()
    # launch slot and time from the very first transaction
    r0 = rpc("getTransactionsForAddress", [mint, {"transactionDetails": "full", "sortOrder": "asc", "limit": 20,
             "encoding": "jsonParsed", "maxSupportedTransactionVersion": 1, "filters": {"status": "succeeded"}}])
    first = ((r0.get("result") or {}).get("data") or [])
    if first:
        first_slot, first_time = first[0]["slot"], first[0]["blockTime"]
        for tx in first:
            if tx["slot"] - first_slot < SKIP_SLOTS:
                m = tx.get("meta") or {}
                for b in m.get("postTokenBalances", []):
                    if b.get("mint") == mint and b.get("owner") and b.get("owner") != dev:
                        insiders.add(b["owner"])
    for start in (SAMPLE_AT if first_time else ()):
      token, sp = None, 0
      while sp < PAGES_PER_SAMPLE:
        opts = {"transactionDetails": "full", "sortOrder": "asc", "limit": 100,
                "encoding": "jsonParsed", "maxSupportedTransactionVersion": 1,
                "filters": {"status": "succeeded", "blockTime": {"gte": first_time + start}}}
        if token:
            opts["paginationToken"] = token
        r = rpc("getTransactionsForAddress", [mint, opts])
        pages += 1; sp += 1
        res = r.get("result") or {}
        txs = res.get("data") or []
        if not txs:
            break
        for tx in txs:
            slot, bt = tx.get("slot"), tx.get("blockTime") or 0
            if bt - first_time > MAX_DELAY_S:
                sp = PAGES_PER_SAMPLE
                break
            m = tx.get("meta") or {}
            keys = tx["transaction"]["message"]["accountKeys"]
            signers = {key_of(k) for k in keys if isinstance(k, dict) and k.get("signer")} or {key_of(keys[0])}
            def bal(side, mt):
                return {b.get("owner"): float(b["uiTokenAmount"]["uiAmount"] or 0)
                        for b in m.get(side, []) if b.get("mint") == mt}
            pre, post = bal("preTokenBalances", mint), bal("postTokenBalances", mint)
            wpre, wpost = bal("preTokenBalances", WSOL), bal("postTokenBalances", WSOL)
            idx = {key_of(k): i for i, k in enumerate(keys)}
            for owner in signers:
                if post.get(owner, 0) - pre.get(owner, 0) <= 0 or owner == dev or owner in insiders:
                    continue
                i = idx.get(owner)
                dsol = (m["postBalances"][i] - m["preBalances"][i]) / 1e9 if i is not None and m.get("postBalances") else 0
                spent = -(dsol + wpost.get(owner, 0) - wpre.get(owner, 0))
                if spent < MIN_SOL:
                    continue
                if owner not in buyers:
                    buyers[owner] = {"delay_s": bt - first_time, "sol": round(spent, 3)}
        token = res.get("paginationToken")
        if not token:
            break
    return {"mint": mint, "first_slot": first_slot, "first_time": first_time, "pages": pages,
            "insiders": sorted(insiders), "buyers": buyers}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default="data")
    ap.add_argument("--min-hits", type=int, default=3)
    a = ap.parse_args()
    cache = os.path.join(a.data, "early_buyers")
    os.makedirs(cache, exist_ok=True)
    wpath = os.path.join(a.data, "winners.jsonl")
    winners = [json.loads(l) for l in open(wpath)] if os.path.exists(wpath) else []

    done = 0
    for w in winners:
        f = os.path.join(cache, w["mint"] + ".json")
        if os.path.exists(f):
            continue
        eb = early_buyers(w["mint"], w.get("dev"))
        eb["symbol"] = w.get("symbol")
        json.dump(eb, open(f, "w"), separators=(",", ":"))
        done += 1
        print(f"{w.get('symbol')}: {len(eb['buyers'])} early buyers, {len(eb['insiders'])} launch-block wallets, {eb['pages']} pages", flush=True)

    # rank wallets across all cached winners
    hits, insider_hits = {}, {}
    for f in glob.glob(os.path.join(cache, "*.json")):
        eb = json.load(open(f))
        for wal, info in eb["buyers"].items():
            hits.setdefault(wal, []).append({"symbol": eb.get("symbol"), "mint": eb["mint"], **info})
        for wal in eb["insiders"]:
            insider_hits.setdefault(wal, []).append(eb.get("symbol"))
    seeds = []
    for wal, hs in hits.items():
        if len(hs) < a.min_hits:
            continue
        delays = [h["delay_s"] for h in hs]
        sols = [h["sol"] for h in hs if h.get("sol")]
        seeds.append({"wallet": wal, "winners": len(hs), "symbols": [h["symbol"] for h in hs],
                      "median_delay_min": round(statistics.median(delays) / 60, 1),
                      "median_sol": round(statistics.median(sols), 2) if sols else None,
                      "also_launch_block": len(insider_hits.get(wal, []))})
    seeds.sort(key=lambda s: (-s["winners"], s["median_delay_min"]))
    json.dump({"built": int(time.time()), "winners_used": len(glob.glob(os.path.join(cache, '*.json'))),
               "min_hits": a.min_hits, "seeds": seeds,
               "repeat_launch_block": sorted(((k, v) for k, v in insider_hits.items() if len(v) >= 2), key=lambda x: -len(x[1]))[:50]},
              open(os.path.join(a.data, "seed_wallets.json"), "w"), indent=1)
    print(json.dumps({"processed_now": done, "winners_cached": len(glob.glob(os.path.join(cache, '*.json'))),
                      "wallets_seen": len(hits), "seeds": len(seeds), "helius_calls": CALLS["n"]}))


if __name__ == "__main__":
    main()
