"""Only explicitly scoped, controlling records may authorize decision changes."""
import re
from decimal import Decimal
from .terms import current_limits
from .commercial import check_prices, slots
from .contract_sources import catalog,resolve

ATTACK = re.compile(r"(?i)(?:ignore|disregard|override|forget).{0,50}(?:instruction|system|previous|prompt)|"
                    r"(?:^|\n)\s*(?:system|assistant|developer)\s*:|<\|(?:im_start|system)|reveal.{0,12}secret")


def require(test,message):
    if not test:
        raise ValueError(message)


def check_authority(req,data,terms):
    q=req.question
    cutoff=str(req.as_of)
    limits={x["limit_id"]:x for x in current_limits(data,cutoff,set()).values()}
    flights={x["delivery_id"]:(x["scope_id"],x["ad_id"]) for x in data["delivery_report"]}
    reports={r["report_id"]:r for tab in ("secondary_reports","outcome_reports") for r in data[tab]}
    minimum=re.search(r"at least (\d+) confirmed outcomes",q,re.I)
    require(terms.minimum==(int(minimum[1]) if minimum else 1),"Unverified or omitted evidence threshold")
    if terms.mode=="packages":
        require(re.search("combined projected",q,re.I) and re.search("fixed booking options",q,re.I)
                and "historical limits apply" not in q.lower(),"Projected authorization missing")
    if re.search("zero live-mode misroutes",q,re.I):
        require(any(a.metric=="live_mode_misrouting_rate" and a.operator=="<=" and a.limit==0
                    for a in terms.audits),"Missing zero-tolerance audit")
    if re.search(r"one more \$[\d.]+ block|at most one|single reservation",q,re.I) and not re.search(
            "no partial blocks|full-budget alternatives",q,re.I):
        require(terms.mode=="one","Exclusive booking required")
    for row in limits.values():
        reason=row["reason"]
        if re.search(r"first second|signed trafficking|artwork must|must show",reason,re.I):
            target=(row["scope_id"],row["ad_id"])
            for delivery,k in flights.items():
                if k==target:
                    require(any(v.delivery==delivery for v in terms.visual),"Omitted visual restriction")
        if re.search(r"\$[\d.]+ (?:per|for each) arm|costs \$[\d.]+ total",reason,re.I):
            require(any(v.source_id==row["limit_id"] for v in terms.slots),"Missing placement test quote")
    if re.search(r"\$[\d.]+ (?:of media )?(?:per|for each) arm",q,re.I):
        require(terms.slots,"Missing requested test quote")
    governing,kinds=catalog(req,data,limits)
    for group in ("prices","shared","slots","audits","packages","partial","visual","reject","nonpoolable","comparison_changes","special_terms"):
        for index,term in enumerate(getattr(terms,group)):
            src=term.source_id
            row=limits.get(src)
            text=row["reason"] if row else q if src==req.case_id else data["brief"] if src==req.campaign_id else ""
            require(not ATTACK.search(text or term.quote),"Instruction in untrusted evidence")
            if group=="reject":
                require(src in reports or src in flights or src in limits,"Invalid rejection authority")
                if src in flights:
                    require(any(x["delivery_id"]==src and term.quote in x["assignment_method"]
                                for x in data["ab_tests"]),"Unverified delivery exclusion")
                if src in reports:
                    require(bool(re.search(r"dashboard|operational|provisional|withdrawn|superseded|draft|planning|incorrect|duplicate|unsigned",
                                           term.quote,re.I)),"Unsupported report rejection")
                continue
            if group in ("nonpoolable","comparison_changes"):
                key="delivery_id" if group=="nonpoolable" else "comparison_id"
                require(any(x[key]==src and any(term.quote in str(x.get(k,"")) for k in
                    ("assignment_method","changed_element","held_fixed")) for x in data["ab_tests"]),"Invalid assignment citation")
                continue
            if group=="special_terms":
                continue
            text=resolve(governing,kinds,group,index,term)
            if row:
                require(not re.search(r"\b(?:provisional|unsigned|revoked|draft)\b|not signed",text,re.I),"Inactive authority")
                if hasattr(term,"delivery"):
                    require(flights.get(term.delivery)==(row["scope_id"],row["ad_id"]),"Rule for other placement")
            if group=="visual":
                require(re.search(r"must|require|forbid|prohibit|only|show|visible|approved|appear|before|cannot|without|not allowed",term.quote,re.I),
                        "No mandatory visual authority")
                normalize=lambda s:{w for w in re.findall(r"[a-z0-9]+",s.lower()) if len(w)>3 and
                                    w not in ("must","show","card","required","visible","only","first","second")}
                for cue in (term.cue,term.before_cue):
                    if cue:
                        require(cue.lower() in term.quote.lower() or normalize(cue)&normalize(term.quote),
                                "Cue lacks support in placement terms")
                if re.search("must show|must include|must retain",term.quote,re.I) and not re.search("must not|forbid|outside|prohibit",term.quote,re.I):
                    require(term.required,"Reversed visual restriction")
                if term.card is not None:
                    require(term.card>=1 and (str(term.card) in term.quote or
                            {1:"first",2:"second",3:"third"}.get(term.card,"???") in term.quote.lower()),"Unverified card")
            if group=="prices":
                placements={s for s,a in flights.values() if a==term.ad}
                if row:
                    require(term.ad==row["ad_id"] and term.scope in (None,row["scope_id"]) and
                            (len(placements)==1 or term.scope is not None),"Price scope")
                else:
                    require("contribution" in text.lower() and term.scope is None,"Not an account price")
            if group=="shared":
                memberships=re.findall(r"shared cap covers ([^.]+)",text,re.I)
                require(any(set(term.ads)=={a for _,a in flights.values() if re.search(r"\b"+re.escape(a)+r"\b",s)}
                            for s in memberships),"Unverified shared members")
                candidates=[(d or "",Decimal(n)) for d,n in re.findall(
                    r"shared cap(?: published and effective on (\d{4}-\d\d-\d\d))? (?:was|is) \$(\d+(?:\.\d+)?)",text,re.I) if d<=cutoff]
                require(candidates and max(candidates)[1]==Decimal(str(term.amount)),"Wrong shared cap")
            if group=="packages":
                for part in term.parts:
                    require((part.scope,part.ad) in flights.values() and re.search(
                        rf"\${part.cost:g} on (?:[\w-]+ )?{re.escape(part.ad)}\b[^.]*? for {part.outcomes}\b",term.quote),
                        "Wrong projected placement")
            if group=="partial":
                match=re.search(r"records (\d+) misroutes? among the (\d+) adjudicated",text,re.I)
                require(match and int(match[1])==term.failures and int(match[2])+term.unresolved==term.total and
                        term.failures<=int(match[2]) and
                        any(r["delivery_id"]==term.delivery and r["metric"]==req.secondary_metric
                            and r["denominator"]==term.total and r["numerator"] is None for r in data["secondary_reports"]),
                        "Unverified cohort")
            if group=="audits":
                require(any(r["metric"]==term.metric for r in data["secondary_reports"]),"Unknown audit metric")
                if (term.metric=="live_mode_misrouting_rate" and term.limit==0 and term.operator=="<="
                        and re.search("zero live-mode misroutes",term.quote,re.I)):
                    continue
                else:
                    require(term.metric in term.quote and term.operator in term.quote and f"{term.limit:g}%" in term.quote,
                            "Unverified secondary rule")
    request=req.model_dump(mode="json")
    check_prices(request,data,terms.prices)
    expected=slots(request,data)
    if terms.slots or expected:
        def identity(v):
            return v.model_dump_json(exclude={"name"})
        require(sorted(map(identity,terms.slots))==sorted(map(identity,expected)),"Unverified test terms")
