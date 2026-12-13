"""Recheck ordinary saved development traces without running any campaign or model."""
from collections import Counter
from pathlib import Path
import argparse
import json
from campaign.decision_text import local_explanation,needs_author
from campaign.schema import Request,Plan
from campaign.store import requests
from evaluation.audit import Auditor
from evaluation.sample import RESERVED
from gemini_pilot import DATA
from live_pilot import load_trace
from pilot import DEVELOPMENT,SYNTHETIC


def audit(folder):
    if folder.parent.name!="development":
        raise ValueError("Use a saved development folder")
    judge=Auditor(DATA)
    rows=[]
    excluded=set(DEVELOPMENT)|set(SYNTHETIC)|RESERVED
    for path in sorted((folder/"traces").glob("*.json")):
        if path.stem in excluded:
            continue
        tr=load_trace(folder,path.stem)
        if tr["execution_mode"]!="offline" or tr["usage"]:
            raise ValueError("Unexpected live trace")
        req=Request.model_validate_json(json.dumps(tr["request"]))
        if needs_author(req.question,tr["contract"]):
            continue
        plan=tr["plan"]
        refs={r["source_id"]:r["detail"] for r in plan["evidence_refs_json"]}
        selected={(x["scope"]["scope_id"],x["ad_variant_id"]):round(x["allocation_usd"]*100) for x in plan["allocations_json"]}
        text,_,_=local_explanation(req,tr,selected,round(plan["unallocated_budget_usd"]*100),refs)
        plan.update(rationale=text,evidence_refs_json=[dict(source_id=k,detail=v) for k,v in refs.items()])
        Plan.model_validate(plan).validate_budget(req)
        result=judge.check(tr,plan)
        rows.append(dict(case_id=path.stem,verdict=result["verdict"],errors=result["errors"],review=result["review"]))
    if not rows:
        raise ValueError("No eligible saved traces")
    # Question-level inventory only. No outcomes, inference, planning or scored output.
    routes=Counter("model_candidate" if needs_author(q.question,{}) else "local_candidate"
                   for q in requests(DATA,False))
    return dict(eligible_traces=len(rows),results=rows,question_only_inventory=routes)


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder",type=Path)
    results=audit(parser.parse_args().folder.resolve())
    print(json.dumps(results,indent=2))
    if any(row["errors"] for row in results["results"]):
        raise SystemExit(1)
