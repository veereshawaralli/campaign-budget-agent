from collections import defaultdict
from datetime import timedelta
import re
from .evidence import unsafe_cohort
from .schema import Comparison, cents


def feasibility(slot, balance, allowance):
    if (slot.total_media is None)==(slot.per_arm is None):
        raise ValueError("Choose one quote basis")
    cost = (cents(slot.total_media) if slot.total_media is not None else 2*cents(slot.per_arm))+cents(slot.setup)
    inventory = slot.available is None or slot.required<=slot.available
    inventory = inventory and not (slot.daily==0 and slot.required>0)
    duration = (slot.required+slot.daily-1)//slot.daily if slot.daily else None
    end = (slot.start+timedelta(days=duration+slot.review_days)
           if slot.start and duration is not None else None)
    time_ok = (end is not None and end<=slot.result_by) if slot.result_by else None
    budget_ok = cost<=min(balance, allowance)
    info = f"{slot.name}, {slot.required} needed per arm, inventory sufficient={inventory}"
    if end:
        info += f", {duration} delivery days and {slot.review_days} review days, result {end}"
    if slot.result_by:
        info += f", required by {slot.result_by}"
    return dict(estimated_cost_usd=cost/100, available_for_test_usd=balance/100,
                fits_budget=budget_ok, feasible=budget_ok and inventory and time_ok is not False,
                timing=info, **({"fits_deadline":time_ok} if time_ok is not None else {}))


def analyzed(data, candidates, terms, req=None):
    tests = defaultdict(lambda:defaultdict(list))
    for row in data["ab_tests"]:
        tests[row["comparison_id"]][row["arm_id"]].append(row)
    flights = {v["delivery_id"]:v for v in data["delivery_report"]}
    ads = {v["ad_id"]:v for v in data["ads"]}
    by_id = {i:c for c in candidates for i in c.metric.delivery_ids}
    blocked = {v.source_id for v in terms.nonpoolable}
    for test, arms in tests.items():
        dim, findings, caution = defaultdict(set), [], False
        members = [x["delivery_id"] for rows in arms.values() for x in rows]
        if len(set(members))!=len(members):
            raise ValueError("Repeated exposure across comparison rows")
        for arm, rows in sorted(arms.items()):
            ids = sorted(r["delivery_id"] for r in rows)
            for r in rows:
                method = r["assignment_method"].lower()
                if (not re.search(r"\brandom(?:ly|i[zs]ed|i[zs]ation)?\b",method) or
                        re.search(r"\b(?:not|non|self.select|opt.in|unlinked|excluded)\b",method)
                        or unsafe_cohort(method)):
                    caution = True
                for change in re.findall(r"\b(offer|destination|language|audience|price|placement)\s+(?:also )?(?:changed|differed)",r.get("changed_element",""),re.I):
                    dim[change.lower()].update(["changed","control"])
                    caution = True
            spend = 0
            for i in ids:
                f = flights[i]
                ad = ads[f["ad_id"]]
                scope = next(s for s in data["case_scopes"] if s["scope_id"]==f["scope_id"])
                for name in ("audience","language","region","platform","channel","device","os","age_band"):
                    dim[name].add(scope[name])
                dim["copy"].add(ad["ad_copy"])
                dim["CTA"].add(ad["cta"])
                dim["attachment"].add(ad["media_path"] or "text only")
                ranges = sorted((v["segment_start_ms"],v["segment_end_ms"]) for v in data["video_segment_metrics"]
                                if v["delivery_id"]==i)
                if ranges:
                    dim["observed video windows"].add(tuple(ranges))
                dim["date"].add(f["delivery_date"])
                spend += cents(f["spend_usd"])
            dim["arm spend"].add(spend)
            c = by_id[ids[0]]
            m = c.metric
            if ids != m.delivery_ids or "incompatible cohorts" in c.reasons or blocked.intersection(ids):
                findings.append(f"{arm} {ids} cannot be pooled safely.")
                if req:
                    from .evidence import candidates as reconstruct
                    for delivery in ids:
                        part = reconstruct(req,dict(data,delivery_report=[flights[delivery]]),terms,set(),{})[0].metric
                        s = part.secondary
                        findings.append(f"{delivery} USD {part.spend_usd:g}, {part.qualifying_outcomes} outcomes, "
                            f"{part.primary.name} {part.primary.value} ({part.primary.status}), "
                            f"{s.name} {s.numerator}/{s.denominator} ({s.status}, passes={s.meets_limit}).")
                caution = True
                continue
            s = m.secondary
            if m.primary.status!="confirmed" or s.status!="confirmed":
                caution = True
            dim["measurement window"].add(s.window_days)
            findings.append(f"{arm} {ids} {m.ad_variant_id} spent {m.spend_usd:g} USD for "
                f"{m.qualifying_outcomes} outcomes, {m.primary.name}={m.primary.value} ({m.primary.status}), "
                f"{s.name} {s.numerator}/{s.denominator} = {s.value}% ({s.status}, passes={s.meets_limit}).")
        changes = [k for k,v in dim.items() if len(v)>1]
        changes += [v.quote for v in terms.comparison_changes if v.source_id==test]
        fixed = [k for k,v in dim.items() if len(v)==1 and None not in v and k!="observed video windows"]
        if "attachment" in changes and "text only" in dim["attachment"]:
            changes[changes.index("attachment")] = "media attached versus text only"
        if len(changes)!=1 or caution:
            findings.append("Do not attribute the result to a single feature.")
        else:
            findings.append("Use the delivered variants as the comparison.")
        yield Comparison(status="analyzed",comparison_id=test,arms=sorted(arms),
                         varied=changes or ["treatment unverified"],held_fixed=fixed,
                         finding=" ".join(findings))
