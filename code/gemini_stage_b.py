"""Stage B. Static inventory by default. Explicit authorization and current Stage A required for inference."""
import argparse
import json
import re
from contextlib import ExitStack
from collections import Counter
import gemini_pilot as a
from campaign import runner
from campaign.agent import decide
from campaign.gemini import Gemini,client_for_free_project
from campaign.gemini_validation import clean,ValidationStop
from campaign.provider import INTERPRET,contract_payload,Contract
from campaign.gemini_quota import PRIMARY,Ledger,validate
from campaign.schema import Plan
from campaign.store import Store,requests
from evaluation.main import evaluate
from evaluation.pending import assess_notes
from evaluation.sample import RESERVED
from live_pilot import stage_ids,require,read,digest,load_trace,validate_observations
from pilot import Lab,inputs,SYNTHETIC


def manifest():
    ids=stage_ids("B")
    require(len(set(ids))==len(ids)==9 and not set(ids)&(RESERVED|{a.CID}),"Unsafe pilot manifest")
    return ids


def gate(cfg,ledger):
    folder=a.directory(cfg)
    require((folder/"review.json").is_file() or (folder/"review-source.json").is_file(),
            "Current Stage A review required")
    # Never trust a boolean from a prior measurements file. Re-bind ratings, evidence and verdict.
    require(a.review(folder,ledger),"Current Stage A review required")
    stats=ledger.stats()
    require(stats["validation_attempts"]<cfg["validation_calls"] and stats["shared"]["remaining_daily"]>0
            and not stats["attempts_by_state"].get("uncertain"),"No safe validation allowance")


def verify(tr,store):
    cid=tr["request"]["case_id"]
    replay=tr["execution_mode"]=="gemini-free-stage-b-cache-replay"
    require(cid in manifest() and (tr["execution_mode"]=="gemini-free-stage-b" or replay),"Unexpected pilot case")
    if replay:
        require(not tr["usage"] and tr.get("cache_hits") and tr.get("checkpoint_source"),"Invalid provenance")
    by_id={v["call_id"]:v for v in store.events()}
    origins=[]
    for e in tr["usage"]:
        require(e==by_id.get(e["call_id"]) and e["case_id"]==cid,"Unknown attempt")
        if e["state"]=="complete":
            origins.append(e)
    for hit in tr.get("cache_hits",[]):
        e=by_id.get(hit["origin"])
        require(e and e["task"]==hit["task"] and e["request_hash"]==hit["key"],"Unknown cache origin")
        origins.append(e)
    for e in origins:
        cached=store.cached(e["request_hash"])
        require(e["model"]==PRIMARY and e["provider"]==store.cfg["provider"] and e["state"]=="complete"
                and e["input_tokens"]>0 and e["output_tokens"]>0 and e["cost_usd"]==0
                and cached and cached[1]==e and (cid==e["case_id"] or e["task"]=="vision"),"Invalid provenance")
    tasks=Counter(e["task"] for e in origins)
    local=tr["explanation_resolution"].get("mode")=="deterministic"
    require(tasks["contract"]==1 and tasks["explanation"]==int(not local)
            and ("model_answer" in tr)==(not local),"Authoring provenance mismatch")
    validate_observations(tr["media"],[e for e in origins if e["task"]=="vision"])
    return dict(case_id=cid,origin_tasks=dict(tasks),local_render=local,
                reused=len(tr.get("cache_hits",[])),notes=assess_notes(tr) if not local else None)


def equivalent_checkpoint(old,new):
    ignored={"fingerprint","execution_mode","usage","cache_hits","checkpoint_source"}
    def body(tr):
        return runner.compact({k:v for k,v in tr.items() if k not in ignored})
    def origins(tr):
        return (Counter(e["call_id"] for e in tr["usage"] if e["state"]=="complete")+
                Counter(hit["origin"] for hit in tr.get("cache_hits",[])))
    require(body(old)==body(new) and origins(old)==origins(new),"Stage B replay mismatch")


def restore_checkpoints(cfg,ledger,source):
    """No client, no reservations. Recompute only an explicitly selected, verified snapshot."""
    gate(cfg,ledger)
    root=a.BASE/"gemini-live"/"stage-b"/"pilot"
    stamp=runner.fingerprint(a.DATA,cfg,"gemini-B-selective")
    require(re.fullmatch("[0-9a-f]{64}",source) and source!=stamp,"Invalid checkpoint source")
    previous=root/source
    saved={p.stem for p in (previous/"traces").glob("*.json")}
    require(saved and saved<=set(manifest()),"Invalid checkpoint source")
    folder=root/stamp
    pending=[]
    db=Store(a.DATA)
    try:
        for cid in sorted(saved):
            old=load_trace(previous,cid)
            verify(old,ledger)
            if cid in SYNTHETIC:
                req,store=inputs(cid)[0],Lab(a.DATA)
            else:
                req=next(q for q in requests(a.DATA,True) if q.case_id==cid)
                store=db
            model,tr=decide(store,req,Gemini(ledger,None,cache_only=True,selective=True))
            model.validate_budget(req)
            tr.update(fingerprint=stamp,execution_mode="gemini-free-stage-b-cache-replay",
                      checkpoint_source=dict(fingerprint=source,
                          sha256=digest((previous/"traces"/(cid+".json")).read_bytes())))
            verify(tr,ledger)
            equivalent_checkpoint(old,tr)
            file=folder/"traces"/(cid+".json")
            if file.exists():
                existing=load_trace(folder,cid)
                verify(existing,ledger)
                equivalent_checkpoint(existing,tr)
            else:
                pending.append((file,runner.compact(tr)+"\n"))
    finally:
        db.close()
    for file,content in pending:
        file.parent.mkdir(parents=True,exist_ok=True)
        runner.write_atomic(file.with_suffix(".sha256"),digest(content.encode()))
        runner.write_atomic(file,content)
    print("Verified cache-only checkpoints",sorted(saved),"newly restored",len(pending))


def contract_status(ledger,cid):
    if cid in SYNTHETIC:
        req=inputs(cid)[0]
        data=Lab(a.DATA).load(req)
    else:
        req=next(q for q in requests(a.DATA,True) if q.case_id==cid)
        db=Store(a.DATA)
        try:
            data=db.load(req)
        finally:
            db.close()
    tr={"request":req.model_dump(mode="json")}
    payload=contract_payload(tr["request"],data)
    model=Gemini(ledger,None,cache_only=True,selective=True)
    return model.prepare_request("contract",INTERPRET,payload,Contract,tr)


def deferred_case(ledger,folder,call_id):
    """Allow a partial pilot only for an explicitly named, exhausted contract pair."""
    if call_id is None:
        return None
    row=next((e for e in ledger.events() if e["call_id"]==call_id),None)
    require(row and row["state"]=="invalid" and row["task"]=="contract" and row.get("correction_of")
            and row["case_id"] in manifest(),"Invalid terminal deferral")
    cid=row["case_id"]
    require(not (folder/"traces"/(cid+".json")).exists(),"Invalid terminal deferral")
    try:
        contract_status(ledger,cid)
    except ValidationStop as err:
        if err.corrected and getattr(err,"terminal_id",None)==call_id:
            return dict(case_id=cid,task="contract",state="deferred",origin=row["correction_of"],
                        failed_correction=call_id,validation=err.detail)
        raise
    raise ValueError("Invalid terminal deferral")


def next_uncached(ledger,cid):
    """Walk a cached contract and observations through the real decision path without a client."""
    class Missing(Exception):
        pass
    class Preview(Gemini):
        def ask(self,task,prompt,payload,cls,trace,images=(),batch=(),*,check=None):
            packet,key,bound,hit,parent=self.prepare_request(task,prompt,payload,cls,trace,images,batch)
            if not hit:
                raise Missing(task,key,bound,parent)
            return super().ask(task,prompt,payload,cls,trace,images,batch,check=check)
    source=Lab(a.DATA) if cid in SYNTHETIC else Store(a.DATA)
    req=inputs(cid)[0] if cid in SYNTHETIC else next(q for q in requests(a.DATA,True) if q.case_id==cid)
    try:
        decide(source,req,Preview(ledger,None,selective=True,cache_only=True))
    except Missing as m:
        return m.args
    finally:
        if isinstance(source,Store):
            source.close()
    return ("fully cached",None,0,None)


def check_resume(cfg,ledger,*,defer_terminal=None):
    """Inspect the first uncheckpointed contract with no client or writable quota handle."""
    gate(cfg,ledger)
    stamp=runner.fingerprint(a.DATA,cfg,"gemini-B-selective")
    folder=a.BASE/"gemini-live"/"stage-b"/"pilot"/stamp
    deferred=deferred_case(ledger,folder,defer_terminal)
    if deferred:
        print("Partial pilot only. Terminal contract remains unresolved",deferred)
    print("Remaining validation attempts",cfg["validation_calls"]-ledger.stats()["validation_attempts"])
    for cid in manifest():
        if deferred and deferred["case_id"]==cid:
            continue
        if (folder/"traces"/(cid+".json")).exists():
            verify(load_trace(folder,cid),ledger)
            print("Verified checkpoint",cid)
            continue
        task,key,bound,parent=next_uncached(ledger,cid)
        hit=key is None
        print("Next case",cid,"task",task,"cached",hit,"request",key,"reservation bound",bound)
        if parent:
            print("Invalid origin",parent["call_id"],parent["request_hash"],clean(parent.get("validation"),Contract))
            if not hit:
                print("Requires explicit --correct-invalid on an authorized launch.")
        break
    else:
        print("All non-deferred checkpoints present." if deferred else "All Stage B checkpoints present.")


def launch(cfg,ledger,*,correct_invalid=False,defer_terminal=None):
    ids=manifest()
    gate(cfg,ledger)
    stamp=runner.fingerprint(a.DATA,cfg,"gemini-B-selective")
    folder=a.BASE/"gemini-live"/"stage-b"/"pilot"/stamp
    deferred=deferred_case(ledger,folder,defer_terminal)
    if deferred:
        print("Partial pilot only. Terminal contract remains unresolved",deferred)
    traces=folder/"traces"
    traces.mkdir(parents=True,exist_ok=True)
    cases={q.case_id:q for q in requests(a.DATA,True) if q.case_id in ids}
    cases.update({cid:inputs(cid)[0] for cid in SYNTHETIC})
    require(set(cases)==set(ids),"Incomplete pilot manifest")
    from production import global_stop,failure_record,save,QuotaStop
    queued={}
    plans,metrics=[],[]
    with ExitStack() as stack:
        db=Store(a.DATA)
        stack.callback(db.close)
        provider=None
        for cid in ids:
            if deferred and deferred["case_id"]==cid:
                continue
            try:
                file=traces/(cid+".json")
                req=cases[cid]
                source=Lab(a.DATA) if cid in SYNTHETIC else db
                if file.exists():
                    tr=load_trace(folder,cid)
                    require(tr["request"]==req.model_dump(mode="json"),"Stale Stage B checkpoint")
                    Plan.model_validate(tr["plan"]).validate_budget(req)
                else:
                    if provider is None:
                        with a.process_key():
                            client=client_for_free_project(cfg,confirmed=True)
                        provider=Gemini(ledger,stack.enter_context(client),selective=True,correct_invalid=correct_invalid)
                    model,tr=decide(source,req,provider)
                    model.validate_budget(req)
                    tr.update(fingerprint=stamp,execution_mode="gemini-free-stage-b")
                evidence=verify(tr,ledger)
                # A cache-only second pass must reproduce the same effective decision.
                _,replayed=decide(source,req,Gemini(ledger,None,cache_only=True,selective=True))
                for name in ("contract","contract_resolution","plan","fact_slots","model_answer","media","review","corrections","governing_sources","scene_selection","scene_binding"):
                    require(replayed.get(name)==tr.get(name),"Stage B replay mismatch")
                if not file.exists():
                    content=runner.compact(tr)+"\n"
                    runner.write_atomic(file.with_suffix(".sha256"),digest(content.encode()))
                    runner.write_atomic(file,content)
                plans.append(tr["plan"])
                metrics.append(evidence)
            except (ValueError,KeyError,TypeError,IndexError,AttributeError,ArithmeticError,StopIteration,QuotaStop) as exc:
                if global_stop(exc):
                    raise
                queued[cid]=failure_record(exc)
                save(folder/"recovery_queue.json",queued)
                print("Queued for review",cid,queued[cid]["type"])
    save(folder/"recovery_queue.json",queued)
    if queued:
        raise SystemExit("Incomplete pilot. Inspect recovery_queue.json before further inference.")
    output=folder/"development.csv"
    runner.write_csv(output,plans)
    require({p["case_id"] for p in plans}==set(ids)-({deferred["case_id"]} if deferred else set()),
            "Stage B requires investigation")
    runner.write_atomic(folder/"manifest.json",runner.compact(dict(fingerprint=stamp,split="pilot",deferred=deferred,
        requests=len(plans),inference=True,model=PRIMARY,provider=cfg["provider"],output_sha256=digest(output.read_bytes()))))
    verdicts=evaluate(folder,a.DATA)
    rows=[v for v in ledger.events() if v["case_id"] in ids]
    totals={k:sum(e.get(k,0) for e in rows) for k in ("input_tokens","output_tokens","total_tokens","latency_ms")}
    totals.update(attempts=len(rows),unknown_usage=sum("total_tokens" not in v for v in rows))
    runner.write_atomic(folder/"measurements.json",json.dumps(dict(cases=metrics,verdicts=verdicts,deferred=deferred,
        stage_b=totals,combined_validation=a.usage(ledger)),indent=2))
    runner.write_atomic(folder/"usage_report.md","# Stage B usage\n\nRecorded Stage B attempts only. "
        "Shared cached calls count at origin. USD 0 conditional on the unbilled project.\n\n"+
        "\n".join(f"- {k} {v}" for k,v in totals.items())+"\n")
    print("Review Stage B results",folder)
    if deferred:
        with (folder/"evaluation.md").open("a",encoding="utf8",newline="\n") as report:
            report.write(f'\nIncomplete pilot. {deferred["case_id"]} has no validated model contract or decision.\n')
        raise SystemExit("Stage B incomplete. The explicitly deferred case requires separate review.")
    require(all(v["verdict"]!="FAIL" and all(v.get("sample",{}).values()) for v in verdicts)
            and all(not m["notes"] or m["notes"]["clear"] for m in metrics),"Stage B requires investigation")


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action",choices=["plan","check-resume","restore-checkpoints","launch"])
    parser.add_argument("--checkpoint-source",help="Prior Stage B fingerprint for cache-only restoration")
    parser.add_argument("--defer-terminal",metavar="INVALID_CORRECTION_CALL_ID",
                        help="Leave a verified terminal contract unresolved and run a partial pilot")
    parser.add_argument("--correct-invalid",action="store_true",
                        help="Permit a single evidence-guided correction of a previously invalid identity")
    parser.add_argument("--enable-free-inference",action="store_true")
    parser.add_argument("--confirm-unbilled-free-project",action="store_true")
    args=parser.parse_args()
    if args.action!="launch" and (args.enable_free_inference or args.confirm_unbilled_free_project or args.correct_invalid):
        parser.error("Offline actions do not accept inference flags")
    if (args.checkpoint_source is not None)!=(args.action=="restore-checkpoints"):
        parser.error("Use --checkpoint-source only with restore-checkpoints")
    if args.action=="plan":
        if args.defer_terminal is not None:
            parser.error("A plan cannot change pilot coverage")
        print("Prepared IDs only",", ".join(manifest()))
        return
    if args.action=="launch" and not (args.enable_free_inference and args.confirm_unbilled_free_project):
        parser.error("Require both explicit free-project flags")
    cfg=read(a.CONFIG)
    validate(cfg)
    with runner.run_lock(a.BASE):
        path=a.BASE/"quota.sqlite"
        require(path.is_file(),"Missing prior request journal")
        ledger=Ledger.read_only(path,cfg) if args.action!="launch" else Ledger(path,cfg)
        try:
            if args.action=="restore-checkpoints":
                restore_checkpoints(cfg,ledger,args.checkpoint_source)
            elif args.action=="check-resume":
                check_resume(cfg,ledger,defer_terminal=args.defer_terminal)
            else:
                launch(cfg,ledger,correct_invalid=args.correct_invalid,defer_terminal=args.defer_terminal)
        finally:
            ledger.close()


if __name__=="__main__":
    try:
        main()
    except KeyboardInterrupt:
        raise SystemExit("Interrupted. Check status before resuming.") from None
    except Exception as exc:
        raise SystemExit("Stopped safely | "+a.local_diagnostic(exc)) from None
