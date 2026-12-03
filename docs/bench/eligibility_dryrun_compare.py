import json, sys, collections
sp=sys.argv[1]
old={j["id"]:j for j in map(json.loads,open(f"{sp}/old.jsonl",encoding="utf-8"))}
new={j["id"]:j for j in map(json.loads,open(f"{sp}/new.jsonl",encoding="utf-8"))}
mism=[j for j in old.values() if j["got"][:2]!=j["stored"][:2]]
print("jobs",len(old),"canonical",sum(j["canonical"] for j in old.values()))
print("reconstruction mismatches (old code vs stored scope+countries):",len(mism))
for j in mism[:5]: print("  ",j["stored"],j["got"],j["location"][:80])
bad={j["id"] for j in mism}
ch=[(old[i],new[i]) for i in old if i not in bad and old[i]["got"][:2]!=new[i]["got"][:2]]
print("not reconstructible, excluded:",len(bad),collections.Counter(j["stored"][2] .split(":")[1] if ":" in j["stored"][2] else j["stored"][2] for j in mism).most_common(4))
print("scope/countries change:",len(ch),"canonical:",sum(o["canonical"] for o,_ in ch))
t=collections.Counter((o["india"],n["india"]) for o,n in ch if o["india"]!=n["india"])
print("India eligibility transitions (all non-expired):",dict(t))
tc=collections.Counter((o["india"],n["india"]) for o,n in ch if o["india"]!=n["india"] and o["canonical"])
print("India eligibility transitions (canonical):",dict(tc))
rules=collections.Counter((o["got"][2].split(":")[0]+":"+o["got"][2].split(":")[-1], n["got"][2].split(":")[0]+":"+n["got"][2].split(":")[-1]) for o,n in ch)
print("rule transitions:"); [print("  ",k,v) for k,v in rules.most_common(30)]
def show(sel,name,k=10):
    print(f"\n== {name}: {len(sel)}")
    for o,n in sel[:k]:
        print(f"- {o['company'][:28]} | {o['title'][:70]} | loc={o['location'][:70]!r}\n    {o['got'][0]} {o['got'][1][:6]} {o['got'][2]}  ->  {n['got'][0]} {n['got'][1][:6]} {n['got'][2]}")
lose=[(o,n) for o,n in ch if o["india"]=="eligible" and n["india"]!="eligible"]
gain=[(o,n) for o,n in ch if o["india"]!="eligible" and n["india"]=="eligible"]
other=[(o,n) for o,n in ch if o["india"]==n["india"]]
other2=[(o,n) for o,n in ch if o["india"]!=n["india"] and (o,n) not in lose and (o,n) not in gain]
import random; random.seed(0)
for name,sel in [("LOSE India-eligible",lose),("GAIN India-eligible",gain),("other India change (ineligible<->unknown)",other2),("no India change",other)]:
    s=sel[:]; random.shuffle(s); show(s,name)
