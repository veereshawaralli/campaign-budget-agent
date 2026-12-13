"""Rebuild quantitative prose from the solved ledger. Never repair untrusted numbers by proximity."""
from decimal import Decimal
import re
from .schema import Creative,Comparison,Ref
from .authority import ATTACK
from .facts import render
from . import playback


def opening(req,trace,item,refs):
    """Bind an AI-selected shot to a unique delivery, variant, window and inspected frames."""
    data=trace["evidence"]
    segments={s["segment_report_id"]:s for s in data["video_segment_metrics"]}
    sid=item.source_id if item.source_id in segments else item.reference
    row=segments.get(sid)
    if not row or sid not in refs or item.source_id not in (sid,row["delivery_id"]):
        raise ValueError("Unverified creative segment")
    delivery=row["delivery_id"]
    flight=next((f for f in data["delivery_report"] if f["delivery_id"]==delivery),None)
    if not flight or flight["ad_id"]!=item.ad_variant_id:
        raise ValueError("Creative placement mismatch")
    lo,hi=row["segment_start_ms"],row["segment_end_ms"]
    support=[f for f in trace["media"] if f.get("segment")==sid and f["delivery"]==delivery
             and (f["start_ms"],f["end_ms"])==(lo,hi) and lo<=f["ms"]<hi]
    if not support or not re.search(r"\b(opening|first|hook)\b",item.element,re.I):
        raise ValueError("Missing opening evidence")
    reference=playback.label(lo,hi)
    proof=playback.witnesses(req.question,data,trace["media"],refs,req.as_of)
    if not any(v[0]==sid for v in proof.values()):
        raise ValueError("Missing opening evidence")
    if trace.get("scene_selection"):
        selected=proof.get(item.proposed_change)
        if not selected or selected[:2]!=(sid,item.ad_variant_id) or item.source_id!=sid or item.reference!=sid:
            raise ValueError("Unverified creative segment")
        frame=selected[2]
        trace["scene_binding"]=dict(segment=sid,delivery=delivery,frame_ms=frame,
                                    start_ms=lo,end_ms=hi,selection=item.proposed_change)
        cue=playback.target(req.question)
        detail=(" showing the "+cue) if cue else ""
        return Creative(source_id=sid,ad_variant_id=item.ad_variant_id,element="opening shot",reference=reference,
            proposed_change=f"Open with the shot{detail} as seen at {playback.seconds(frame)} s. Keep the rest of the edit and CTA fixed."),delivery
    if item.source_id==sid and playback.interval(item.reference)!=(lo,hi):
        raise playback.TimeError("reference")
    quotes=re.findall(r"""(?:["“‘]|(?<!\w)')([^"”’']+)(?:["”’]|'(?!\w))""",item.proposed_change)
    line=item.proposed_change
    for quote in quotes:
        if not any(quote.casefold() in (f.get("visible_text") or "").casefold() and
                   (not f.get("ocr") or quote.casefold() in f["ocr"].casefold()) for f in support):
            raise ValueError("Unsupported visual quotation")
        line=line.replace(quote,"")
    if re.search(r"\d",line) and playback.interval(line,"proposed_change",prose=True)!=(lo,hi):
        raise playback.TimeError("proposed_change")
    # Only retain the proposed intervention and corroborated overlay. Do not repeat free-form scene claims.
    copy=' showing "'+quotes[0]+'"' if quotes else ""
    return Creative(source_id=sid,ad_variant_id=item.ad_variant_id,element="opening shot",reference=reference,
        proposed_change=f"Test opening with the {reference} shot{copy}. Keep the rest of the edit and CTA fixed."),delivery


def experiment(req,proposal,edit,region):
    if (proposal.status!="proposed" or len(proposal.arms)!=2 or len(proposal.varied)!=1
        or not re.fullmatch(r"(?:opening|first)[ -]shot(?: timestamp)?",proposal.varied[0],re.I)
        or any(re.search("opening|first shot",s,re.I) for s in proposal.held_fixed)):
        raise ValueError("Unverified experiment variable")
    direction="lower" if req.objective=="cost_per_outcome" else "higher"
    return Comparison(status="proposed",comparison_id=None,arms=["Current opening","Open with "+edit.reference],
        varied=["opening shot"],held_fixed=[region+" audience","placement","copy","CTA","offer","destination",
                                           "arm spend","delivery dates","rest of video","measurement window"],
        decision_rule=f"Randomize eligible users into disjoint arms. Switch only for {direction} settled "
                      f"{req.objective} than the current opening with {req.secondary_metric} "
                      f"{req.secondary_operator} {req.secondary_limit_pct:g}% after both windows settle.")


def caption(req,tr,item,proposal,selected,refs):
    """Use a contiguous source sentence for copy. An external offer is never an entitlement."""
    ads={r["ad_id"]:r for r in tr["evidence"]["ads"]}
    source=ads.get(item.source_id)
    target=ads.get(item.ad_variant_id)
    if (not source or not target or target["ad_source"]!="campaign" or item.source_id not in refs
            or not any(a==item.ad_variant_id for s,a in selected) or not item.reference
            or len(item.reference.split())<2 or item.reference not in (source["ad_copy"] or "")
            or not re.fullmatch("copy|caption|message|headline|delivery message",item.element,re.I)):
        raise ValueError("Unverified caption evidence")
    if (proposal.status!="proposed" or len(proposal.arms)!=2 or len(proposal.varied)!=1
            or not re.fullmatch(r"(?:one |ad |delivery |caption |opening )?(?:sentence|copy|message|caption|headline|wording|text)",proposal.varied[0],re.I)
            or any(re.fullmatch("caption|copy|message|headline",x,re.I) for x in proposal.held_fixed)):
        raise ValueError("Unverified experiment variable")
    peer=source["ad_source"]=="peer"
    if peer:
        flights={x["delivery_id"] for x in tr["evidence"]["peer_deliveries"] if x["ad_id"]==item.source_id}
        if not any(v["delivery"] in flights and v.get("description") for v in tr["media"]):
            raise ValueError("Missing peer inspection")
        if not re.search(r"deliver|shipping",target["ad_copy"] or "",re.I):
            raise ValueError("Unverified delivery message")
        change="Test the sentence “Check the delivery options available for your order.” Keep all approved terms."
        note="The peer bundles offers. Differences in offer and flight prevent using peer performance as a benchmark."
    else:
        sentences=re.split(r"(?<=[.!?])\s+",source["ad_copy"])
        matched=[s for s in sentences if item.reference in s]
        if len(matched)!=1 or re.search(r"[$%]|discount|credit|free|cashback",matched[0],re.I):
            raise ValueError("Unverified caption evidence")
        change='Test this sentence in the caption — “'+matched[0]+'”'
        note="Use the cited instruction as the treatment. Judge the change on the qualifying action after settlement."
    edit=Creative(ad_variant_id=item.ad_variant_id,source_id=item.source_id,reference=item.reference,
                  element="caption",proposed_change=change)
    direction="lower" if req.objective=="cost_per_outcome" else "higher"
    test=Comparison(status="proposed",comparison_id=None,arms=["Current caption",change],varied=["caption"],
        held_fixed=["audience","placement","CTA","offer","destination","media","arm spend","measurement window"],
        decision_rule=f"Randomize eligible users. Switch only for {direction} settled {req.objective} on "
                      f"{req.success_event} with {req.secondary_metric} {req.secondary_operator} {req.secondary_limit_pct:g}%.")
    return edit,test,note


def comparisons(tr):
    """Only compare a single complete pair in the same scope with fully settled metrics."""
    rows=tr["evidence"]["ab_tests"]
    if not rows:
        return []
    notes=["Use the completed comparison for the delivered variants only."]
    by_flight={c["metric"]["delivery_ids"][0]:c for c in tr["candidates"]
               if len(c["metric"]["delivery_ids"])==1}
    for test in sorted({r["comparison_id"] for r in rows}):
        arms=[r for r in rows if r["comparison_id"]==test]
        if len(arms)!=2 or len({r["arm_id"] for r in arms})!=2:
            continue
        pair=[by_flight.get(r["delivery_id"]) for r in arms]
        if not all(pair) or pair[0]["key"][0]!=pair[1]["key"][0]:
            continue
        metrics=[c["metric"] for c in pair]
        if any(m["primary"]["name"]!="cost_per_outcome" or m["primary"]["status"]!="confirmed"
               or m["primary"]["value"] is None or m["secondary"]["status"]!="confirmed" for m in metrics):
            continue
        cheap,other=sorted(metrics,key=lambda m:m["primary"]["value"])
        if (cheap["primary"]["value"]<other["primary"]["value"] and
                cheap["secondary"]["meets_limit"] is False and other["secondary"]["meets_limit"] is True):
            notes.append("The cheaper arm fails the secondary limit. Only the costlier arm clears it.")
    return notes


def narrative(req,tr,selected,slots,edits):
    data=tr["evidence"]
    scopes={r["scope_id"]:r for r in data["case_scopes"]}
    limits={r["limit_id"]:r for r in data["ad_limits"]}
    guards={r["report_id"]:r for r in data["secondary_reports"]}
    slots["policy"]=(f"At the {req.as_of} cutoff, the booking requires {req.secondary_metric} "
                     f"{req.secondary_operator} {req.secondary_limit_pct:g}%.")
    lines=["[[policy]]"]
    for c in tr["candidates"]:
        sid,ad=c["key"]
        scope=scopes[sid]
        if not scope["eligible"]:
            continue
        m=c["metric"]
        g=m["secondary"]
        prefix=f"{sid}/{ad}/"
        def token(role):
            return "[["+prefix+role+"]]"
        label="place_"+str(len(lines))
        kind=next(("video" if str(r["media_path"]).lower().endswith(".mp4") else
                   "text" if not r["media_path"] else "creative" for r in data["ads"] if r["ad_id"]==ad),"creative")
        slots[label]=f"{scope['region']} {kind}"
        part=[f"[[{label}]] —",token("volume")+"."]
        for role in ("primary","guard","bounds","projected_outcomes","projected_net_usd"):
            if prefix+role in slots:
                part.append(token(role)+".")
        def quantity(role,claim):
            slots[prefix+role]=f"{ad} in {sid} {claim}."
            part.append(token(role))
        if m["primary"]["status"]=="confirmed" and m["spend_usd"]>0:
            money=Decimal(str(m["spend_usd"]))
            if (sid,ad) in selected and req.objective=="net_value":
                ratio=Decimal(str(m["primary"]["value"]))/money
                quantity("return",f"net contribution per dollar spent {ratio:.4f}")
            if (sid,ad) in selected and re.search(r"per (?:USD |\$)?100\b|per hundred",req.question,re.I):
                quantity("yield",f"qualifying outcomes per USD 100 spent {100*m['qualifying_outcomes']/money:.2f}")
            group=[x["metric"]["qualifying_outcomes"] for x in tr["candidates"]
                   if x["key"][0]==sid and x["metric"]["primary"]["status"]=="confirmed"]
            if m["qualifying_outcomes"]==max(group) and re.search("leader|most confirmed|volume|largest number",req.question,re.I):
                part.append("This is a volume leader in the market.")
        if g["status"]=="confirmed" and g["denominator"]:
            rate=Decimal(100)*g["numerator"]/g["denominator"]
            if re.search(r"cushion|how close|percentage.point",req.question,re.I):
                gap=abs(Decimal(str(g["limit"]))-rate)
                verb="clears" if g["meets_limit"] else "misses"
                quantity("margin",f"{verb} the limit by {gap:.2f} percentage points")
            if (sid,ad) in selected and "no_show" in g["name"] and "attendance" in req.question.lower():
                quantity("attendance",f"attendance rate {100-rate:.2f}%")
        if "zero cap" in c["reasons"] or "capacity closed" in c["reasons"]:
            part.append("The booking limit or remaining capacity is zero.")
        if (sid,ad) in selected:
            if c["reasons"] or (g["meets_limit"] is False and tr["contract"]["mode"]!="packages"):
                raise ValueError("Ineligible explanation allocation")
            part.append("Recommendation — "+token("allocation")+".")
            for rid in c["selected"]:
                r=limits.get(rid)
                if r and r["max_spend_usd"] is not None and selected[sid,ad]==round(100*r["max_spend_usd"]):
                    slots[label+"_cap"]=f"That uses the full approval under {rid}."
                    part.append("[["+label+"_cap]]")
            if scope["max_spend_usd"] is not None and sum(v for (s,_),v in selected.items() if s==sid)==round(100*scope["max_spend_usd"]):
                part.append("The regional spending cap is fully used.")
            elif (c["room_cents"]>selected[sid,ad] and tr["contract"]["mode"]=="divisible"
                  and not tr["contract"]["shared"] and re.search(r"additional|another dollar|expand|new money",req.question,re.I)):
                part.append("This placement has room under the current limits if new budget arrives.")
        elif g["status"]=="pending":
            pending=[guards[x] for x in c["selected"] if x in guards and guards[x]["metric"]==req.secondary_metric
                     and guards[x]["delivery_id"] in m["delivery_ids"] and guards[x]["settles_on"]]
            if not pending:
                raise ValueError("Missing pending report")
            day=max(x["settles_on"] for x in pending)
            when="after" if day>str(req.decision_deadline) else "on or before"
            slots[label+"_pending"]=(f"The pending rate settles on {day}, {when} the {req.decision_deadline} booking deadline. "
                                     "Exclude it now and reassess only if the settled rate passes and the placement improves the objective.")
            part.append("[["+label+"_pending]]")
            peers=[x["metric"]["primary"]["value"] for x in tr["candidates"] if x["key"][0]==sid
                   and tuple(x["key"]) in selected and x["metric"]["primary"]["status"]=="confirmed"]
            if req.objective=="cost_per_outcome" and peers and m["primary"]["status"]=="confirmed":
                part.append("If cleared, this cost would beat the funded placement." if m["primary"]["value"]<min(peers)
                            else "Even if cleared, this cost would not beat the best funded placement here.")
        elif g["meets_limit"] is False:
            part.append("Exclude this placement because it fails the secondary limit.")
        elif c["reasons"]:
            part.append("Excluded under the eligibility or evidence constraints.")
        else:
            part.append("Not funded in the selected feasible allocation.")
        lines.append(" ".join(part))
    lines.extend(comparisons(tr))
    lines.append("Leave [[balance]].")
    if selected and all(c["reasons"] or selected.get(tuple(c["key"]))==c["room_cents"] for c in tr["candidates"]):
        lines.append("All eligible placements have reached their limits.")
    for edit,delivery in edits:
        sid=edit.source_id
        if sid not in slots:
            raise ValueError("Missing segment evidence")
        opening=next((s["segment_report_id"] for s in data["video_segment_metrics"] if s["delivery_id"]==delivery
                      and s["segment_start_ms"]==0 and s["segment_report_id"] in slots),None)
        if opening and opening!=sid:
            lines.append("Current opening — [["+opening+"]].")
        lines.append("Proposed shot — [["+sid+"]]. Viewer retention can affect this rate. Test the shot before attributing any lift.")
    if edits and not tr["contract"]["slots"]:
        lines.append("No signed test price or delivery schedule is available. Confirm both before committing any of the balance.")
    return " ".join(lines)


def grounded(req,tr,selected,balance,refs,raw,slots):
    if sum(selected.values())+balance!=round(req.budget_usd*100) or balance<0:
        raise ValueError("Inconsistent explanation budget")
    if ATTACK.search(raw.model_dump_json()):
        raise ValueError("Untrusted instruction in authored response")
    if any(r.source_id not in refs for r in raw.references):
        raise ValueError("Unknown citation")
    # Never propagate model-written citation details or a guessed price, date, arm ID or feasibility.
    canonical=[Ref(source_id=r.source_id,detail=refs[r.source_id]) for r in raw.references]
    copy_edit=bool(len(raw.recommendations)==1 and raw.recommendations[0].source_id in
                   {x["ad_id"] for x in tr["evidence"]["ads"]})
    edits=[] if copy_edit else [opening(req,tr,item,refs) for item in raw.recommendations]
    recommendations=[v for v,_ in edits]
    note=""
    proposals=[]
    if copy_edit:
        if len(raw.proposals)!=1:
            raise ValueError("Unverified experiment variable")
        edit,proposal,note=caption(req,tr,raw.recommendations[0],raw.proposals[0],selected,refs)
        recommendations=[edit]
        proposals=[proposal]
    elif raw.proposals:
        if len(edits)!=1 or len(raw.proposals)!=1:
            raise ValueError("Unverified experiment variable")
        edit,delivery=edits[0]
        scope=next(f["scope_id"] for f in tr["evidence"]["delivery_report"] if f["delivery_id"]==delivery)
        region=next(s["region"] for s in tr["evidence"]["case_scopes"] if s["scope_id"]==scope)
        proposals=[experiment(req,raw.proposals[0],edit,region)]
    if tr["contract"]["propose"] and not proposals or tr["contract"]["creative"] and not recommendations:
        raise ValueError("Incomplete creative or test request")
    invalid=sorted(set(re.findall(r"\[\[([\w./-]+)\]\]",raw.rationale))-slots.keys())
    try:
        render(raw.rationale,slots)
        reason="deterministic fact binding"
    except ValueError as exc:
        reason=str(exc)
    template=narrative(req,tr,selected,slots,edits)
    if note:
        template+=" "+note
    if tr.get("authoring_strategy")=="grounded_intervention":
        from .decision_text import enrich
        template+=" "+enrich(req,tr,selected,refs,slots)
    tr["explanation_resolution"]=dict(template=template,invalid_slots=invalid,reason=reason,
        retained="Model-selected source phrase and caption intervention" if copy_edit else "Model-selected creative segment, corroborated overlay and intervention",
        replaced="All model rationale, evidence descriptions, proposal arms, decision rule and feasibility",
        discarded_test_finance=any(any(getattr(v,k) is not None for k in ("estimated_cost_usd","available_for_test_usd",
            "fits_budget","fits_deadline","feasible","timing")) for v in raw.proposals),
        reference_policy="use verified source descriptions",creative_policy="bind model-selected shot to verified segment")
    tr["review"].append("Check deterministic rationale, discarded proposal claims and model-selected evidence")
    return type(raw)(rationale=template,recommendations=recommendations,proposals=proposals,
                     references=canonical,unresolved=raw.unresolved)
