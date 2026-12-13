"""Recompute every decision from source data and captured semantic and vision observations."""
from pathlib import Path
import argparse
import hashlib
import json
from campaign import runner
from campaign.agent import decide
from campaign.directive import Directive
from campaign.efficient import Efficient,route_request
from campaign.readiness import IntentCache,digest
from campaign.provider import Inspection,Observation
from campaign.addendum import supplement
from campaign.store import Store,requests
from evaluation.audit import Auditor
from production import require,sha,verify_csv
from live_pilot import validate_observations


class Captured(Efficient):
    """Replay the tool results, never the allocation, rationale, metrics or final verdict."""
    def __init__(self,trace):
        self.t=trace
        self.pos=0
        self.text=[]
        records={x["call_id"]:x for x in trace.get("reused_origins",[])+trace["usage"]}
        events=[x for x in trace["usage"] if x["state"]=="complete"]
        for h in trace.get("cache_hits",[]):
            event=records[h["origin"]]
            require(event["request_hash"]==h["key"] and event["task"]==h["task"],"Invalid cache mapping")
            events.append(event)
        require(all(x["state"]=="complete" and x["cost_usd"]==0 and x["input_tokens"]>0
                    and x["output_tokens"]>0 for x in events),"Missing origin record")
        validate_observations(trace["media"],[x for x in events if x["task"]=="vision"])
        briefs=[x for x in events if x["task"]=="brief"]
        answer=Directive.model_validate(trace["directive"])
        require(len(briefs)==1 and hashlib.sha256(answer.model_dump_json().encode()).hexdigest()==
                briefs[0]["answer_sha256"],"Unverified directive")

    def transcribe(self,images):
        require(len(images)==len(self.text),"Changed OCR frame count")
        return self.text

    def ask(self,task,prompt,payload,cls,trace,images=(),batch=(),*,check=None):
        if task=="brief":
            require(self.pos==len(self.t["media"]) and digest(payload)==self.t["semantic_binding"]["sha256"] and
                    trace["semantic_binding"]==self.t["semantic_binding"],"Changed interpretation evidence")
            return check(Directive.model_validate(self.t["directive"]))
        require(task=="vision","Unsupported replay task")
        items=[]
        self.text=[]
        for meta,_ in batch:
            frame=self.t["media"][self.pos]
            self.pos+=1
            require(all(frame[k]==v for k,v in meta.items()) and frame["cue"]==payload["cue"],"Changed original media")
            items.append(Observation(**{k:frame[k] for k in Observation.model_fields}))
            self.text.append(frame["ocr"])
        return Inspection(observations=items)


def replay(root,traces,target,expected_hash,*,offline=False):
    db=Store(root)
    auditor=Auditor(root)
    cache=IntentCache()
    qs=requests(root,False)
    expected={q.case_id:q for q in qs}
    require(len(expected)==len(qs)==500 and {x.stem for x in traces.glob("*.json")}==expected.keys(),"Trace coverage")
    plans=[]
    try:
        for q in qs:
            file=traces/(q.case_id+".json")
            require(file.with_suffix(".sha256").read_text(encoding="utf8")==sha(file),"Trace checksum")
            t=json.loads(file.read_bytes())
            data=db.load(q)
            route=route_request(cache,q,data)
            require(t["execution_mode"]==("offline-feasibility" if offline else "production-hybrid") and
                    t["request"]==q.model_dump(mode="json") and t["route"]==route and t["evidence"]==data,
                    "Stale input or execution mode")
            use=not offline and route["inference"]
            _,new=decide(db,q,Captured(t) if use else None)
            if use:
                new=supplement(new)
            for k in ("contract","candidates","media","plan"):
                require(runner.compact(new[k])==runner.compact(t[k]),"Replay differs for "+q.case_id+" "+k)
            require(auditor.check(t,new["plan"])["verdict"]!="FAIL","Verification failure "+q.case_id)
            plans.append(new["plan"])
    finally:
        db.close()
    require(not target.exists(),"Choose an unused output location")
    tmp=target.with_suffix(".pending")
    runner.write_csv(tmp,plans)
    verify_csv(tmp,root/"output.csv",expected)
    require(sha(tmp)==expected_hash,"CSV mismatch")
    tmp.rename(target)
    print("Reproduced",len(plans),"rows",expected_hash)


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--dataset",type=Path,default=runner.CODE.parent/"dataset")
    parser.add_argument("--output",type=Path,default=runner.CODE.parent/"output.csv")
    args=parser.parse_args()
    folder=runner.CODE/"evaluation"
    record=json.loads((folder/"manifest.json").read_bytes())
    require(record["mode"]=="production-hybrid" and record["verified_csv"],"Live trace pack required")
    require(not args.output.resolve().is_relative_to(args.dataset.resolve()),"Protected input folder")
    replay(args.dataset,folder/"traces",args.output,record["output_sha256"])
