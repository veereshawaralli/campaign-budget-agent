"""Deterministic post-solve prose. Decisions and creative source selection stay upstream."""
from decimal import Decimal as D
import re
from .authority import ATTACK
from .facts import facts,render
from .authoring import narrative


def needs_author(question,terms):
    # A model may identify an additional creative obligation not literally named in the request.
    # An existing comparison's variable is evidence, not itself a request for new copy.
    question=re.sub(r"(\b(?:compare|evaluate|analyze|assess)\b[^.!?]{0,50}?)\bcaption(?= (?:arms|variants)\b)",
                    r"\1",question,flags=re.I)
    return bool(terms.get("creative") or terms.get("propose") or terms.get("slots") or
                re.search(r"\b(?:testable|experiment|peer|timestamp|opening|rewrite|caption|"
                          r"visible|keep showing|revise|recommend an edit|propose|write a|future test|"
                          r"(?:test|change|edit|design|try) (?:the |a )?(?:next |new )?creative|a/b test)\b",question,re.I))


def enrich(req,tr,selected,refs,slots):
    data=tr["evidence"]
    booked=[c for c in tr["candidates"] if tuple(c["key"]) in selected]
    q=req.question
    lines=[]
    def bind(key,value):
        if ATTACK.search(value) or "[[" in value or "]]" in value:
            raise ValueError("Unsafe evidence fragment")
        slots[key]=value
        lines.append("[["+key+"]]")
    if booked and re.search(r"\bcombined\b",q,re.I):
        guards=[c["metric"]["secondary"] for c in booked]
        if (all(g["status"]=="confirmed" and g["denominator"] for g in guards)
                and len({g["window_days"] for g in guards})==1
                and all(c["metric"]["primary"]["status"]=="confirmed" for c in booked)):
            n=sum(g["numerator"] for g in guards)
            den=sum(g["denominator"] for g in guards)
            count=sum(c["metric"]["qualifying_outcomes"] for c in booked)
            bind("combined_guard",f"Funded cohorts had {count} qualifying outcomes and {n}/{den} "
                 f"for {req.secondary_metric} ({D(100)*n/den:.2f}%).")
    if booked and tr["contract"]["mode"]=="divisible":
        def priority(c):
            m=c["metric"]
            value=m["primary"]["value"] if req.objective=="net_value" else m["qualifying_outcomes"]
            return -D(str(value))/D(str(m["spend_usd"])),tuple(c["key"])
        if len(booked)>1:
            order=sorted(booked,key=priority)
            bind("priority","Reserve in this order by observed return per dollar, respecting each limit — "+
                 ", then ".join(c["key"][1]+" in "+c["key"][0] for c in order)+".")
    if req.objective=="cost_per_outcome" and len(booked)>1 and re.search(r"combined|across|together|one cost",q,re.I):
        groups={}
        for c in booked:
            groups.setdefault(c["key"][1],[]).append(c["metric"])
        for ad,metrics in groups.items():
            if len(metrics)<2 or any(m["primary"]["status"]!="confirmed" for m in metrics):
                continue
            units=sum(m["qualifying_outcomes"] for m in metrics)
            spend=sum(D(str(m["spend_usd"])) for m in metrics)
            if units:
                bind("pool_"+ad,f"Combined {ad} delivered {units} qualifying outcomes on USD {spend:.2f}, USD {spend/units:.2f} each.")
    if re.search(r"\bfunnel|form.submission|order starts|install chart|sign.ups?|ranks ads by installs",q,re.I):
        linked={i for c in (tr["candidates"] if "most installs" in q.lower() else booked)
                if "ineligible scope" not in c["reasons"] for i in c["metric"]["delivery_ids"]}
        for row in data["outcome_reports"]:
            if row["stage"]!="funnel" or row["delivery_id"] not in linked or row["reported_on"]>str(req.as_of):
                continue
            group=[r for r in data["outcome_reports"] if r["stage"]=="funnel" and r["delivery_id"]==row["delivery_id"]
                   and r["event"]==row["event"] and r["reported_on"]<=str(req.as_of)]
            if (row["count"] is None or row["settles_on"] or row["reported_on"]!=max(x["reported_on"] for x in group)
                    or sum(x["reported_on"]==row["reported_on"] for x in group)!=1):
                continue
            detail=f"{row['delivery_id']} recorded {row['count']} {row['event']}."
            refs[row["report_id"]]=detail
            bind("funnel_"+row["report_id"],detail)
            c=next((c for c in booked if c["metric"]["delivery_ids"]==[row["delivery_id"]]),None)
            if c and re.search("share|conversion",q,re.I) and row["count"] and c["metric"]["qualifying_outcomes"] is not None:
                ratio=D(100)*c["metric"]["qualifying_outcomes"]/row["count"]
                bind("conversion_"+row["report_id"],f"{row['delivery_id']} qualifying share of {row['event']} was {ratio:.2f}%.")
        lines.append("Funnel events describe an earlier step. Only confirmed qualifying outcomes enter the acquisition cost.")
    if tr["contract"]["shared"]:
        for term in tr["contract"]["shared"]:
            refs.setdefault(term["source_id"],term["quote"])
        lines.append("The shared limit applies to the sum of the covered bookings.")
    mode=tr["contract"]["mode"]
    if mode=="fixed":
        lines.append("Book only whole reservations. Compare projected whole outcomes after capacity limits.")
    elif mode=="one":
        lines.append("Only one alternative may be booked.")
    elif mode=="packages":
        lines.append("Compare signed projections as complete packages and check the combined secondary limit.")
        for opt in tr["contract"]["packages"]:
            refs.setdefault(opt["source_id"],opt["quote"])
    if tr["contract"]["partial"]:
        lines.append("Use the worst end of the verified range. Reconsider if the settled rate crosses the required limit.")
    if re.search(r"archive|overseas|historic|audience|ineligible",q,re.I):
        for c in tr["candidates"]:
            m=c["metric"]
            if "ineligible scope" not in c["reasons"] or m["primary"]["status"]!="confirmed":
                continue
            sid,ad=c["key"]
            scope=next(x for x in data["case_scopes"] if x["scope_id"]==sid)
            refs[sid]="Ineligible scope for this rollout."
            for flight in data["delivery_report"]:
                if flight["delivery_id"] in m["delivery_ids"]:
                    refs[flight["delivery_id"]]=f"{ad} in {sid}, excluded audience."
            for r in data["outcome_reports"]:
                if r["report_id"] in c["selected"]:
                    refs[r["report_id"]]=f"{r['delivery_id']} recorded {r['count']} {r['event']}."
            bind("archive_"+sid+"_"+ad,f"{scope['region']} {ad} in {sid} had {m['qualifying_outcomes']} outcomes in an ineligible audience.")
    if any(c["metric"]["secondary"]["numerator"]==0 for c in tr["candidates"]):
        lines.append("A confirmed zero is measured evidence. A blank cannot establish compliance.")
    if any(c["metric"]["secondary"]["status"]=="unavailable" for c in tr["candidates"]):
        lines.append("Missing secondary evidence prevents clearance until a compatible report arrives.")
    if data["ab_tests"]:
        lines.append("Check the recorded arm differences and settlement before attributing a change to any single feature.")
    if not selected:
        lines.append("Hold the budget until a feasible positive booking is supported.")
    else:
        lines.append("Revisit the allocation if settled results change the ranking or an applicable limit changes.")
    return " ".join(lines)


def local_explanation(req,tr,selected,balance,refs):
    if needs_author(req.question,tr["contract"]):
        raise ValueError("Creative or experiment author required")
    if sum(selected.values())+balance!=round(req.budget_usd*100) or balance<0:
        raise ValueError("Inconsistent explanation budget")
    slots=facts(tr,selected,balance)
    template=narrative(req,tr,selected,slots,[])+" "+enrich(req,tr,selected,refs,slots)
    tr["explanation_resolution"]=dict(template=template,mode="deterministic",invalid_slots=[],
        reason="Structured quantitative request without new creative or proposed test")
    tr["fact_slots"]={k:v for k,v in slots.items() if "[["+k+"]]" in template}
    tr["review"].append("Verify coverage of client questions in deterministic explanation")
    return render(template,slots),[],[]
