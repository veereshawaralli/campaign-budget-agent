"""Conservative adjudication of model notes. No planner imports or verdict overrides."""
from datetime import date
import re


def metric_labels(metric,days):
    words="zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen".split()
    plain=metric.replace("_"," ")
    labels={metric,plain}
    for num in (str(days),words[days] if 0<=days<len(words) else str(days)):
        prefix=num+" day "
        if plain.startswith(prefix):
            labels.add(f"{days}-day "+plain[len(prefix):])
    return labels


def corroborate(tr,note):
    req,data,plan=tr["request"],tr["evidence"],tr["plan"]
    cutoff=date.fromisoformat(req["as_of"])
    deadline=date.fromisoformat(req["decision_deadline"])
    matches=[]
    for flight in data["delivery_report"]:
        sid,ad,did=flight["scope_id"],flight["ad_id"],flight["delivery_id"]
        scopes=[s for s in data["case_scopes"] if s["scope_id"]==sid and s["case_id"]==req["case_id"] and s["eligible"]]
        if len(scopes)!=1 or date.fromisoformat(flight["delivery_date"])>cutoff:
            continue
        region=scopes[0]["region"]
        metric=req["secondary_metric"]
        rows=[r for r in data["secondary_reports"] if r["delivery_id"]==did and r["metric"]==metric
              and date.fromisoformat(r["reported_on"])<=cutoff]
        if not rows or not region:
            continue
        latest=max(r["reported_on"] for r in rows)
        current=[r for r in rows if r["reported_on"]==latest]
        if len(current)!=1:
            continue
        row=current[0]
        rid,day,window=row["report_id"],row["settles_on"],row["window_days"]
        if (not day or date.fromisoformat(day)<=max(deadline,cutoff) or row["numerator"] is not None
                or not row["denominator"] or row["denominator"]<0 or not window or window<=0):
            continue
        # Match the whole note. Never authorize extra clauses, claims or arbitrary dates.
        acceptable={f"Pending {name} for {did} in {region} until {day}" for name in metric_labels(metric,window)}
        if note.strip().removesuffix(".") not in acceptable:
            continue
        if any(x["source_id"]==rid for x in tr["contract"]["reject"]) or any(
                x["delivery"]==did for x in tr["contract"]["partial"]):
            continue
        if any(x["scope"]["scope_id"]==sid and x["ad_variant_id"]==ad for x in plan["allocations_json"]):
            continue
        placements=[x for x in plan["decision_metrics_json"] if x["scope"]["scope_id"]==sid
                    and x["ad_variant_id"]==ad and x["delivery_ids"]==[did]]
        candidates=[x for x in tr["candidates"] if x["key"]==[sid,ad]]
        if len(placements)!=1 or len(candidates)!=1 or rid not in candidates[0]["selected"] or (
                "secondary pending" not in candidates[0]["reasons"]):
            continue
        guard=placements[0]["secondary"]
        if (guard["status"]!="pending" or guard["name"]!=metric or guard["window_days"]!=window
                or guard["denominator"]!=row["denominator"] or
                any(guard[k] is not None for k in ("value","numerator","meets_limit"))):
            continue
        refs=[r["detail"] for r in plan["evidence_refs_json"] if r["source_id"]==rid]
        if refs!=[f"{did} pending until {day}."]:
            continue
        claim=(f"{ad} in {sid} {metric} pending. The pending rate settles on {day}, "
               f"after the {deadline} booking deadline. Exclude it now and reassess only if the settled rate passes "
               "and the placement improves the objective.")
        if plan["rationale"].count(claim)!=1:
            continue
        matches.append(dict(report_id=rid,delivery_id=did,metric=metric,settles_on=day,deadline=str(deadline)))
    return matches[0] if len(matches)==1 else None


def assess_notes(tr):
    notes=tr["model_answer"]["unresolved"]
    if not isinstance(notes,list):
        raise ValueError("Invalid unresolved list")
    items=[]
    for i,note in enumerate(notes):
        proof=corroborate(tr,note) if isinstance(note,str) and note.strip() else None
        kind="unsupported_or_unclassified"
        if proof:
            kind="acknowledged_pending"
        elif isinstance(note,str):
            if re.search(r"price|commercial|approval|signed|restriction|cap\b|quote|fee|limit",note,re.I):
                kind="commercial_restriction"
            elif re.search(r"missing|absent|unavailable|insufficient",note,re.I):
                kind="missing_evidence"
            elif re.search(r"uncertain|range|bound|pending|unresolved",note,re.I):
                kind="uncertainty_requires_review"
        items.append(dict(index=i,category=kind,blocking=not bool(proof),evidence=proof))
    return dict(clear=not any(i["blocking"] for i in items),items=items)
