"""Free-project Stage A only. No batch, fallback, other providers or scored execution."""
import argparse
from datetime import datetime, timezone
import json
from contextlib import contextmanager
import getpass
import os
import re
import sys
import warnings
import traceback
from pathlib import Path
from pydantic import ValidationError
from campaign import runner
from campaign.agent import decide
from campaign.gemini import Gemini,client_for_free_project,Contract,Answer
from campaign.provider import INTERPRET,contract_payload,validate_terms
from campaign.gemini_quota import Ledger,PRIMARY,QuotaStop,validate
from campaign.gemini_validation import ValidationStop
from campaign.store import Store,requests
from evaluation.main import evaluate
from evaluation.pending import assess_notes
from live_pilot import digest,read,require,load_trace,score_review,rubric,validate_observations
from pilot import DEVELOPMENT

DATA=runner.CODE.parent/"dataset"
BASE=runner.CODE.parent/".phase-work"/"phase4a"
CONFIG=runner.CODE/"gemini.free.json"
CID=DEVELOPMENT[0]


def local_diagnostic(exc):
    """Only fixed categories and application code locations, never input or SDK exception text."""
    labels=("Invalid checkpoint source","Malformed evidence table","Ambiguous ad inventory","Invalid delivery inventory",
            "Delivery ownership mismatch","Requested delivery absent at cutoff","Incomplete or future delivery join",
            "Invalid evidence reference","Missing evidence domain","Invalid terminal deferral","Ambiguous governing sources","Stale human assessment","Evidence changed. Fresh assessment required","Conflicting review sources",
            "Invalid review source","Current Stage A review required","No safe validation allowance","Stage B replay mismatch",
            "Unknown model or input exceeds local TPM limit","Unknown delivery status. Reconcile before further calls",
            "Clock moved backwards","Request already completed","Terminal invalid response","Terminal rejected request",
            "Invalid correction origin","Different correction already attempted","Request attempt limit reached",
            "Cumulative validation attempt limit","Daily limit. Wait for Pacific reset",
            "Provider cooldown active. Check status before resuming","Local pacing wait bound reached",
            "Unexpected request settlement","Invalid cached task, case or model","Already completed, terminal, or retry limit reached",
            "Stage B requires investigation","Unverified caption evidence","Unverified delivery message",
            "Missing peer inspection","Unbound numerical claim in rationale","Unsupported evidence slot","Unverified experiment variable",
            "Exact cached response required for offline replay","Missing segment evidence","Unverified creative segment",
            "Creative placement mismatch","Creative timestamp mismatch","Unsupported visual quotation",
            "Missing opening evidence","Missing pending report","Incomplete creative or test request",
            "Wrong source type","Possible omitted governing term","Unsupported report rejection",
            "Instruction in untrusted evidence","Unverified model test finance","Unknown citation",
            "Missing placement test quote","No mandatory visual authority","Wrong contribution for ad",
            "Unverified shared members","Matching contract checkpoint required","Cached response integrity failure",
            "Contract resolution mismatch","Decision contract mismatch","Semantic checkpoint mismatch",
            "Run prepare to establish the offline baseline","Unverified creative","Unknown delivery requested",
            "Explanation contains unverified numeric claims","Missing start","Missing deadline",
            "Invalid response. Review before repeating inference","Missing prior request journal",
            "Gemini request stopped. Inspect local status and AI Studio before retry")
    kind=next((cls.__name__ for cls in (ValidationError,QuotaStop,ValueError,KeyError,TypeError,OSError)
               if isinstance(exc,cls)),"ApplicationError")
    detail=next((x for x in labels if exc.args==(x,)),None)
    if isinstance(exc,ValidationStop):
        detail=str(exc)
    paths=[]
    for frame in traceback.extract_tb(exc.__traceback__):
        path=Path(frame.filename).resolve()
        if path.is_relative_to(runner.CODE) and path.suffix==".py" and frame.name.isidentifier():
            paths.append(f"{path.name}:{frame.lineno} {frame.name}")
    if isinstance(exc,ValidationError):
        detail="Structured validation failed"
        for error in exc.errors(include_input=False,include_context=False,include_url=False)[:1]:
            names=set(Contract.model_fields)|set(Answer.model_fields)|{"observations","frame_index","source_id","quote"}
            fields=[str(k) for k in error["loc"] if k in names or type(k)==int]
            if fields:
                detail+=" in "+".".join(fields)
    return " | ".join([kind,detail or "Check local validation and status",*paths[-4:]])


def checked_contract(store):
    """Replay the bound response against fresh cutoff-scoped evidence, without any transport."""
    req=next(r for r in requests(DATA,True) if r.case_id==CID)
    db=Store(DATA)
    try:
        data=db.load(req)
    finally:
        db.close()
    model=Gemini(store,None,require_cached_contract=True)
    trace=dict(request=req.model_dump(mode="json"),review=[],usage=[])
    raw=model.ask("contract",INTERPRET,contract_payload(trace["request"],data),Contract,trace)
    terms=model.prepare_contract(req,data,raw,trace)
    validate_terms(req,data,terms)
    trace["contract"]=terms.model_dump(mode="json")
    return trace


def verify_contract(tr,store,event):
    expected=checked_contract(store)
    require(expected["cache_hits"][0]["origin"]==event["call_id"] and tr["request"]==expected["request"],
            "Semantic checkpoint mismatch")
    require(runner.compact(tr["contract"])==runner.compact(expected["contract"]),"Decision contract mismatch")
    require(tr.get("contract_resolution")==expected["contract_resolution"] and
            all(note in tr["review"] for note in expected["review"]),"Contract resolution mismatch")


def directory(cfg):
    return BASE/"gemini-live"/"stage-a"/runner.fingerprint(DATA,cfg,"gemini-free-A")


def offline():
    path=BASE/"offline"/"baseline"/runner.fingerprint(DATA,{},"baseline")
    tr=load_trace(path,CID)
    require(tr["execution_mode"]=="offline" and not tr["usage"],"Run prepare to establish the offline baseline")
    return tr


def verified_events(tr,store):
    require(tr.get("execution_mode") in ("gemini-free-live","gemini-free-cache-replay") and tr["request"]["case_id"]==CID,
            "Expected a dedicated Gemini Stage A trace")
    if tr["execution_mode"]=="gemini-free-cache-replay":
        require(not tr["usage"] and tr.get("cache_hits"),"Invalid offline replay")
    used=[]
    recorded={x["call_id"]:x for x in store.events()}
    for e in tr["usage"]:
        require(e==recorded.get(e["call_id"]) and e["case_id"]==CID,"Missing request journal evidence")
        if e["state"]=="complete":
            used.append(e)
    for hit in tr.get("cache_hits",[]):
        source=recorded.get(hit["origin"])
        require(source and source["request_hash"]==hit["key"] and source["task"]==hit["task"]
                and source["state"]=="complete" and (source["task"]=="vision" or source["case_id"]==CID),
                "Invalid cache origin")
        used.append(source)
    for e in used:
        require(e["model"]==PRIMARY and e["provider"]==store.cfg["provider"] and e["input_tokens"]>0
                and e["output_tokens"]>0 and e["cost_usd"]==0 and e["latency_ms"]>=0,"Missing Gemini evidence")
        cached=store.cached(e["request_hash"])
        require(cached and cached[1]==e,"Missing verified response checkpoint")
    for task,field,cls in [("contract","contract",Contract),("explanation","model_answer",Answer)]:
        rows=[e for e in used if e["task"]==task]
        require(len(rows)==1,"Missing live "+task)
        if task=="contract":
            # The journal digest authenticates the original. Separately recompute every exclusion.
            verify_contract(tr,store,rows[0])
            continue
        saved=cls.model_validate_json(runner.compact(tr[field])).model_dump_json()
        require(digest(saved.encode())==rows[0]["answer_sha256"],"Mismatched semantic response")
    vision=[e for e in used if e["task"]=="vision"]
    require(vision and tr["media"],"No live multimodal inference")
    validate_observations(tr["media"],vision)
    return used


def usage(store,case_id=None):
    events=[e for e in store.events() if case_id is None or e["case_id"]==case_id]
    vision=[e for e in events if e["task"]=="vision" and e["state"]=="complete"]
    counts=[e.get("reported_image_tokens") for e in vision]
    report=dict(provider=store.cfg["provider"],model=PRIMARY,attempts=len(events),
        completed=sum(e["state"]=="complete" for e in events),
        retries=sum(e["attempt"]>1 for e in events),unknown_usage=sum("total_tokens" not in e for e in events),
        vision_attempts=sum(e["task"]=="vision" for e in events),
        vision_input_tokens=sum(e["input_tokens"] for e in vision),
        image_only_tokens=sum(counts) if counts and None not in counts else None,
        estimated_cost_usd=0,pricing_basis="Zero cost conditional on an unbilled free project. No independent invoice access.",
        quota=store.stats())
    # Older journals stored only the HTTP code. Never infer a provider message from it.
    report["last_http_error"]=next(
        ({k:e.get(k) for k in ("task","state","http_status","diagnostic")}
         for e in reversed(events) if e.get("http_status")),None)
    for k in ("input_tokens","output_tokens","candidate_tokens","thought_tokens","total_tokens",
              "unclassified_tokens","cached_tokens","latency_ms"):
        report[k]=round(sum(e.get(k,0) for e in events),3)
    report["quota"]["reset_utc"]=datetime.fromtimestamp(report["quota"]["reset_epoch"],timezone.utc).isoformat()
    return report


def status(store):
    result=usage(store)
    if result["quota"]["cooldown_until_epoch"]:
        result["quota"]["cooldown_utc"]=datetime.fromtimestamp(
           result["quota"]["cooldown_until_epoch"],timezone.utc).isoformat()
    print(json.dumps(result,indent=2))
    runner.write_atomic(BASE/"quota_status.json",json.dumps(result,indent=2))
    return result


def assessment(folder,tr,baseline,verdict,template,source=None):
    """Reuse a human decision only for an exact replay, modulo the new source fingerprint."""
    link=folder/"review-source.json"
    filename=folder/"review.json"
    if link.exists():
        linked=read(link)["fingerprint"]
        require(source is None or source==linked,"Conflicting review sources")
        source=linked
    if source is not None:
        require(isinstance(source,str) and re.fullmatch("[0-9a-f]{64}",source)
                and source!=folder.name,"Invalid review source")
        require(not filename.exists(),"Conflicting review sources")
        prior=folder.parent/source
        reviewed=load_trace(prior,CID)
        require(tr["fingerprint"]==folder.name and tr["execution_mode"]=="gemini-free-cache-replay"
                and runner.compact(dict(tr,fingerprint=source))==runner.compact(reviewed),
                "Evidence changed. Fresh assessment required")
        filename=prior/"review.json"
        require(filename.is_file(),"Invalid review source")
        tr=reviewed
    binding=digest(runner.compact([tr,baseline,verdict]).encode())
    if not filename.exists():
        runner.write_atomic(filename,json.dumps(dict(binding=binding,checks=template,evidence_notes="",
            reviewed_all_reasons=False),indent=2))
    form=read(filename)
    require(form["binding"]==binding,"Stale human assessment")
    return filename,form


def review(folder,store,review_source=None):
    old=offline()
    tr=load_trace(folder,CID)
    require(tr["request"]==old["request"] and read(folder/"manifest.json").get("inference") is True,
            "Mismatched baseline or inference mode")
    origins=verified_events(tr,store)
    results=evaluate(folder,DATA)
    require(len(results)==1 and results[0]["case_id"]==CID,"Stage A only")
    verdict=results[0]
    template=rubric(tr)
    if tr["contract_resolution"]["quarantined"] or tr["contract_resolution"]["intent"]:
        template["semantic"]["verify_quarantined_observations_and_intent"]=None
    if "explanation_resolution" in tr:
        template["semantic"]["verify_rebuilt_explanation_and_rejected_claims"]=None
    filename,form=assessment(folder,tr,old["plan"],verdict,template,review_source)
    scores=score_review(form["checks"],template)
    plan=tr["plan"]
    compared={c["status"] for c in plan["comparisons_json"]}
    observed={x.get("segment") for x in tr["media"] if x.get("description") and x.get("ms") is not None}
    cited_video=any(x["source_id"] in observed and x["reference"] for x in plan["creative_recommendations_json"])
    notes=assess_notes(tr)
    machine_ok=(not verdict["errors"] and all(verdict["sample"].values()) and
                compared=={"analyzed","proposed"} and cited_video and tr["contract"]["creative"]
                and tr["contract"]["propose"] and notes["clear"])
    human_ok=(form["reviewed_all_reasons"] is True and isinstance(form["evidence_notes"],str)
              and bool(form["evidence_notes"].strip()) and all(s["total"]==s["correct"] for s in scores.values()))
    data=dict(case_id=CID,source=tr["execution_mode"],independent=verdict,note_assessment=notes,
        new_attempts=len(tr["usage"]),model_unresolved=tr["model_answer"]["unresolved"],
        explanation_resolution=tr.get("explanation_resolution"),
        offline_allocation=old["plan"]["allocations_json"],live_allocation=plan["allocations_json"],
        machine_checks=bool(machine_ok),human_checks=human_ok,ratings=scores,
        origin_calls=len({e["call_id"] for e in origins}),reused_calls=len(tr.get("cache_hits",[])),
        usage=usage(store,CID),stage_validated=bool(machine_ok and human_ok))
    data["review_fingerprint"]=filename.parent.name
    data["review_binding"]=form["binding"]
    if review_source and data["stage_validated"] and not (folder/"review-source.json").exists():
        runner.write_atomic(folder/"review-source.json",runner.compact(dict(fingerprint=review_source)))
    runner.write_atomic(folder/"measurements.json",json.dumps(data,indent=2))
    metrics=data["usage"]
    lines=["# Gemini Stage A usage","",f"Execution mode {tr['execution_mode']}. New attempts {len(tr['usage'])}. "
           f"Reused calls {data['reused_calls']}. Historical totals below include the rejected attempt with unknown usage.",
           "",f"Model {PRIMARY} on Gemini Developer API. Estimated USD 0 conditional on an unbilled free project.",
           "","| Metric | Value |","|---|---:|"]
    for k in ("attempts","retries","unknown_usage","input_tokens","output_tokens","thought_tokens",
              "total_tokens","cached_tokens","vision_input_tokens","image_only_tokens","latency_ms"):
        lines.append(f"| {k} | {metrics[k] if metrics[k] is not None else 'unavailable'} |")
    runner.write_atomic(folder/"usage_report.md","\n".join(lines)+"\n")
    print("Stage A measurements",folder/"measurements.json")
    print("Review criteria",filename)
    return data["stage_validated"]


@contextmanager
def process_key():
    """Use a private console only. Do not inherit an unrelated key."""
    if "GEMINI_API_KEY" in os.environ or not sys.stdin.isatty():
        raise ValueError("Use an interactive console with no existing GEMINI_API_KEY")
    with warnings.catch_warnings():
        warnings.simplefilter("error",getpass.GetPassWarning)
        value=getpass.getpass("GEMINI_API_KEY for the verified unbilled project (hidden): ")
    require(bool(value) and value.isascii() and not any(c.isspace() for c in value),"Invalid key format")
    try:
        os.environ["GEMINI_API_KEY"]=value
        del value
        yield
    finally:
        os.environ.pop("GEMINI_API_KEY",None)


def launch(cfg,store,require_cached_contract=False,*,cache_only=False,review_source=None):
    baseline=offline()
    folder=directory(cfg)
    trace_file=folder/"traces"/(CID+".json")
    if trace_file.exists():
        return review(folder,store,review_source)
    req=next(r for r in requests(DATA,True) if r.case_id==CID)
    require(req.model_dump(mode="json")==baseline["request"],"Unexpected Stage A input")
    trace_file.parent.mkdir(parents=True,exist_ok=True)
    if any(e["state"]=="uncertain" for e in store.events()):
        raise QuotaStop("Unknown prior API status. Reconcile with AI Studio")
    if require_cached_contract:
        checked_contract(store)
    db=Store(DATA)
    try:
        if cache_only:
            model,tr=decide(db,req,Gemini(store,None,cache_only=True))
        else:
            with process_key():
                client=client_for_free_project(cfg,confirmed=True)
            with client:
                model,tr=decide(db,req,Gemini(store,client,require_cached_contract=require_cached_contract))
        model.validate_budget(req)
    finally:
        db.close()
    tr.update(fingerprint=folder.name,execution_mode="gemini-free-cache-replay" if cache_only else "gemini-free-live")
    verified_events(tr,store)
    output=folder/"development.csv"
    runner.write_csv(output,[tr["plan"]])
    runner.write_atomic(folder/"manifest.json",runner.compact(dict(inference=True,split="stage-a",requests=1,
        execution_mode=tr["execution_mode"],new_attempts=len(tr["usage"]),cache_hits=len(tr.get("cache_hits",[])),
        provider=cfg["provider"],model=PRIMARY,fingerprint=folder.name,runtime=runner.runtime(),
        output_sha256=digest(output.read_bytes()))))
    content=runner.compact(tr)+"\n"
    runner.write_atomic(trace_file.with_suffix(".sha256"),digest(content.encode()))
    runner.write_atomic(trace_file,content)
    return review(folder,store,review_source)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action",choices=["prepare","status","check-contract","stage-a","replay","review"])
    parser.add_argument("--require-cached-contract",action="store_true")
    parser.add_argument("--review-source",help="Original reviewed Stage A fingerprint for exact offline replay")
    parser.add_argument("--enable-free-inference",action="store_true")
    parser.add_argument("--confirm-unbilled-free-project",action="store_true")
    args=parser.parse_args()
    if args.review_source is not None and args.action!="replay":
        parser.error("Review source is only valid during offline replay")
    if args.action=="stage-a":
        if not (args.enable_free_inference and args.confirm_unbilled_free_project):
            parser.error("Free inference needs both switches and an unbilled project")
    elif args.enable_free_inference or args.confirm_unbilled_free_project or args.require_cached_contract:
        parser.error("No inference switches for offline actions")
    cfg=read(CONFIG)
    validate(cfg)
    if args.action=="check-contract":
        store=Ledger.read_only(BASE/"quota.sqlite",cfg)
        try:
            tr=checked_contract(store)
            resolution=tr["contract_resolution"]
            print("Offline contract verified. Quarantined observations:",len(resolution["quarantined"]),
                  "Explicit intent corrections:",len(resolution["intent"]),"New attempts:",len(tr["usage"]))
        finally:
            store.close()
        return
    if args.action=="prepare":
        folder,_=runner.run(DATA,"baseline",{},BASE/"offline")
        verdicts=evaluate(folder,DATA)
        require(len(verdicts)==1 and verdicts[0]["case_id"]==CID and not verdicts[0]["errors"],
                "Offline baseline failed")
        print("Offline only",folder)
        return
    with runner.run_lock(BASE):
        ledger=BASE/"quota.sqlite"
        if not ledger.exists() and (BASE/"gemini-live").exists():
            raise QuotaStop("Missing prior request journal")
        read_only=args.action in ("replay","review")
        store=Ledger.read_only(ledger,cfg) if read_only else Ledger(ledger,cfg)
        try:
            if args.action=="replay":
                if not launch(cfg,store,True,cache_only=True,review_source=args.review_source):
                    print("Replay complete. Check evaluation and review requirements. No next stage will run.")
            elif args.action=="review":
                if not review(directory(cfg),store):
                    raise SystemExit("Independent checks or human review pending")
            elif args.action=="stage-a":
                if not launch(cfg,store,args.require_cached_contract):
                    print("Stage A requires review. No next stage will run.")
        finally:
            try:
                if not read_only:
                    status(store)
            finally:
                store.close()


if __name__=="__main__":
    try:
        main()
    except KeyboardInterrupt:
        raise SystemExit("Interrupted. Check status before resuming.") from None
    except Exception as exc:
        # Do not emit provider exception details, raw responses, headers or tracebacks.
        raise SystemExit("Stopped safely | "+local_diagnostic(exc)) from None
