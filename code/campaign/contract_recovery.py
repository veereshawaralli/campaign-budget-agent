"""Separate historical observations from authority. Never promote a row rendering to a quote."""
import json
import re
from .authority import ATTACK
from .store import KEYS
from .terms import current_limits
from .contract_sources import catalog,SourceError

# Only these observation types can be identified independently of the model's interpretation.
OBSERVATIONS={
    "prices":("delivery_report",{"spend_usd"}),
    "shared":("ab_tests",{"held_fixed"}),
    "audits":("secondary_reports",{"numerator","denominator"}),
    "partial":("secondary_reports",{"numerator","denominator","settles_on"}),
    "reject":("secondary_reports",{"settles_on"}),
    "visual":("video_segment_metrics",{"segment_start_ms","segment_end_ms"}),
}
# Ambiguous omissions require a fresh interpretation or human adjudication.
CONFLICT={
    "prices":r"contribution|margin|unit value|per qualifying|credit|incentive",
    "shared":r"shared (?:spend|cap|budget|limit)|across (?:all|both)|combined|aggregate|joint cap|pooled",
    "audits":r"additional (?:audit|metric|guard)|zero.tolerance|second (?:limit|guard)|also require",
    "partial":r"adjudicat|worst.case|partial (?:cohort|window)|unresolved|uncertainty",
    "reject":r"withdraw|supersed|invalid|misreport|provisional|dashboard|disregard",
    "visual":r"traffick|must (?:show|include|retain|appear)|mandatory|artwork|prohibit|crop|overlay|logo|visible|only if|forbid|must not|first second",
}


def rendered_row(quote,row,allowed):
    # Verify exact typed column echoes. These are never accepted as authoritative quotations.
    if quote.startswith("{"):
        def unique(pairs):
            if len(dict(pairs))!=len(pairs):
                raise ValueError("Duplicate evidence field")
            return dict(pairs)
        try:
            obj=json.loads(quote,object_pairs_hook=unique)
        except (ValueError,RecursionError):
            return False
        # Context fields can support a match but never suffice alone.
        context={"delivery_id","metric","report_id","ad_id","scope_id","window_days"}
        return (isinstance(obj,dict) and bool(obj.keys() & allowed) and
                all(k in allowed|context and k in row and type(row[k]) is type(v) and row[k]==v
                    for k,v in obj.items()))
    seen=set()
    for part in quote.split(", "):
        name,sep,value=part.partition(": ")
        if not sep or name in seen or name not in allowed or name not in row:
            return False
        actual=row[name]
        if value!=(actual if isinstance(actual,str) else json.dumps(actual,allow_nan=False)):
            return False
        seen.add(name)
    return bool(seen)


def observation(req,data,group,term):
    table,fields=OBSERVATIONS[group]
    rows=[r for r in data[table] if r[KEYS[table]]==term.source_id]
    if not rows or any((r.get(field) or "")>str(req.as_of) for r in rows
                       for field in ("reported_on","delivery_date")):
        return False
    if group=="shared":
        members={r["delivery_id"] for r in rows}
        ads={d["ad_id"] for d in data["delivery_report"] if d["delivery_id"] in members}
        return (len(members)>=2 and set(term.ads)==ads and all(term.quote in r["held_fixed"] for r in rows)
                and not re.search(CONFLICT["shared"]+r"|cap|maximum|limit",term.quote,re.I))
    if len(rows)!=1:
        return False
    row=rows[0]
    if not (rendered_row(term.quote,row,fields) or
            group=="audits" and term.quote==row["metric"]==req.secondary_metric):
        return False
    if table in ("secondary_reports","video_segment_metrics"):
        matches=[d for d in data["delivery_report"] if d["delivery_id"]==row["delivery_id"]
                 and (d.get("delivery_date") or "")<=str(req.as_of)]
        if len(matches)!=1:
            return False
    if group=="prices":
        return term.scope==row["scope_id"] and term.ad==row["ad_id"]
    if group=="visual":
        return term.delivery==row["delivery_id"] and term.delivery in {d["delivery_id"] for d in data["delivery_report"]}
    if row["metric"]!=req.secondary_metric:
        return False
    if group=="audits":
        return (term.metric,term.operator,term.limit)==(req.secondary_metric,req.secondary_operator,req.secondary_limit_pct)
    pending=row["numerator"] is None and row["settles_on"] and row["settles_on"]>str(req.as_of)
    return bool(pending and (group=="reject" or
                (term.delivery==row["delivery_id"] and term.total==row["denominator"])))


def duplicate_scope_cap(req,data,term):
    """Retain the optimizer's existing scope cap. No inferred cross-market pooling."""
    scopes=[s for s in data["case_scopes"] if s["scope_id"]==term.source_id]
    if len(scopes)!=1:
        return False
    row=scopes[0]
    members={d["ad_id"] for d in data["delivery_report"]
             if d["scope_id"]==term.source_id and d["delivery_date"]<=str(req.as_of)}
    return (row["case_id"]==req.case_id and row["eligible"]==1 and term.amount==row["max_spend_usd"]
            and len(term.ads)==len(members) and set(term.ads)==members
            and rendered_row(term.quote,row,{"max_spend_usd"}))


def placement_approval(req,data,limits,kinds,group,term):
    """A delivery identifier can point to a unique, verbatim signed placement instruction.

    The delivery itself never authorizes the term. No fuzzy matching, no cross-market
    inference and no substitution for a missing source or a conflicting approval.
    """
    if group not in ("prices","visual") or kinds.get(term.source_id)!="delivery_report":
        return None
    flight=next(x for x in data["delivery_report"] if x["delivery_id"]==term.source_id)
    if (flight.get("delivery_date") or "")>str(req.as_of):
        return None
    target=flight["scope_id"],flight["ad_id"]
    if group=="prices" and (term.scope,term.ad)!=target or group=="visual" and term.delivery!=term.source_id:
        return None
    row=limits.get(target)
    if (not row or kinds.get(row["limit_id"])!="ad_limits" or term.quote!=row["reason"]
            or not re.search(r"\bsigned\b",term.quote,re.I)
            or re.search(r"\b(?:not signed|unsigned|revoked|draft|provisional|expired|withdrawn)\b",term.quote,re.I)):
        return None
    if (sum(x["reason"]==term.quote for x in data["ad_limits"])!=1
            or term.quote in req.question or term.quote in data["brief"]):
        return None
    return row["limit_id"]


def reconcile(req,data,raw):
    """Return a separate decision contract, retaining verifiable pointers to the untouched original."""
    terms=raw.model_copy(deep=True)
    limits=current_limits(data,str(req.as_of),set())
    authority=" ".join([req.question,data["brief"],*(row["reason"] for row in limits.values())])
    _,kinds=catalog(req,data,{v["limit_id"]:v for v in limits.values()})
    resolution={"quarantined":[],"intent":[]}
    if ATTACK.search(raw.model_dump_json()):
        raise ValueError("Instruction in untrusted evidence")
    for group in OBSERVATIONS:
        retained=[]
        for index,term in enumerate(getattr(terms,group)):
            approval=placement_approval(req,data,limits,kinds,group,term)
            if approval:
                resolution.setdefault("rebound",[]).append(dict(group=group,index=index,
                    original=term.source_id,source_id=approval,reason="unique_verbatim_signed_placement"))
                term.source_id=approval
                retained.append(term)  # still subject to every signed-term and quotation check
                continue
            table=kinds.get(term.source_id)
            scope_cap=group=="shared" and table=="case_scopes" and duplicate_scope_cap(req,data,term)
            if not scope_cap and (table!=OBSERVATIONS[group][0] or not observation(req,data,group,term)):
                retained.append(term)  # subject to the full original authority and quotation checks
                continue
            policy=authority
            if group=="visual":
                # Historical data availability is distinct from visibility of a creative cue.
                policy=re.sub(r"\b(?:data|evidence|reports?|records?|results?) (?:are |is )?visible\b",
                              "",policy,flags=re.I)
            if re.search(CONFLICT[group],policy,re.I) or (group=="prices" and req.objective=="net_value"):
                raise SourceError(group,index,"ambiguous_authority",kinds[term.source_id],term.source_id)
            resolution["quarantined"].append(dict(group=group,index=index,source_id=term.source_id,
                table=table,reason="existing_scope_cap_only" if scope_cap else "observation_without_rule_authority"))
        setattr(terms,group,retained)

    # Only add explicit positive obligations from the actual request. Never infer prices or permissions.
    for sentence in re.split(r"[.!?;\n]",req.question):
        if re.search(r"\b(no|not|never|without|unless|if|avoid|don't|don’t|neither)\b",sentence,re.I):
            continue
        if re.search(r"\b(propose|recommend|design|suggest)\b.{0,100}\b(test|experiment)\b",sentence,re.I):
            flags=["propose"]
            if re.search(r"\b(video|shot|creative|timestamp|image|copy|caption|headline|CTA)\b",sentence,re.I):
                flags.append("creative")
            for flag in flags:
                if not getattr(terms,flag):
                    setattr(terms,flag,True)
                    resolution["intent"].append(dict(field=flag,source_id=req.case_id))
    return terms,resolution


def review_notes(resolution):
    return [f"Review excluded {x['group']}[{x['index']}] from {x['source_id']} ({x['table']} observation)"
            for x in resolution["quarantined"]]+[
            f"Review explicit {x['field']} request missed by model" for x in resolution["intent"]]+[
            f"Review {x['group']}[{x['index']}] citation corrected from {x['original']} to {x['source_id']}"
            for x in resolution.get("rebound",[])]
