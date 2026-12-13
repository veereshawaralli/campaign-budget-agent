"""Two-stage pilot. Preparation, verification and review never construct a model client."""
import argparse
import hashlib
import json
from decimal import Decimal
from pathlib import Path
from collections import Counter
from campaign.inference import vision_proof
from campaign.provider import Observation
from campaign import billing
from campaign.provider import Provider,Answer
from campaign.runner import CODE,run,execute,run_lock,fingerprint,write_atomic,compact,usage_report
from campaign.store import requests
from campaign.terms import Contract
from evaluation.main import evaluate
from pilot import DEVELOPMENT,SYNTHETIC,inputs

DATA=CODE.parent/"dataset"
BASE=CODE.parent/".phase-work"/"phase4"
MODEL="gpt-5.4-mini-2026-03-17"
PRICES={"input":0.75,"cached":0.075,"output":4.50}
CONFIG=dict(provider="OpenAI",base_url="https://api.openai.com/v1",key_env="OPENAI_API_KEY",
            text_model=MODEL,vision_model=MODEL,max_completion_tokens=4096,
            max_cost_usd=2,max_calls=80,timeout_seconds=90,prices_per_million={MODEL:PRICES})


def require(condition,message):
    if not condition:
        raise ValueError(message)


def stage_ids(stage):
    if stage=="A":
        return DEVELOPMENT[:1]
    if stage=="B":
        return DEVELOPMENT[1:]+SYNTHETIC
    raise ValueError("Stage must be A or B")


def digest(content):
    return hashlib.sha256(content).hexdigest()


def read(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def stage_path(stage):
    stage_ids(stage)
    return BASE/"live"/stage/"pilot"/fingerprint(DATA,CONFIG,"live-pilot-"+stage)


def journal():
    return BASE/"live"/"pilot.jsonl"


def check_budget():
    path=journal()
    if not path.exists():
        require(not path.parent.exists() or not any(path.parent.iterdir()),"Missing live ledger")
        return []
    require(path.with_suffix(".sha256").read_text()==digest(path.read_bytes()),"Journal checksum mismatch")
    cost,count=billing.resume(path)
    require(cost<=2 and count<=80,"Cumulative budget exceeded")
    rows=billing.entries(path)
    require(len(path.read_text(encoding="utf8").splitlines())==2*count,"Unpaired usage")
    for x in rows:
        require(x["stage"] in ("A","B") and x["case_id"] in stage_ids(x["stage"]) and
                x["model"]==x["resolved_model"]==MODEL and x["input_tokens"]>0 and x["output_tokens"]>0,
                "Unexpected pilot usage")
        amount=billing.price(PRICES,x["input_tokens"],x["output_tokens"],x["cached_tokens"])
        require(amount==Decimal(str(x["cost_usd"])) and amount<=Decimal(str(x["reserved_usd"])),
                "Reconcile provider cost before retry")
    return rows


def validate_observations(media,origins):
    expected=Counter()
    for event in origins:
        proofs=event.get("vision_proofs",[])
        require(len(proofs)==event["images"]>0,"Missing provider frame proofs")
        expected.update(proofs)
    actual=Counter()
    for r in media:
        require("cue" in r and all(k in r for k in Observation.model_fields),"Missing live frame observation")
        actual[vision_proof(r,r["cue"],{k:r[k] for k in Observation.model_fields})]+=1
    require(expected==actual,"Trace and live observations differ")


def verify_live(trace,events,stage):
    cid=trace["request"]["case_id"]
    require(trace.get("execution_mode")=="live" and cid in stage_ids(stage),"Missing live provenance")
    by_id={e["call_id"]:e for e in events}
    valid={}
    for e in trace["usage"]:
        require(e==by_id.get(e["call_id"]) and e["stage"]==stage and e["case_id"]==cid
                and e["cost_usd"] is not None and e["latency_ms"]>=0,"Unverified transport")
        if not e.get("invalid_response"):
            valid.setdefault(e["task"],[]).append(e)
    for task,key,cls in (("contract","contract",Contract),("explanation","model_answer",Answer)):
        require(len(valid.get(task,[]))==1,"Missing settled "+task)
        actual=cls.model_validate_json(compact(trace[key])).model_dump_json()
        require(digest(actual.encode())==valid[task][0]["answer_sha256"],"Model response mismatch")
    for ref in trace.get("cache_hits",[]):
        origin=by_id.get(ref["origin"])
        require(origin and origin["task"]=="vision" and origin["request_hash"]==ref["key"]
                and origin.get("answer_sha256"),"Unknown observation origin")
    validate_observations(trace["media"],valid.get("vision",[])+[
        by_id[ref["origin"]] for ref in trace.get("cache_hits",[])])
    if stage=="A":
        require(valid.get("vision") or any(by_id[h["origin"]]["stage"]=="A" for h in trace.get("cache_hits",[])),
                "Stage A must use live vision")
        require(any(x.get("description") and x.get("segment") and x.get("frame_sha256")
                    for x in trace["media"]),"No delivered video observations")
        require(trace["contract"]["creative"] and trace["contract"]["propose"] and
                trace["plan"]["creative_recommendations_json"] and not trace["model_answer"]["unresolved"],
                "Incomplete semantic or visual decision")


def baseline():
    path=BASE/"offline"/"pilot"/fingerprint(DATA,{},"pilot")
    manifest=read(path/"manifest.json")
    require(manifest["inference"] is False and manifest["requests"]==10,"Run prepare for current version")
    return path


def load_trace(folder,cid):
    path=folder/"traces"/(cid+".json")
    require(path.with_suffix(".sha256").read_text()==digest(path.read_bytes()),"Trace integrity")
    tr=read(path)
    require(tr["fingerprint"]==folder.name and tr["request"]["case_id"]==cid,"Stale trace")
    return tr


def telemetry(events):
    vision=[e for e in events if e["task"]=="vision"]
    reported=[e.get("reported_image_tokens") for e in vision]
    def total(key,rows=events):
        return sum(x[key] for x in rows)
    return dict(calls=len(events),retry_calls=sum(x["attempt"]>1 for x in events),
        input_tokens=total("input_tokens"),cached_tokens=total("cached_tokens"),output_tokens=total("output_tokens"),
        latency_ms=round(total("latency_ms"),2),cost_usd=float(sum(Decimal(str(e["cost_usd"])) for e in events)),
        vision_calls=len(vision),images=total("images",vision),vision_request_input_tokens=total("input_tokens",vision),
        reported_image_tokens=sum(reported) if None not in reported else None,
        estimated_image_tokens=total("estimated_image_tokens",vision))


def rubric(tr):
    checks={"semantic":["qualification_and_cutoff","commercial_terms_and_limits","comparisons_and_requested_questions",
                        "exclusions_and_reversal_conditions"],
            "creative":[],"allocation":["optimal_feasible_or_equivalent"]}
    if tr["media"] or tr["plan"]["creative_recommendations_json"]:
        checks["creative"]=["correct_source_and_window","visible_details_and_text","mandatory_cues_and_edit"]
    if tr["request"]["case_id"] in stage_ids("A"):
        checks["semantic"]+=["pending_vs_settled_and_booking_deadline","comparison_confounds_and_switch_rule"]
    return {group:{k:None for k in labels} for group,labels in checks.items()}


def score_review(form,template):
    require(form.keys()==template.keys(),"Review categories changed")
    result={}
    for category,expected in template.items():
        labels=form[category]
        require(labels.keys()==expected.keys(),"Review criteria changed")
        require(all(type(x) is bool or x is None for x in labels.values()),"Expected true, false or null")
        done=sum(x is not None for x in labels.values())
        good=sum(x is True for x in labels.values())
        result[category]=dict(correct=good,judged=done,total=len(labels),
                              accuracy=good/done if done==len(labels) and done else None)
    return result


def review(stage,gate=False):
    folder=stage_path(stage)
    ids=stage_ids(stage)
    offline=baseline()
    events=check_budget()
    manifest=read(folder/"manifest.json")
    require(manifest["inference"] is True and manifest["fingerprint"]==folder.name and
            manifest["requests"]==len(ids),"Expected current live manifest")
    results={v["case_id"]:v for v in evaluate(folder,DATA)}
    require(set(results)==set(ids),"Wrong live coverage")
    report={}
    passed=True
    for cid in ids:
        tr=load_trace(folder,cid)
        verify_live(tr,events,stage)
        old=load_trace(offline,cid)
        require(old["execution_mode"]=="offline" and not old["usage"],"Invalid baseline")
        verdict=results[cid]
        token=digest(compact([folder.name,tr,old["plan"],verdict]).encode())
        filename=folder/(cid+".review.json")
        template=rubric(tr)
        if not filename.exists():
            write_atomic(filename,json.dumps(dict(binding=token,checks=template,evidence_notes="",reviewed_all_reasons=False),indent=2))
        form=read(filename)
        require(form["binding"]==token,"Review is stale")
        scores=score_review(form["checks"],template)
        charge=telemetry([e for e in events if e["case_id"]==cid])
        def allocations(plan):
            return {x["scope"]["scope_id"]+"/"+x["ad_variant_id"]:x["allocation_usd"] for x in plan["allocations_json"]}
        gold=verdict.get("sample",{})
        machine_ok=not verdict["errors"] and all(gold.get(k,True) for k in
            ("allocation","residual","placement_set","primary","secondary","comparison_structure","creative_count"))
        human_ok=(form["reviewed_all_reasons"] is True and isinstance(form["evidence_notes"],str)
                  and bool(form["evidence_notes"].strip()) and all(x["correct"]==x["total"] for x in scores.values()))
        passed &= machine_ok and human_ok
        report[cid]=dict(usage=charge,cache_hits=len(tr.get("cache_hits",[])),ratings=scores,
             offline_allocation=allocations(old["plan"]),live_allocation=allocations(tr["plan"]),
             allocation_changed=allocations(old["plan"])!=allocations(tr["plan"]),
             independent=verdict,machine_checks=machine_ok,human_checks=human_ok)
    out=dict(stage=stage,stage_validated=passed,cases=report,cumulative=telemetry(events))
    write_atomic(folder/"measurements.json",json.dumps(out,indent=2))
    print("Live measurements",folder/"measurements.json")
    if gate:
        require(passed,"Stage A requires successful independent checks and evidence-based human review")
    return passed


def launch(stage):
    raise ValueError("Paid stages disabled. Use gemini_pilot.py for the free-tier pilot.")


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action",choices=["prepare","A","B","review-A","review-B"])
    parser.add_argument("--authorize-paid-stage",choices=["A","B"])
    args=parser.parse_args()
    if args.action=="prepare":
        if args.authorize_paid_stage:
            parser.error("Preparation is always offline")
        folder,_=run(DATA,"pilot",{},BASE/"offline")
        results=evaluate(folder,DATA)
        require(not any(r["errors"] for r in results),"Offline baseline failed")
        print("Offline only",folder)
        return
    with run_lock(BASE):
        if args.action.startswith("review-"):
            if args.authorize_paid_stage:
                parser.error("Review is offline")
            if not review(args.action[-1]):
                raise SystemExit("Review pending or checks unsuccessful")
        else:
            if args.authorize_paid_stage!=args.action:
                parser.error("Explicit matching stage authorization is required")
            launch(args.action)


if __name__=="__main__":
    main()
