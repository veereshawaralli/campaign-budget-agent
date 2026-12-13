"""Separate performance-blind semantic adjudication of unresolved pilot obligations."""
import argparse
import json
from contextlib import ExitStack
import gemini_stage_b as stage
import gemini_pilot as a
from campaign.efficient import Efficient, Forecast
from campaign.gemini import client_for_free_project
from campaign.agent import decide
from evaluation.audit import Auditor
from evaluation.sample import compare,load_csv
from production import require,save


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("origin",nargs="+")
    parser.add_argument("--authorize-unbilled-adjudication",action="store_true")
    parser.add_argument("--replay-only",action="store_true")
    args=parser.parse_args()
    if args.replay_only and args.authorize_unbilled_adjudication:
        parser.error("Replay cannot request live inference")
    live=args.authorize_unbilled_adjudication
    cfg=a.read(a.CONFIG)
    with ExitStack() as stack:
        stack.enter_context(a.runner.run_lock(a.BASE))
        ledger=(a.Ledger if live else a.Ledger.read_only)(a.BASE/"quota.sqlite",cfg)
        stack.callback(ledger.close)
        stage.gate(cfg,ledger)
        database=a.Store(a.DATA)
        stack.callback(database.close)
        events={e["call_id"]:e for e in ledger.events()}
        stamp=a.runner.fingerprint(a.DATA,cfg,"gemini-B-selective")
        folder=a.BASE/"gemini-live"/"stage-b"/"pilot"/stamp
        auditor=Auditor(a.DATA)
        model=None
        for origin in args.origin:
            e=events[origin]
            cid=e["case_id"]
            require(cid in stage.manifest() and ledger.terminal(e["request_hash"])==e,"Unverified origin")
            if e["task"]=="contract":
                require(e["state"]=="invalid" and e.get("correction_of") and
                        not (folder/"traces"/(cid+".json")).exists(),"Not terminal")
            else:
                require(e["task"]=="explanation" and e["state"]=="complete","Invalid review task")
                t=stage.load_trace(folder,cid)
                stage.verify(t,ledger)
                require("missing requested experiment" in auditor.check(t,t["plan"])["errors"],"Missing prior defect")
            q=next(q for q in a.requests(a.DATA,True) if q.case_id==cid)
            forecast=Forecast(ledger)
            forecast.add(q,database.load(q),a.DATA,{"inference":True})
            require(not forecast.vision,"Only a single scoped semantic task is allowed")
            print(cid,forecast.last["key"],"bound",forecast.last["bound"])
            if args.replay_only:
                require(ledger.cached(forecast.last["key"]),"No matching completed brief")
                model=Efficient(ledger,None,cache_only=True,selective=True)
            elif not live:
                continue
            if model is None:
                with a.process_key():
                    client=client_for_free_project(cfg,confirmed=True)
                model=Efficient(ledger,stack.enter_context(client),selective=True)
            _,new=decide(database,q,model)
            verdict=auditor.check(new,new["plan"])
            checks=compare(new["plan"],load_csv(a.DATA/"sample_output.csv",{cid})[cid])
            dest=a.BASE/"adjudication"/stamp/origin
            dest.mkdir(parents=True,exist_ok=True)
            if args.replay_only:
                require(not new["usage"] and len(new["cache_hits"])==1,"Missing cache provenance")
                hit=new["cache_hits"][0]
                require(hit["key"]==forecast.last["key"] and ledger.cached(hit["key"])[1]==events[hit["origin"]],
                        "Unexpected cache origin")
                new["reused_origins"]=[events[hit["origin"]]]
                new["execution_mode"]="adjudication-cache-replay"
                from reproduce import Captured
                _,again=decide(database,q,Captured(new))
                require(again["plan"]==new["plan"],"Reproduction mismatch")
            record=dict(origin=origin,trace=new,verdict=verdict,checks=checks)
            out=dest/("replay.json" if args.replay_only else "result.json")
            if out.exists():
                require(a.read(out)==json.loads(a.runner.compact(record)),"Existing adjudication differs")
            else:
                save(out,record)
            print(cid,verdict["verdict"],checks)
            require(not verdict["errors"] and all(checks.values()),"Adjudication requires review")


if __name__=="__main__":
    try:
        main()
    except Exception as exc:
        raise SystemExit(a.local_diagnostic(exc)) from None
