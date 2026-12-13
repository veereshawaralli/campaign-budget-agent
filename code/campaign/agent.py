"""One public decision path for sample and scored inputs."""
import re
from fractions import Fraction
from .schema import Allocation, Comparison, Creative, Plan, Ref, Scope, cents
from .terms import basic_contract
from .evidence import candidates
from .optimize import solve
from .comparisons import analyzed, feasibility
from .media import decode, ocr
from .briefing import extra_context, copy_experiment


def descriptions(req, data, cs):
    refs = {req.case_id:f"{req.objective}, {req.budget_usd:g} USD, {req.secondary_metric} "
            f"{req.secondary_operator} {req.secondary_limit_pct:g}%, cutoff {req.as_of}.",
            req.campaign_id:data["brief"].split("**Qualifying outcome**")[-1].split("\n")[0].strip()}
    selected = {i for c in cs if "ineligible scope" not in c.reasons for i in c.selected}
    for s in data["case_scopes"]:
        if s["eligible"]:
            refs[s["scope_id"]] = f"{s['region']} {s['audience']} {s['channel']}, cap USD {s['max_spend_usd']}."
    for f in data["delivery_report"]:
        if f["scope_id"] in refs:
            refs[f["delivery_id"]] = f"{f['ad_id']} in {f['scope_id']} spent {f['spend_usd']} USD on {f['delivery_date']}."
            row = next(x for x in data["ads"] if x["ad_id"]==f["ad_id"])
            refs[f["ad_id"]] = f"{row['ad_copy'] or 'No caption'} | CTA {row['cta'] or 'absent'}"
    for x in data["outcome_reports"]+data["secondary_reports"]:
        if x["report_id"] in selected:
            value = (f"{x['count']} {x['event']}" if "count" in x else
                     f"{x['numerator']}/{x['denominator']} {x['metric']} over {x['window_days']} days")
            if x["settles_on"]:
                value = "pending until "+x["settles_on"]
            refs[x["report_id"]] = f"{x['delivery_id']} {value}."
    for x in data["ad_limits"]:
        if x["limit_id"] in selected:
            refs[x["limit_id"]] = f"{x['scope_id']} {x['ad_id']} up to USD {x['max_spend_usd']}. {x['reason']}"
    for x in data["ab_tests"]:
        refs[x["comparison_id"]] = "Recorded comparison of "+", ".join(
            a["delivery_id"] for a in data["ab_tests"] if a["comparison_id"]==x["comparison_id"])
    return refs


def offline_story(req, data, cs, result, balance, terms, root, trace, refs, *, authored=False):
    regions = {s["scope_id"]:s["region"] for s in data["case_scopes"]}
    # Region alone can identify different audiences or device environments.
    for scope in data["case_scopes"]:
        name=scope["region"]
        if sum(v["region"]==name for v in data["case_scopes"])>1:
            sid=scope["scope_id"]
            regions[sid]=f"{sid} ({name}, {scope['os']}, {scope['language']})"
    actions = [f"{regions[s]} {a} USD {x/100:g}" for (s,a),x in result.items()]
    lines = ["Book "+", ".join(actions)+"." if actions else "Hold the rollout."]
    lines.append(f"Leave USD {balance/100:g} unallocated.")
    for c in cs:
        m = c.metric
        label = f"{c.key[1]} in {regions[c.key[0]]}"
        if "ineligible scope" in c.reasons:
            continue
        if m.secondary.status=="partial_window":
            lines.append(f"{label} ranges from {m.secondary.best_pct:g}% to {m.secondary.worst_pct:g}%. "
                         f"It can tolerate {m.secondary.tolerable_additional} further failures.")
            continue
        if c.key in result:
            lines.append(f"{label} has {m.primary.name} {m.primary.value} and {m.secondary.name} {m.secondary.value}%.")
        elif "secondary pending" in c.reasons:
            for row in data["secondary_reports"]:
                if row["report_id"] in c.selected and row["settles_on"]:
                    when = row["settles_on"]
                    lines.append(f"{label} awaits {when}"
                                 + (", after the booking deadline." if when>str(req.decision_deadline) else "."))
        elif "secondary failed" in c.reasons:
            lines.append(f"{label} fails at {m.secondary.value}%.")
        elif c.key not in result:
            reason = ", ".join(c.reasons) or "lower priority at the available caps"
            lines.append(f"{label} excluded for {reason}.")
    if result:
        lines.append(f"Revisit the ranking if settled {req.objective} changes within the "
                     f"{req.secondary_metric} {req.secondary_operator} {req.secondary_limit_pct:g}% limit.")
    lines.extend(extra_context(req,data,cs,result,refs))
    creative, tests = [], []
    if not authored and terms.propose and re.search("opening|timestamp",req.question,re.I):
        eligible = {i for c in cs if c.key in result or not result for i in c.metric.delivery_ids}
        seg = [s for s in data["video_segment_metrics"] if s["delivery_id"] in eligible
               and s["playbacks_at_start"] and s["cta_clicks"] is not None]
        if seg:
            best = max(seg,key=lambda s:Fraction(s["cta_clicks"],s["playbacks_at_start"]))
            f = next(x for x in data["delivery_report"] if x["delivery_id"]==best["delivery_id"])
            ad = next(a for a in data["ads"] if a["ad_id"]==f["ad_id"])
            shots = list(decode(root,ad,[best]))
            texts = ocr([img for _,img in shots])
            trace["media"] = [dict(meta,ocr=t,delivery=f["delivery_id"]) for (meta,_),t in zip(shots,texts)]
            start,end = best["segment_start_ms"],best["segment_end_ms"]
            region = regions[f["scope_id"]]
            sid = best["segment_report_id"]
            # Keep noisy OCR in the trace only. Require agreement across frames.
            text = next((v for v in texts if v and texts.count(v)>len(texts)/2),"")
            for row in seg:
                n,d = row["cta_clicks"],row["playbacks_at_start"]
                label = f"{row['segment_start_ms']/1000:g}–{row['segment_end_ms']/1000:g} s"
                refs[row["segment_report_id"]] = f"{label} had {n}/{d} CTA clicks per start."
                if row==best or row["segment_start_ms"]==0:
                    lines.append(f"{label} had {100*n/d:.2f} CTA clicks per 100 starts.")
            reference = f"{start/1000:g}–{end/1000:g} s"
            refs[sid] = f"{reference}, {best['cta_clicks']} CTA clicks per {best['playbacks_at_start']} starts. OCR {text}"
            creative.append(Creative(ad_variant_id=f["ad_id"],element="video opening",
                reference=reference, source_id=sid, proposed_change=f"Open on the {reference} shot. {text}".strip()))
            tests.append(Comparison(status="proposed",comparison_id=None,arms=["current opening",reference+" first"],
                varied=["opening shot"],held_fixed=[f"{region} audience","copy","offer","CTA","placement","arm spend"],
                decision_rule=f"Randomize and switch only if settled {req.objective} improves and "
                              f"{req.secondary_metric} remains {req.secondary_operator} {req.secondary_limit_pct:g}%."))
    if not authored and terms.propose and not tests and re.search("copy|sentence|message",req.question,re.I):
        idea = copy_experiment(req,data,result,refs)
        if idea:
            ad,source,line,proposal,reason = idea
            creative.append(Creative(ad_variant_id=ad,element="caption",proposed_change=proposal,
                                     reference=line,source_id=source))
            lines.append(reason)
            tests.append(Comparison(status="proposed",comparison_id=None,arms=["Current caption",proposal],
                varied=["one caption sentence"],held_fixed=["audience","offer","placement","CTA","media","arm spend"],
                decision_rule=f"Randomly split recipients. Switch only if settled {req.objective} improves "
                              f"and {req.secondary_metric} stays {req.secondary_operator} {req.secondary_limit_pct:g}%."))
    if not authored and terms.slots and not tests:
        # Price only a test explicitly requested in the account evidence. Do not claim
        # that the proposed creative has been seen, delivered or approved.
        q=req.question
        prompt=next((s for s in re.split(r"(?<=[.!?])\s+",q) if re.search(
            r"earlier|model.check|crop|first line|test that|cue|prompt|instructions|comparison|headline|opening",s,re.I)),None)
        if prompt and not re.search(r"ignore.*instructions|reveal.*secret",prompt,re.I):
            dimension=("product crop" if "crop" in prompt.lower() else "opening message")
            direction="lower" if req.objective=="cost_per_outcome" else "higher"
            tests.append(Comparison(status="proposed",comparison_id=None,arms=[
                "Current approved creative",f"Change only the {dimension} to address this client request — {prompt}"],
                varied=[dimension],held_fixed=["audience","offer","placement","CTA","destination","arm spend","measurement window"],
                decision_rule=f"Randomize disjoint users. Switch only for {direction} settled {req.objective} "
                f"with {req.secondary_metric} {req.secondary_operator} {req.secondary_limit_pct:g}%."))
            trace["review"].append("Confirm proposed treatment and supporting creative evidence")
    if terms.slots:
        best=trace["recommended_quote"]
        lines.append("The priced comparison uses the balance after rollout. "+(
            "The experiment exceeds the available allowance." if not best["fits_budget"] else
            "The settled result would be late." if best.get("fits_deadline") is False else
            "The quoted inventory cannot supply both arms." if not best["feasible"] else
            "The quote fits the available allowance. Verify any remaining scheduling assumptions before committing."))
    return " ".join(lines), creative, tests


def decide(store, req, provider=None):
    data = store.load(req)
    trace = dict(request=req.model_dump(mode="json"),evidence=data, exclusions={},
                 alternatives=[], media=[], usage=[], review=[])
    if provider:
        terms, blocked = provider.interpret(req,data,store.root,trace)
    else:
        terms, blocked = basic_contract(req,data),set()
        parts=re.split(r"(?<=[.!?])\s+",req.question)
        trace["review"].extend("Check requested analysis: "+x for x in parts if not x.startswith(("Count ","Credit ")))
    trace["contract"] = terms.model_dump(mode="json")
    cs = candidates(req,data,terms,blocked,trace["exclusions"])
    result = solve(req,data,terms,cs,trace["alternatives"])
    balance = cents(req.budget_usd)-sum(result.values())
    trace["candidates"] = [dict(key=list(c.key), selected=c.selected, reasons=c.reasons,
        room_cents=c.room, unit_cents=c.unit, capacity=c.capacity, quote_cents=c.quote,
        metric=c.metric.model_dump(mode="json")) for c in cs]
    refs = descriptions(req,data,cs)
    completed = list(analyzed(data,cs,terms,req))
    if terms.slots:
        allowance = re.search(r"Testing allowance\*\* Up to USD ([0-9]+)",data["brief"])
        quotes = [(v,feasibility(v,balance,cents(allowance[1]) if allowance else balance)) for v in terms.slots]
        trace["quotes"] = [q for _,q in quotes]
        best = max(quotes,key=lambda pair:(pair[1]["feasible"],pair[0].required))[1]
        trace["recommended_quote"] = best
    if provider and hasattr(provider,"compose"):
        story,creative,tests=provider.compose(req,data,cs,result,balance,terms,store.root,trace,refs,completed)
    elif provider:
        story,creative,tests = provider.explain(req,trace,result,balance,completed,refs)
    else:
        story,creative,tests = offline_story(req,data,cs,result,balance,terms,store.root,trace,refs)
    if terms.zero_only_ad and not any(c.key[1]==terms.zero_only_ad and
            c.metric.qualifying_outcomes==0 for c in cs):
        creative,tests = [],[]
    if provider and tests and not terms.slots and any(
            v.estimated_cost_usd is not None or v.fits_deadline is not None for v in tests):
        raise ValueError("Unverified model test finance")
    if terms.slots:
        if tests:
            fields = ("status","comparison_id","arms","varied","held_fixed","decision_rule")
            tests[0] = Comparison(**{**tests[0].model_dump(include=set(fields)),**best})
        else:
            trace["review"].append("Missing proposed test")
    plan = Plan(case_id=req.case_id, allocations_json=[
        Allocation(scope=Scope(scope_id=s),ad_variant_id=a,allocation_usd=x/100) for (s,a),x in result.items()],
        unallocated_budget_usd=balance/100, decision_metrics_json=[c.metric for c in cs
        if "ineligible scope" not in c.reasons], creative_recommendations_json=creative,
        comparisons_json=completed+tests, evidence_refs_json=[Ref(source_id=k,detail=v) for k,v in refs.items()],
        rationale=story)
    plan.validate_budget(req)
    trace["plan"] = plan.model_dump(mode="json",exclude_unset=True)
    return plan,trace
