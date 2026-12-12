import json, os, time, urllib.request, urllib.error
os.chdir(os.path.dirname(os.path.abspath(__file__)))
os.makedirs("candles", exist_ok=True)
REFRESH = True   # re-download every coin so the latest days are included
INFO="https://api.hyperliquid.xyz/info"
def post(b):
    for i in range(6):
        try:
            r=urllib.request.Request(INFO,data=json.dumps(b).encode(),headers={'content-type':'application/json'})
            return json.loads(urllib.request.urlopen(r,timeout=60).read())
        except urllib.error.HTTPError as e:
            if e.code==429: time.sleep(10*(i+1)); continue
            return None
        except Exception: time.sleep(3)
    return None
meta,ctx=post({"type":"metaAndAssetCtxs"})
coins=[(m['name'],bool(m.get('isDelisted'))) for m in meta['universe']]
json.dump(coins,open('universe.json','w'))
start=int(time.mktime((2023,1,1,0,0,0,0,0,0))*1000)
got=0; empty=[]
for name,dl in coins:
    f=f"candles/{name}.json"
    if os.path.exists(f) and not REFRESH: got+=1; continue
    c=post({"type":"candleSnapshot","req":{"coin":name,"interval":"1d","startTime":start,"endTime":int(time.time()*1000)}}) or []
    json.dump([[x['t']//1000,float(x['o']),float(x['h']),float(x['l']),float(x['c']),float(x['v'])] for x in c],open(f,'w'))
    if not c: empty.append(name)
    got+=1; time.sleep(1.5)
print(len(coins),'perps,',sum(d for _,d in coins),'delisted; fetched',got,'; empty',len(empty),empty[:15])
