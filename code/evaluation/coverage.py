"""Independent review of model provenance and observable request obligations."""
from collections import Counter
from decimal import Decimal
import re


def groups(verdicts):
    counts=Counter()
    members={}
    for row in verdicts:
        tags=set()
        for line in row["review"]:
            if line.startswith("Deterministic path"):
                tags.add("offline provenance")
                continue
            for key,pattern in (
                    ("offline provenance","deterministic path|no independent semantic"),
                    ("client coverage","requested analysis|client question|semantic claims|interpretation"),
                    ("commercial","price|setup|commercial|quote|inventory|authority|restriction|capacity"),
                    ("comparison","experiment|comparison|cohort|random|treatment|attribution"),
                    ("creative","creative|ocr|media|cue|visual|footage|timestamp|shot"),
                    ("audio","audio|sound"),
                    ("explanation","reversal|rationale|explanation")):
                if re.search(pattern,line,re.I):
                    tags.add(key)
        if row["review"] and not tags:
            tags.add("other")
        for tag in tags:
            counts[tag]+=1
            members.setdefault(tag,[]).append(row["case_id"])
    return dict(counts=dict(counts),cases=members)


def verify_directive(t,p,expected,flights,alloc,failed,pending):
    if "directive" not in t:
        return
    directive=t["directive"]
    links=t["semantic_binding"]["placements"]
    media=t["media"]
    cited={v["source_id"]:v["detail"] for v in p["evidence_refs_json"]}
    held=set()
    if len(set(links.values()))!=len(links) or set(links.values())!=set(flights):
        failed.append("incomplete semantic delivery namespace")
    def frame(alias,did):
        if not re.fullmatch(r"w(?:0|[1-9]\d*)",alias or "") or int(alias[1:])>=len(media):
            failed.append("unknown frame alias")
            return None
        f=media[int(alias[1:])]
        if f.get("delivery")!=did or not f.get("description"):
            failed.append("wrong observation owner")
        return f
    seen=set()
    for gate in directive["gates"]:
        did=links[gate["placement"]]
        if did in seen:
            failed.append("duplicate approval interpretation")
        seen.add(did)
        flight=flights[did]
        if did not in cited:
            failed.append("missing placement citation")
        if gate["access"]!="clear":
            held.add(did)
            if (flight["scope_id"],flight["ad_id"]) in alloc:
                failed.append("booked contrary to interpreted restriction")
        if gate["witness"]:
            v=frame(gate["witness"],did)
            if v and v["description"] not in cited.get(did,""):
                failed.append("unbound inspection quotation")
        elif gate["access"]=="clear" and gate["reason"]=="required detail visible":
            failed.append("unsupported visual clearance")
    if set(t["visual_blocks"])!=held:
        failed.append("missing blocked placement")
    for did,flight in flights.items():
        key=(flight["scope_id"],flight["ad_id"])
        if key not in alloc:
            continue
        limits=[x for x in expected["ad_limits"] if (x["scope_id"],x["ad_id"])==key
                and max(x["effective_on"],x["reported_on"])<=t["request"]["as_of"]]
        if not limits:
            continue
        authority=max(limits,key=lambda x:(x["effective_on"],x["reported_on"]))
        if did not in seen or authority["limit_id"] not in cited:
            failed.append("funded placement without controlling gate")
        elif re.search("must show|signed trafficking|only cleared render|must retain|must see",authority["reason"],re.I):
            if not any(links[g["placement"]]==did and g["witness"] for g in directive["gates"]):
                failed.append("mandatory placement lacks visual support")
            pending.append("Confirm mandatory content and sequence in original creative "+did)
    edits=p["creative_recommendations_json"]
    if "copy_binding" in t:
        # Separate provenance for a local extractive proposal. Never impute a model choice.
        b=t["copy_binding"]
        q=t["request"]
        source,target,scope,did,line=(b[k] for k in ("source","target","scope","delivery","sentence"))
        ads={v["ad_id"]:v["ad_copy"] or "" for v in t["evidence"]["ads"] if v["ad_source"]=="campaign"}
        proposals=[v for v in p["comparisons_json"] if v["status"]=="proposed"]
        flight=flights.get(did,{})
        if (directive["variable"]!="none" or any(directive[k] is not None for k in ("instruction","source","witness"))
                or b["origin"]!="client_copy" or not re.search(r"\bwhen\b",q["question"],re.I)
                or not re.search(r"testable (?:sentence|copy|caption|headline)",q["question"],re.I)
                or len(edits)!=1 or len(proposals)!=1 or not {source,target,did}<=cited.keys()
                or source==target or (scope,target) not in alloc or target not in ads
                or flight.get("scope_id")!=scope or flight.get("ad_id")!=source
                or flight["delivery_date"]>q["as_of"] or did in held
                or line not in re.split(r"(?<=[.!?])\s+",ads.get(source,""))
                or line not in cited[source] or line.casefold() in ads[target].casefold()
                or not re.search(r"\b(before|after|once)\b",line,re.I)
                or re.search(r"[$%\d]|free|cashback|credit|discount|offer|guarantee",line,re.I)):
            failed.append("unverified extractive intervention")
        else:
            edit=edits[0]
            trial=proposals[0]
            treatment=f"Subject to approval, test adding this sentence to the caption. “{line}”"
            direction="lower" if q["objective"]=="cost_per_outcome" else "higher"
            if (edit["element"]!="caption" or edit["source_id"]!=source or edit["ad_variant_id"]!=target
                    or edit["reference"]!=line or edit["proposed_change"]!=treatment
                    or trial["arms"]!=["Current approved version",treatment] or trial["varied"]!=["caption"]
                    or not {"audience","placement","arm spend","CTA","offer","measurement window"}<=set(trial["held_fixed"])
                    or f"{direction} settled {q['objective']} on {q['success_event']}" not in (trial["decision_rule"] or "")
                    or any(trial.get(k) is not None for k in ("estimated_cost_usd","feasible","fits_budget","fits_deadline","timing"))):
                failed.append("unsupported extractive proposal")
        pending.append("Human review of client-copy intervention omitted by model")
    elif edits:
        did=links[directive["source"]]
        w=directive["witness"]
        for edit in edits:
            if (directive["variable"]!=edit["element"] or not directive["instruction"]
                or directive["instruction"] not in edit["proposed_change"] or did not in cited):
                failed.append("unbound creative instruction")
            if w:
                v=frame(w,did)
                if v and v.get("segment"):
                    if v["segment"]!=edit["source_id"]:
                        failed.append("selected wrong segment")
                    at=re.findall(r"observed at (\d+(?:\.\d+)?) s",edit["proposed_change"])
                    if len(at)!=1 or Decimal(at[0])*1000!=v["ms"]:
                        failed.append("wrong segment instant")
            elif edit["source_id"]!=flights[did]["ad_id"]:
                failed.append("wrong caption source")
        pending.append("Review qualitative edit against mandatory creative and offer")
    if directive["uncertainty"]:
        pending.append("Unresolved commercial or semantic evidence")


def obligations(t,p,expected,failed,pending):
    text=t["request"]["question"]
    minimum=re.findall(r"\bat least\s+([0-9]+)\s+confirmed outcomes\b",text,re.I)
    if len(minimum)==1:
        floor=int(minimum[0])
        funded={(v["scope"]["scope_id"],v["ad_variant_id"]) for v in p["allocations_json"]}
        if t["contract"]["minimum"]!=floor or any(
               (r["scope"]["scope_id"],r["ad_variant_id"]) in funded and (r["qualifying_outcomes"] or 0)<floor
               for r in p["decision_metrics_json"]):
            failed.append("minimum evidence threshold violated")
    comparisons=p["comparisons_json"]
    if expected["ab_tests"]:
        required={r["comparison_id"] for r in expected["ab_tests"]}
        actual={r["comparison_id"] for r in comparisons if r["status"]=="analyzed"}
        if required-actual:
            failed.append("missing recorded comparison")
        for item in comparisons:
            if item["status"]!="analyzed":
                continue
            if len(item["varied"])>1 and re.search(r"\bcaused by\b",item["finding"],re.I):
                failed.append("unsupported single feature attribution")
    if re.search(r"next (?:creative )?(?:edit|test)|follow.up|what to test|controlled test",text,re.I):
        if not any(c["status"]=="proposed" for c in comparisons):
            pending.append("Check whether a proposed experiment is missing")
    if re.search(r"\b(?:footage|video|playback|visual|image|crop|visible|opening shot)\b",text,re.I) and not t["media"]:
        pending.append("Review missing visual inspection for client question")
    if re.search("peer|benchmark",text,re.I) and not re.search("peer|benchmark|comparable",p["rationale"],re.I):
        pending.append("Check peer comparability explanation")
    for field,pattern in (("shared","shared|joint|combined"),("packages","option|package|block"),
                          ("prices","contribution|margin|value"),("partial","range|worst|tolerate")):
        if t["contract"].get(field) and not re.search(pattern,p["rationale"],re.I):
            pending.append("Explain commercial constraint "+field)
