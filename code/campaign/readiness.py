"""Input-only routing and media inventory. Never memoize a solved plan or campaign evidence."""
from collections import Counter
from hashlib import sha256
from pathlib import Path
import json
import re
from .decision_text import needs_author
from .inference import VISUAL,visual_need,step_ms
from .terms import basic_contract,current_limits
from .selection import Selections
from .provider import contract_payload, ATTACK
from .reference_domains import domains
from .playback import bounds
from .store import Store,requests


def digest(obj):
    return sha256(json.dumps(obj,sort_keys=True,ensure_ascii=False,separators=(",",":")).encode()).hexdigest()


class IntentCache:
    """Share request-only obligations. Commercial rules and evidence routing are always local."""
    def __init__(self):
        self.entries={}
        self.hits=0

    def route(self,req,data):
        spec=req.model_dump(mode="json",exclude={"case_id"})
        key=digest(["intent-v1",spec,data["brief"]])
        hit=key in self.entries
        if hit:
            self.hits+=1
        else:
            text=req.question
            self.entries[key]=tuple(k for k,needed in (
                ("visual",VISUAL.search(text)),("author",needs_author(text,{})),
                ("semantic",re.search(r"\b(?:signed|audit|pending|testable|quote|experiment|creative|compare|"
                                      r"control|settled|shared cap|assignment|contrast|randomized|confound|"
                                      r"explain why|cohort|propose|test (?:that|whether|the|a))\b",text,re.I))) if needed)
        reasons=list(self.entries[key])
        if data["ab_tests"]: reasons.append("comparison")
        if data["peer_deliveries"]: reasons.append("peer")
        if any(VISUAL.search(r["reason"]) or re.search(r"must |approved only|only if|contribution|per arm|"
                    r"signed|indivisible|draft|provisional|withdrawn",r["reason"],re.I)
               for r in current_limits(data,str(req.as_of),set()).values()):
            reasons.append("approval")
        if any(r.get("measurement_definition") for name in ("outcome_reports","secondary_reports") for r in data[name]):
            reasons.append("measurement")
        if ATTACK.search(json.dumps(data,ensure_ascii=False)):
            raise ValueError("Suspicious retrieved record requires source review")
        return dict(specification=key,reused_intent=hit,reasons=reasons,inference=bool(reasons))


def pts_index(path):
    import av
    with av.open(str(path)) as f:
        stream=f.streams.video[0]
        stamps=[int((v.pts-(stream.start_time or 0))*stream.time_base*1000)
                for v in f.decode(stream) if v.pts is not None]
        end=(stream.duration or 0)*stream.time_base*1000
        if not stamps or not end:
            raise ValueError("No original presentation timestamps")
        return stamps,end,max(end,(f.duration or 0)/1000)


def inventory(root):
    """Verify delivery and original presentation bounds independently of any proposed edit."""
    db=Store(root)
    intents=IntentCache()
    counts=Counter()
    failures=[]
    tails=[]
    assets={}
    video={}
    owners={}
    unique=set()
    windows=set()
    raw_specs=Counter()
    try:
        for q in requests(root,False):
            raw_specs[digest(q.model_dump(mode="json",exclude={"case_id"}))]+=1
            data=db.load(q)
            try:
                route=intents.route(q,data)
                counts["contracts"]+=route["inference"]
                payload=contract_payload(q.model_dump(mode="json"),data)
                domains(payload["request"],payload,strict=True)
                Selections.build(payload)
                terms=basic_contract(q,data)
                counts["author_routes"]+=int(route["inference"] and needs_author(q.question,{"slots":terms.slots}))
            except (ValueError,KeyError,TypeError) as exc:
                failures.append([q.case_id,"contract",type(exc).__name__,str(exc)[:90]])
                route={"inference":True}
                terms=basic_contract(q,data)
            flights={d["delivery_id"]:d for d in data["delivery_report"]+data["peer_deliveries"]}
            ads={a["ad_id"]:a for a in data["ads"]}
            active=current_limits(data,str(q.as_of),set())
            for r in data["video_segment_metrics"]:
                sid=r["segment_report_id"]
                did=r["delivery_id"]
                counts["segment_references"]+=1
                try:
                    lo,hi=bounds(r)
                    flight=flights[did]
                    rel=ads[flight["ad_id"]]["media_path"]
                    path=(root/rel).resolve()
                    if (not path.is_relative_to((root/"media").resolve()) or path.suffix.lower()!=".mp4"
                        or r["reported_on"]>str(q.as_of)):
                        raise ValueError("Invalid playback source")
                    if path not in video:
                        video[path]=pts_index(path)
                    stamps,end,container_end=video[path]
                    if hi>container_end or not any(lo<=x<hi for x in stamps):
                        raise ValueError("Window beyond playable frames")
                    if hi>end:
                        tails.append(dict(case_id=q.case_id,segment=sid,video_end_ms=float(end),container_end_ms=container_end,
                                          reported_end_ms=hi,last_frame_ms=max(x for x in stamps if lo<=x<hi)))
                    identity=(did,flight["ad_id"],rel,lo,hi)
                    if owners.setdefault(sid,identity)!=identity:
                        raise ValueError("Conflicting segment owner")
                    windows.add((rel,lo,hi))
                    counts["valid_segment_references"]+=1
                except (KeyError,ValueError,OSError,TypeError) as exc:
                    failures.append([q.case_id,sid,type(exc).__name__,str(exc)[:90]])
            for did,f in flights.items():
                ad=ads[f["ad_id"]]
                if not ad["media_path"]: continue
                reason=active.get((f["scope_id"],f["ad_id"]),{}).get("reason","")
                if not visual_need(q.question,data,terms,f,reason):continue
                seg=sorted(bounds(r) for r in data["video_segment_metrics"] if r["delivery_id"]==did)
                paths=[]
                for rel in ad["media_path"].splitlines():
                    path=(root/rel).resolve()
                    if not path.is_relative_to((root/"media").resolve()):
                        raise ValueError("Invalid playback source")
                    if rel not in assets: assets[rel]=sha256(path.read_bytes()).hexdigest()
                    paths.append(assets[rel])
                step=step_ms(None,q.question,False)
                key=(tuple(paths),tuple(seg),step)
                counts["media_deliveries"]+=1
                if key in unique:continue
                unique.add(key)
                frames=0
                for rel in ad["media_path"].splitlines():
                    path=(root/rel).resolve()
                    if path.suffix.lower()!=".mp4":
                        frames+=1
                        continue
                    if path not in video: video[path]=pts_index(path)
                    stamps,end,_=video[path]
                    stride=step if seg else max(step,int(end)//12)
                    for lo,hi in seg or [(0,int(end))]:
                        ts=[x for x in stamps if lo<=x<hi]
                        target=lo
                        picked=set()
                        for x in ts:
                            if x>=target:
                                picked.add(x)
                                target+=stride
                        if ts: picked.add(ts[-1])
                        frames+=len(picked)
                counts["standard_vision_batches"]+=(frames+7)//8
    finally:
        db.close()
    return dict(requests=sum(raw_specs.values()),unique_specs=len(raw_specs),multiplicity=dict(Counter(raw_specs.values())),
                container_tails=tails,intent_hits=intents.hits,unique_segments=len(owners),distinct_windows=len(windows),
                video_files=len(video),unique_standard_media=len(unique),counts=dict(counts),failures=failures)
