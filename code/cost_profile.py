"""Offline aggregate input inventory. No decisions, model clients, credentials or output rows."""
import hashlib
import json
import math
from collections import Counter
from functools import lru_cache
from pathlib import Path
from PIL import Image
from campaign.media import frames
from campaign.store import Store,requests
from campaign.terms import current_limits
from campaign.inference import visual_need,step_ms,wire_schema,compress_text
from campaign.provider import INTERPRET,EXPLAIN,VISION,Contract,Answer,Inspection,compact,contract_payload,explain_payload
from campaign.runner import CODE
from pilot import DEVELOPMENT,SYNTHETIC,inputs

DATA=CODE.parent/"dataset"


def chars(prompt,payload,cls,optimized):
    if optimized:
        return (len(compact(compress_text(payload)))+len(prompt)+len(compact(wire_schema(cls)))+
                len("\nObjects with same_text_at repeat the literal at that zero-based JSON path in the input. Return JSON only, conforming to "))
    return len(compact(payload))+len(prompt)+len(compact(cls.model_json_schema()))+len("\nReturn JSON only, conforming to ")


@lru_cache(maxsize=512)
def asset(rel):
    path=(DATA/rel).resolve()
    if not path.is_relative_to((DATA/"media").resolve()):
        raise ValueError("Invalid asset")
    with path.open("rb") as f:
        return hashlib.file_digest(f,"sha256").hexdigest()


@lru_cache(maxsize=512)
def batch_sizes(paths,windows,step):
    sizes=[]
    for rel in paths:
        path=DATA/rel
        if path.suffix.lower()==".mp4":
            sizes.extend(im.size for im,_ in frames(path,[(lo,hi,None) for lo,hi in windows],step))
        else:
            with Image.open(path) as im:
                sizes.append(im.size)
    return tuple(math.ceil(min(2500,math.ceil(w/32)*math.ceil(h/32))*1.2) for w,h in sizes)


def overview(cases):
    totals=Counter()
    unique=set()
    empty=Contract()  # measure only mandatory routing independent of model output
    for req,d in cases:
        totals["requests"]+=1
        payload=contract_payload(req.model_dump(mode="json"),d)
        for optimized in (False,True):
            totals["contract_chars_"+("new" if optimized else "prior")]+=chars(INTERPRET,payload,Contract,optimized)
        limits=current_limits(d,str(req.as_of),set())
        ads={v["ad_id"]:v for v in d["ads"]}
        selected=False
        for f in d["delivery_report"]+d["peer_deliveries"]:
            paths=tuple((ads[f["ad_id"]]["media_path"] or "").splitlines())
            if not paths:
                continue
            did=f["delivery_id"]
            windows=tuple(sorted((x["segment_start_ms"],x["segment_end_ms"]) for x in
                                  d["video_segment_metrics"] if x["delivery_id"]==did))
            assigned=any(x["delivery_id"]==did for x in d["ab_tests"])
            reason=limits.get((f["scope_id"],f["ad_id"]),{}).get("reason","")
            why=visual_need(req.question,d,empty,f,reason)
            if windows or assigned:
                totals["previous_automatic_flights"]+=1
            if not why:
                continue
            selected=True
            totals[why]+=1
            # One generic cue per delivery. Actual cue, crop and inspection choices are unknown.
            step=step_ms(None,req.question,assigned)
            key=tuple(map(asset,paths)),windows,step
            sizes=batch_sizes(paths,windows,step)
            for scope in ["uncached"]+([] if key in unique else ["distinct"]):
                totals[scope+"_flights"]+=1
                totals[scope+"_frames"]+=len(sizes)
                totals[scope+"_vision_batches"]+=math.ceil(len(sizes)/8)
                totals[scope+"_image_token_estimate"]+=sum(sizes)
            unique.add(key)
        totals["automatic_vision_requests"]+=int(selected)
    return dict(totals)


def explanations(folder):
    totals=Counter()
    for file in sorted((folder/"traces").glob("*.json")):
        trace=json.loads(file.read_text(encoding="utf8"))
        p=trace["plan"]
        result={(x["scope"]["scope_id"],x["ad_variant_id"]):round(x["allocation_usd"]*100) for x in p["allocations_json"]}
        payload=explain_payload(trace,result,round(p["unallocated_budget_usd"]*100),
            [x for x in p["comparisons_json"] if x["status"]=="analyzed"],
            {r["source_id"]:r["detail"] for r in p["evidence_refs_json"]})
        totals["cases"]+=1
        totals["explain_chars"]+=chars(EXPLAIN,payload,Answer,True)
    return dict(totals)


if __name__=="__main__":
    import argparse
    parser=argparse.ArgumentParser()
    parser.add_argument("--development",type=Path)
    args=parser.parse_args()
    db=Store(DATA)
    try:
        pilot=[(q,db.load(q)) for q in requests(DATA,True) if q.case_id in DEVELOPMENT]+[inputs(k) for k in SYNTHETIC]
        assert pilot[0][0].case_id==DEVELOPMENT[0]
        report={"stage_a":overview(pilot[:1]),"pilot_combined":overview(pilot),
                "scored_inventory":overview((q,db.load(q)) for q in requests(DATA,False))}
        if args.development:
            report["offline_explanations"]=explanations(args.development)
        print(json.dumps(report,indent=2))
    finally:
        db.close()
