import sys, time, json, sqlite3, tracemalloc, os
from pathlib import Path
from collections import Counter
from tempfile import TemporaryDirectory
src, dest = sys.argv[1:3]
sys.path.insert(0,str(Path(src).resolve()))
from campaign.runner import run
from campaign import provider, media
from evaluation.main import evaluate
from campaign.store import Store
root=Path('dataset')
stats=Counter()
def watch(statement):
    if statement.startswith("SELECT"):stats["selects"]+=1
old=sqlite3.connect
def connect(*a,**kw):
    db=old(*a,**kw)
    db.set_trace_callback(watch)
    return db
sqlite3.connect=connect
import av
op=av.open
def opened(*args,**kwargs):
    stats["video_opens"]+=1
    return op(*args,**kwargs)
av.open=opened
tracemalloc.start()
start=time.perf_counter()
folder,_=run(root,"development",{},Path(dest))
middle=time.perf_counter()
results=evaluate(folder,root)
end=time.perf_counter()
stats.update(decision_s=round(middle-start,3),audit_s=round(end-middle,3),wall=round(end-start,3),
             peak_python_MiB=round(tracemalloc.get_traced_memory()[1]/2**20,3))
tracemalloc.stop()
def size(t):
    return len(json.dumps(t,ensure_ascii=False))
for f in sorted((folder/'traces').glob('*.json')):
    t=json.loads(f.read_text(encoding='utf8')); data=t["evidence"];p=t["plan"]
    if hasattr(provider,'contract_payload'):
        a=provider.contract_payload(t["request"],data)
        b=provider.explain_payload(t,{(r["scope"]["scope_id"],r["ad_variant_id"]):round(r["allocation_usd"]*100) for r in p["allocations_json"]},round(p["unallocated_budget_usd"]*100),[c for c in p["comparisons_json"] if c["status"]=="analyzed"],{v["source_id"]:v["detail"] for v in p["evidence_refs_json"]})
        encode=lambda v:len(json.dumps(v,ensure_ascii=False,separators=(",",":")))
    else:
        a={k:v for k,v in data.items() if k!="calls"}
        a["ad_limits"]=[r for r in data["ad_limits"] if r["effective_on"]<=t["request"]["as_of"]]
        a["request"]=t["request"]
        b={k:v for k,v in t.items() if k not in ("usage","review","evidence","plan","fingerprint")}
        b.update(selected=[dict(scope=v["scope"]["scope_id"],ad=v["ad_variant_id"],usd=v["allocation_usd"]) for v in p["allocations_json"]],
                 unallocated=p['unallocated_budget_usd'],comparisons=[c for c in p["comparisons_json"] if c["status"]=="analyzed"],
                 verified={v["source_id"]:v["detail"] for v in p["evidence_refs_json"]},
                 context={k:v for k,v in data.items() if k in ("ads","peer_deliveries","peer_scopes","ab_tests","case_scopes","delivery_report","video_segment_metrics")},
                 funnel=[r for r in data["outcome_reports"] if r["stage"]=="funnel"],
                 peer_outcomes=[r for r in data["outcome_reports"] if any(r["delivery_id"]==v["delivery_id"] for v in data["peer_deliveries"])])
        encode=size
    stats["text_chars"]+=encode(a)+encode(b)+len(provider.INTERPRET)+len(provider.EXPLAIN)+sum(encode(cls.model_json_schema()) for cls in (provider.Contract,provider.Answer))
    stats["trace_bytes"]+=f.stat().st_size
stats["ids"]=sorted(r["case_id"] for r in results)
stats["hash"]=json.loads((folder/'manifest.json').read_text())['output_sha256']
stats["verdicts"]=dict(Counter(r['verdict'] for r in results))
Path(dest,"bench.json").write_text(json.dumps(stats,indent=2))
print(stats)
