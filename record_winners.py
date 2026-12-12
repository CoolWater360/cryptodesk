#!/usr/bin/env python3
"""Append to data/winners.jsonl every Solana token that is at most 7 days old
and already worth $1M or more, from Jupiter's trending / traded / organic lists.
A token is recorded once, with its stats when first caught."""
import calendar, json, os, time, urllib.request

MIN_MCAP, MAX_MCAP, MAX_AGE_D, MIN_AGE_H = 1e6, 5e8, 7, 2
H = {"User-Agent": "Mozilla/5.0"}


def main(path="data/winners.jsonl"):
    known = {json.loads(l)["mint"] for l in open(path)} if os.path.exists(path) else set()
    now, new = time.time(), []
    for cat in ("toptrending", "toptraded", "toporganicscore"):
        for iv in ("5m", "1h", "6h", "24h"):
            try:
                d = json.loads(urllib.request.urlopen(urllib.request.Request(
                    f"https://lite-api.jup.ag/tokens/v2/{cat}/{iv}?limit=100", headers=H), timeout=20).read())
            except Exception:
                continue
            for t in d:
                fp = (t.get("firstPool") or {}).get("createdAt") or t.get("createdAt")
                if not fp or t["id"] in known:
                    continue
                launch = calendar.timegm(time.strptime(fp[:19], "%Y-%m-%dT%H:%M:%S"))
                age_h = (now - launch) / 3600
                mc = t.get("mcap") or 0
                if MIN_AGE_H <= age_h <= MAX_AGE_D * 24 and MIN_MCAP <= mc < MAX_MCAP:
                    known.add(t["id"])
                    new.append({"mint": t["id"], "symbol": t.get("symbol"), "launch": launch,
                                "caught_at": int(now), "age_h": round(age_h, 1), "mcap": round(mc),
                                "liq": round(t.get("liquidity") or 0), "organic": round(t.get("organicScore") or 0),
                                "holders": t.get("holderCount"), "dev": t.get("dev")})
            time.sleep(0.3)
    with open(path, "a") as f:
        for w in new:
            f.write(json.dumps(w, ensure_ascii=False) + "\n")
    print(json.dumps({"new_winners": len(new), "total_winners": len(known),
                      "symbols": [w["symbol"] for w in new]}, ensure_ascii=False))


if __name__ == "__main__":
    main()
