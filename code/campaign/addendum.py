"""Deterministic, review-only supplements to a completed decision. Never modify an origin."""
import re
import json
from copy import deepcopy
from .authority import ATTACK
from .briefing import overlap
from .schema import Plan, Request, Creative, Comparison, Ref
from .selection import intervention


def supplement(original):
    t=deepcopy(original)
    q=Request.model_validate_json(json.dumps(t["request"]))
    p=Plan.model_validate(t["plan"])
    p.validate_budget(q)
    data=t["evidence"]
    refs={r.source_id for r in p.evidence_refs_json}
    cited={e.source_id for e in p.creative_recommendations_json}
    peer={r["ad_id"] for r in data["ads"] if r["ad_source"]=="peer"}
    seen={r["delivery"] for r in t["media"] if r.get("description") and r.get("present") is not False}
    notes=[]
    for f in data["peer_deliveries"]:
        did=f["delivery_id"]
        if (did not in seen or did in refs or f["ad_id"] not in peer & cited & refs
                or f["delivery_date"]>str(q.as_of)):
            continue
        refs.add(did)
        p.evidence_refs_json.append(Ref(source_id=did,detail=f"Separate inspected peer flight for "
                                      f"{f['ad_id']} on {f['delivery_date']}."))
        notes.append("Cited inspected peer flight "+did)
    if (intervention(q.question)=="caption" and "peer" not in q.question.lower()
            and not p.creative_recommendations_json and not t["contract"]["slots"]
            and not any(v.status=="proposed" for v in p.comparisons_json)
            and p.allocations_json and not data["peer_deliveries"]
            and re.search(r"\bwhen\b",q.question,re.I)):
        # Only one client-owned, cited, time-ordered instruction may satisfy this narrow request.
        options=[]
        for ad in data["ads"]:
            if ad["ad_source"]!="campaign" or ad["ad_id"] not in refs:
                continue
            for sentence in re.split(r"(?<=[.!?])\s+",ad["ad_copy"] or ""):
                if (overlap(sentence,q.question)>=4 and re.search(r"\b(?:before|after|once)\b",sentence,re.I)
                        and not re.search(r"[$%\d]|discount|cashback|credit|free|guarantee|offer|never|\bnot\b",sentence,re.I)
                        and not ATTACK.search(sentence)):
                    options.append((ad["ad_id"],sentence))
        if len(options)==1:
            source,line=options[0]
            targets=[r for r in p.allocations_json if r.ad_variant_id!=source and r.ad_variant_id in refs
                     and any(ad["ad_id"]==r.ad_variant_id and ad["ad_source"]=="campaign"
                             and line not in (ad["ad_copy"] or "") for ad in data["ads"])]
            if targets:
                target=max(targets,key=lambda r:(r.allocation_usd,r.scope.scope_id,r.ad_variant_id))
                edit=Creative(source_id=source,ad_variant_id=target.ad_variant_id,
                    element="caption",reference=line,proposed_change=f"Subject to approval, test adding “{line}”")
                direction="lower" if q.objective=="cost_per_outcome" else "higher"
                proposal=Comparison(status="proposed",comparison_id=None,
                    arms=["Current caption","Current caption plus "+line],varied=["caption"],
                    held_fixed=["audience","offer","CTA","placement","timing","destination","media","arm spend","window"],
                    decision_rule=f"Randomize disjoint eligible users in {target.scope.scope_id}. Switch only for "
                    f"{direction} settled {q.objective} on {q.success_event} with {q.secondary_metric} "
                    f"{q.secondary_operator} {q.secondary_limit_pct:g}%.")
                t["review_only_candidate"]=dict(edit=edit.model_dump(),proposal=proposal.model_dump(),
                    status="Unapproved. Requires independent model selection. Excluded from plan.")
                notes.append("Deterministic client-copy test proposal. Confirm the intended action and placement.")
    if notes:
        t["review"].extend(notes)
        t["supplement"]=notes
        t["plan"]=p.model_dump(mode="json",exclude_unset=True)
        Plan.model_validate(t["plan"]).validate_budget(q)
    return t
