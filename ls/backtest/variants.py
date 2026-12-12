import json, statistics, time, sys
import backtest as B
B.SCREENS = {d: s for d in B.days if d >= B.start - 1 and (s := B.screen(d))}
SPLIT = int(time.mktime(time.strptime("2025-01-01", "%Y-%m-%d")) // 86400)

def run_custom(side_rules, stop_atr=2.0, tgt=2.0, max_d=14):
    B.STOP_ATR, B.TGT_R, B.MAX_D = stop_atr, tgt, max_d
    def picker(sc, side, rng):
        rule = side_rules.get((sc["regime"], side))
        if rule is None: return []
        key, rev = rule            # rank alts by score key; rev=True takes the highest
        return sorted(sc["alts"], key=lambda r: r[key], reverse=rev)[:5]
    tr = B.run(picker, use_regime=False)
    for t in tr:
        t["mult"] = 1.0
    B.STOP_ATR, B.TGT_R, B.MAX_D = 2.0, 2.0, 14
    return tr

def summ(tr):
    a = [t for t in tr if t["day"] < SPLIT]; b = [t for t in tr if t["day"] >= SPLIT]
    f = lambda x: f"n={len(x):4} avgR={statistics.mean(t['r'] for t in x):+.3f}" if x else "n=0"
    return f"TRAIN 23-24 {f(a)} | TEST 25-26 {f(b)}"

S, L = "S", "L"
print("--- risk-off shorts: weakest (desk) vs strongest (catch-down) vs random")
print("short weakest   ", summ(run_custom({("risk-off","short"):(S,True)})))
print("short strongest ", summ(run_custom({("risk-off","short"):(L,True)})))
import random
def rnd_runs(regime, side, n=50):
    out=[]
    for i in range(n):
        def picker(sc, sd, rng, regime=regime, side=side):
            return rng.sample(sc["alts"],5) if (sc["regime"],sd)==(regime,side) else []
        tr=B.run(picker,use_regime=False,seed=i); out+=tr
    return out
print("short random    ", summ(rnd_runs("risk-off","short")))
print("--- mixed regime shorts")
print("short weakest   ", summ(run_custom({("mixed","short"):(S,True)})))
print("short strongest ", summ(run_custom({("mixed","short"):(L,True)})))
print("--- risk-on longs")
print("long strongest  ", summ(run_custom({("risk-on","long"):(L,True)})))
print("long random     ", summ(rnd_runs("risk-on","long")))
print("--- exits for desk shorts (risk-off + mixed, weakest), stop x ATR / target R / max days")
for st in (1.5, 2.0, 3.0):
    for tg in (1.0, 1.5, 2.0, 3.0):
        print(f"stop {st} tgt {tg}:", summ(run_custom({("risk-off","short"):(S,True),("mixed","short"):(S,True)}, st, tg)))
