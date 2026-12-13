"""Isolated scored-input runs. No submission or publication. Offline is the default."""
import argparse
import csv
import hashlib
import json
import re
import time
from collections import Counter
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace

import gemini_pilot as pilot
from campaign import runner
from campaign.agent import decide
from campaign.gemini import client_for_free_project
from campaign.efficient import Efficient,Forecast,route_request
from campaign.gemini_validation import ValidationStop
from evaluation.coverage import groups
from campaign.gemini_quota import Ledger,QuotaStop
from campaign.readiness import IntentCache,inventory
from campaign.addendum import supplement
from campaign.schema import Plan
from campaign.store import Store,requests
from evaluation.audit import Auditor
from evaluation.sample import load_csv
from live_pilot import validate_observations

WORK=runner.CODE.parent/".phase-work"/"optimized"
ROOT=pilot.DATA


def require(ok,msg):
    if not ok:
        raise ValueError(msg)


def sha(file):
    return hashlib.sha256(file.read_bytes()).hexdigest()


def save(file,value):
    runner.write_atomic(file,runner.compact(value)+"\n")


def verify_csv(file,template,expected):
    require(file.read_bytes().split(b"\n",1)[0]==template.read_bytes().splitlines()[0],"Header mismatch")
    require(b"\r" not in file.read_bytes(),"Non LF CSV")
    with file.open(encoding="utf8",newline="") as stream:
        reader=csv.reader(stream,strict=True)
        require(next(reader)==runner.HEADER,"CSV columns")
        seen=set()
        for raw in reader:
            require(len(raw)==len(runner.HEADER),"Row width")
            row=dict(zip(runner.HEADER,raw))
            cid=row["case_id"]
            require(cid in expected and cid not in seen,"Duplicate or foreign case")
            seen.add(cid)
            for field,value in row.items():
                if field.endswith("_json"):
                    obj=json.loads(value)
                    require(isinstance(obj,list) and all(isinstance(i,dict) for i in obj) and
                            runner.compact(obj)==value,"Noncanonical JSON array")
                    row[field]=obj
            row["unallocated_budget_usd"]=float(row["unallocated_budget_usd"])
            Plan.model_validate(row).validate_budget(expected[cid])
    require(seen==expected.keys(),"Missing scored records")
    return load_csv(file)


def checkpoint(file,req,stamp,mode,ledger=None):
    require(file.with_suffix(".sha256").read_text(encoding="utf8")==sha(file),"Checkpoint digest")
    t=json.loads(file.read_bytes())
    require(t["request"]==req.model_dump(mode="json") and t["fingerprint"]==stamp and
            t["execution_mode"]==mode,"Stale checkpoint")
    Plan.model_validate(t["plan"]).validate_budget(req)
    if ledger is None:
        require(not t["usage"] and not t.get("cache_hits"),"Invalid offline provenance")
    else:
        events={v["call_id"]:v for v in ledger.events()}
        origins=[]
        for row in t["usage"]:
            require(events.get(row["call_id"])==row and row["case_id"]==req.case_id,"Invalid usage")
            if row["state"]=="complete": origins.append(row)
        for hit in t.get("cache_hits",[]):
            item=events[hit["origin"]]
            require(item["request_hash"]==hit["key"] and item["task"]==hit["task"],"Stale cached response")
            origins.append(item)
        require(t.get("reused_origins",[])==[e for k,e in events.items() if k in {
            h["origin"] for h in t.get("cache_hits",[])}],"Missing origin records")
        for item in origins:
            cached=ledger.cached(item["request_hash"])
            require(cached and cached[1]==item and item["state"]=="complete" and
                    item["provider"]==ledger.cfg["provider"] and item["model"]==ledger.cfg["primary"] and
                    item["cost_usd"]==0 and item["input_tokens"]>0 and item["output_tokens"]>0 and
                    (item["case_id"]==req.case_id or item["task"] in ("vision","brief")),"Foreign response")
        require(sum(x["task"]=="brief" for x in origins)==int(t["route"]["inference"]),"Contract provenance")
        if t["route"]["inference"]:
            from campaign.directive import Directive
            raw=next(x for x in origins if x["task"]=="brief")
            require(Directive.model_validate_json(ledger.cached(raw["request_hash"])[0]).model_dump()==t["directive"]
                    and all(x["task"] in ("brief","vision") for x in origins),"Directive provenance")
            validate_observations(t["media"],[o for o in origins if o["task"]=="vision"])
        else:
            require(not origins and not t["usage"] and "model_answer" not in t,"Unexpected model activity")
    return t


def report(dest,mode,ledger,results,elapsed,restored,coverage,origins=()):
    events=[] if ledger is None else [v for v in ledger.events() if v.get("purpose")=="production"]
    total={key:sum(e.get(key,0) for e in events) for key in ("input_tokens","output_tokens","total_tokens","latency_ms")}
    total.update(mode=mode,attempts=len(events),unknown_usage=sum("total_tokens" not in v for v in events),
                 tasks=dict(Counter(e["task"] for e in events)),states=dict(Counter(e["state"] for e in events)),
                 provider_cost_usd=sum(e.get("cost_usd") or 0 for e in events))
    ids={x["call_id"] for x in events}
    reused={x["call_id"]:x for x in origins if x["call_id"] not in ids}
    total.update(provider="Gemini Developer API" if ledger else "none",request_count=coverage["plans"],
                 models={},reused_prior_calls=len(reused),
                 prior_origin_tokens=sum(x["total_tokens"] for x in reused.values()),
                 cache_applications=len(origins),unknown_cost_events=sum(e.get("cost_usd") is None for e in events))
    for m in sorted({e["model"] for e in events}):
        rows=[e for e in events if e["model"]==m]
        total["models"][m]=dict(calls=len(rows),input_tokens=sum(e.get("input_tokens",0) for e in rows),
            output_tokens=sum(e.get("output_tokens",0) for e in rows),total_tokens=sum(e.get("total_tokens",0) for e in rows),
            cost_usd=sum(e.get("cost_usd") or 0 for e in rows))
    for k in ("input_tokens","output_tokens","total_tokens","provider_cost_usd"):
        total[k+"_per_request"]=total[k]/coverage["plans"] if coverage["plans"] else None
    stats=dict(Counter(v["verdict"] for v in results))
    save(dest/"review_groups.json",groups(results))
    lines=["# Independent scored-input audit","",mode,"",str(stats)]
    for v in results:
        lines.extend(["",f"## {v['case_id']} · {v['verdict']}","",", ".join(v["steps"]),
                      " | ".join(v["errors"]+v["review"]) or "Audited checks cleared"])
    runner.write_atomic(dest/"evaluation.md","\n".join(lines)+"\n")
    save(dest/"verdicts.json",results)
    save(dest/"usage.json",total)
    lines=["# Execution usage","",mode,"","Production journal totals across restarts. Reused responses count only at origin.",
           "No model inference in offline mode. Live zero cost requires an unbilled project.","",
           *[f"- {key} = {val}" for key,val in total.items()]]
    runner.write_atomic(dest/"usage_report.md","\n".join(lines)+"\n")
    summary=dict(mode=mode,elapsed_s=round(elapsed,3),restored=restored,verdicts=stats,**coverage)
    save(dest/"summary.json",summary)
    save(dest/f"attempt_{time.time_ns()}.json",dict(summary=summary,usage=total))
    print(dest,summary,flush=True)


def global_stop(exc):
    if isinstance(exc,ValidationStop):
        return False
    if isinstance(exc,QuotaStop):
        return str(exc) not in {"Terminal invalid response","Request attempt limit reached",
                                "Different correction already attempted","Invalid correction origin"}
    return isinstance(exc,OSError) and not isinstance(exc,FileNotFoundError)


def failure_record(exc):
    detail={"type":type(exc).__name__}
    if isinstance(exc,ValidationStop):
        detail["validation"]=exc.detail
    elif isinstance(exc,QuotaStop):
        detail["reason"]=pilot.local_diagnostic(exc)
    else:
        detail["source"]=pilot.local_diagnostic(exc)
    return detail


def execute(ledger=None,model=None,*,forecast=None):
    start=time.monotonic()
    mode="offline-feasibility" if ledger is None else "production-hybrid"
    require((ledger is None)==(model is None),"Provider mismatch")
    stamp=runner.fingerprint(ROOT,{} if ledger is None else ledger.cfg,mode)
    folder=WORK/mode/stamp
    traces=folder/"traces"
    traces.mkdir(parents=True,exist_ok=True)
    qs=requests(ROOT,False)
    require(len(qs)==500 and all(re.fullmatch(r"case_\d+",q.case_id) for q in qs),"Scored input coverage")
    expected={q.case_id:q for q in qs}
    audit=Auditor(ROOT)
    db=Store(ROOT)
    intents=IntentCache()
    results=[]
    plans=[]
    restored=0
    errors={}
    reused=[]
    halt=None
    try:
        for seq,req in enumerate(qs,1):
            if seq==1 or seq%25==0:
                elapsed=time.monotonic()-start
                eta=round(elapsed*(len(qs)-seq+1)/(seq-1),1) if seq>1 else None
                print("Processed",seq-1,"of",len(qs),"queued",len(errors),"ETA seconds",eta,
                      "session attempts left",getattr(ledger,"session_left",0),flush=True)
            cid=req.case_id
            path=traces/(cid+".json")
            try:
                data=db.load(req)
                route=route_request(intents,req,data)
                if forecast and not path.is_file():
                    forecast.add(req,data,ROOT,route)
                if path.is_file():
                    tr=checkpoint(path,req,stamp,mode,ledger)
                    require(tr["evidence"]==data and tr["route"]==route,"Evidence or route changed")
                    if forecast:
                        forecast.restore(tr["forecast_raw"])
                    restored+=1
                else:
                    provider=model if route["inference"] else None
                    # Freeze exactly one retrieved case for routing, solver and trace.
                    source=SimpleNamespace(root=ROOT,load=lambda r:data)
                    _,tr=decide(source,req,provider)
                    if provider is not None:
                        tr=supplement(tr)
                        origin_ids={h["origin"] for h in tr.get("cache_hits",[])}
                        tr["reused_origins"]=[e for e in ledger.events() if e["call_id"] in origin_ids]
                    tr.update(execution_mode=mode,fingerprint=stamp,route=route)
                    if provider is None:
                        tr["review"].append("Deterministic path. Check client interpretation and required visual evidence.")
                    if forecast:
                        tr["forecast_raw"]=forecast.last
                    content=runner.compact(tr)+"\n"
                    runner.write_atomic(path.with_suffix(".sha256"),hashlib.sha256(content.encode()).hexdigest())
                    runner.write_atomic(path,content)
                    checkpoint(path,req,stamp,mode,ledger)
                if ledger and tr.get("cache_hits"):
                    by_id={x["call_id"]:x for x in ledger.events()}
                    reused.extend(by_id[h["origin"]] for h in tr["cache_hits"])
                verdict=audit.check(tr,tr["plan"])
                results.append(verdict)
                plans.append(tr["plan"])
                if verdict["verdict"]=="FAIL":
                    errors[cid]={"type":"independent verification","reasons":verdict["errors"]}
                    save(folder/"recovery_queue.json",errors)
            except (ValueError,KeyError,TypeError,IndexError,AttributeError,StopIteration,ArithmeticError,OSError,QuotaStop) as exc:
                errors[cid]=failure_record(exc)
                save(folder/"recovery_queue.json",errors)
                results.append(dict(case_id=cid,verdict="FAIL",errors=[errors[cid]["type"]+" during validation"],
                                    steps=["execution"],review=[]))
                if global_stop(exc):
                    halt=exc
                    break
    finally:
        db.close()
        save(folder/"execution_errors.json",errors)
        save(folder/"recovery_queue.json",errors)
        save(folder/f"queue_{time.time_ns()}.json",errors)
        if forecast:
            save(folder/"forecast.json",forecast.summary())
            print("Forecast",forecast.summary(),flush=True)
        report(folder,mode,ledger,results,time.monotonic()-start,restored,dict(plans=len(plans),intent_hits=intents.hits),reused)
    if halt:
        raise halt
    require(len(plans)==len(qs) and not errors,"Incomplete run")
    # No writes to output.csv, even during live operation.
    file=folder/("offline_only.csv" if ledger is None else "candidate.csv")
    runner.write_csv(file,plans)
    rows=verify_csv(file,ROOT/"output.csv",expected)
    require(all(rows[p["case_id"]]==p for p in plans),"CSV trace round trip")
    coverage=dict(funded=sum(bool(p["allocations_json"]) for p in plans),
                  creative=sum(bool(p["creative_recommendations_json"]) for p in plans),
                  analyzed=sum(any(v["status"]=="analyzed" for v in p["comparisons_json"]) for p in plans),
                  proposed=sum(any(v["status"]=="proposed" for v in p["comparisons_json"]) for p in plans))
    manifest=dict(fingerprint=stamp,requests=len(qs),mode=mode,restored=restored,coverage=coverage,
         output_sha256=sha(file),file=file.name,elapsed_s=round(time.monotonic()-start,3),
         inference=ledger is not None,verified_csv=True,submission=False)
    save(folder/"manifest.json",manifest)
    save(folder/f"verified_{time.time_ns()}.json",manifest)
    print("CSV and trace coverage verified",len(rows),file.name,coverage,manifest["elapsed_s"],flush=True)
    return folder,results


def main():
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument("action",nargs="?",choices=["inventory","offline","live"],default="offline")
    cli.add_argument("--enable-free-inference",action="store_true")
    cli.add_argument("--confirm-unbilled-free-project",action="store_true")
    cli.add_argument("--max-new-attempts",type=int)
    cli.add_argument("--production-ceiling",type=int,default=400)
    cli.add_argument("--correct-invalid",action="store_true")
    args=cli.parse_args()
    WORK.mkdir(parents=True,exist_ok=True)
    if args.action!="live" and any((args.enable_free_inference,args.confirm_unbilled_free_project,
                                    args.max_new_attempts is not None,args.correct_invalid)):
        cli.error("Offline action cannot receive inference switches")
    with runner.run_lock(WORK),ExitStack() as stack:
        if args.action=="inventory":
            data=inventory(ROOT)
            save(WORK/"media_inventory.json",data)
            print(data)
            return
        if args.action=="offline":
            journal=pilot.BASE/"quota.sqlite"
            ledger=Ledger.read_only(journal,pilot.read(pilot.CONFIG))
            stack.callback(ledger.close)
            _,results=execute(forecast=Forecast(ledger))
        else:
            if not (args.enable_free_inference and args.confirm_unbilled_free_project and
                    args.max_new_attempts and 1<=args.max_new_attempts<=450):
                cli.error("Unbilled confirmation, free inference and explicit attempt ceiling required")
            cfg=pilot.read(pilot.CONFIG)
            stack.enter_context(runner.run_lock(pilot.BASE))
            journal=pilot.BASE/"quota.sqlite"
            require(journal.is_file(),"Missing shared quota journal")
            ids={q.case_id for q in requests(ROOT,False)}
            require(len(ids)==500 and not ids.intersection(q.case_id for q in requests(ROOT,True)),"Unsafe scored manifest")
            ledger=Ledger(journal,cfg)
            stack.callback(ledger.close)
            ledger.scored_ids=frozenset(ids)
            ledger.production_ceiling=args.production_ceiling
            require(1<=ledger.production_ceiling<=450,"Invalid production ceiling")
            spent=sum(x.get("purpose")=="production" for x in ledger.events())
            ledger.session_left=min(args.max_new_attempts,max(0,ledger.production_ceiling-spent))
            require(ledger.session_left>0,"Cumulative production ceiling")
            with pilot.process_key():
                client=client_for_free_project(cfg,confirmed=True)
            model=Efficient(ledger,stack.enter_context(client),selective=True,correct_invalid=args.correct_invalid)
            _,results=execute(ledger,model)
    if any(v["verdict"]=="FAIL" for v in results):
        raise SystemExit("Independent failures recorded. Inspect evaluation.md.")


if __name__=="__main__":
    try:
        main()
    except Exception as exc:
        raise SystemExit("Stopped safely | "+pilot.local_diagnostic(exc)) from None
