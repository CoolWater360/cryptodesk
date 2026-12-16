#!/usr/bin/env python3
"""Build ls_dashboard/data.json: today's screen, research notes, paper book scorecard, k4rl's book."""
import json, os, time


def load(p, default=None):
    return json.load(open(p)) if os.path.exists(p) else default


def main(root="."):
    scr = load(f"{root}/data/ls/latest.json", {})
    notes = load(f"{root}/data/ls/notes/latest.json", {})
    book = [json.loads(l) for l in open(f"{root}/data/ls/book.jsonl")] if os.path.exists(f"{root}/data/ls/book.jsonl") else []
    k4 = load(f"{root}/data/k4rl/latest.json", {})
    bt = load(f"{root}/ls/backtest/results_latest.json", {})
    ch = [json.loads(l) for l in open(f"{root}/data/k4rl/changes.jsonl")] if os.path.exists(f"{root}/data/k4rl/changes.jsonl") else []

    def stats(rows):
        closed = [b for b in rows if b["status"] != "open"]
        rs = [b["r"] for b in closed]
        return {"closed": len(closed), "open": len(rows) - len(closed),
                "win_rate": round(sum(r > 0 for r in rs) / len(rs), 2) if rs else None,
                "avg_r": round(sum(rs) / len(rs), 2) if rs else None, "total_r": round(sum(rs), 1) if rs else 0,
                "open_r": round(sum(b.get("r_open", 0) for b in rows if b["status"] == "open"), 1)}

    card = {side: stats([b for b in book if b["side"] == side]) for side in ("long", "short", "pair")}
    card["all"] = stats(book)

    # k4rl vs today's screen
    pos = (k4.get("positions") or {})
    ours = {p["coin"]: "short" for p in scr.get("shorts", [])} | {p["coin"]: "long" for p in scr.get("longs", [])}
    overlap = [{"coin": c, "ours": s, "his": pos[c]["side"]} for c, s in ours.items() if c in pos]

    out = {"built": int(time.time()), "screen": scr, "notes": notes, "scorecard": card, "backtest": bt,
           "book_recent": sorted(book, key=lambda b: -b["ts"])[:40],
           "k4rl": {"ts": k4.get("ts"), "address": k4.get("address"), "equity": k4.get("equity"),
                    "positions": sorted(pos.values(), key=lambda p: -p["value"]),
                    "summary_30d": k4.get("summary_30d"), "changes": ch[-40:][::-1], "overlap": overlap}}
    os.makedirs(f"{root}/ls_dashboard", exist_ok=True)
    json.dump(out, open(f"{root}/ls_dashboard/data.json", "w"), separators=(",", ":"))
    me = load(f"{root}/data/me/latest.json")
    if me:   # kept out of data.json and out of git: the repo is public
        json.dump(me, open(f"{root}/ls_dashboard/me.json", "w"), separators=(",", ":"))
    print(f"ls data.json: {len(scr.get('coins', []))} coins, {len(book)} book entries, {len(pos)} k4rl positions")


if __name__ == "__main__":
    main()
