from collections import defaultdict
from dataclasses import dataclass, field
from fractions import Fraction as F
import re
from .schema import Metrics, Value, Guard, cents, Scope
from .terms import current_limits


def check(n, d, op, limit):
    if n is None or not d:
        return None
    return (100*n <= F(str(limit))*d if op == "<=" else 100*n >= F(str(limit))*d)


def snapshot(rows, cutoff, rejected, signed=False, window=None):
    def relevant(r):
        desc = (r.get("measurement_definition") or "").lower()
        if r["reported_on"] > cutoff or re.search(
                r"operational dashboard|dashboard placeholder|planning attribution|\b(?:withdrawn|revoked|unsigned|draft|provisional)\b|not (?:yet )?signed",desc):
            return False
        if signed and not re.search(r"\bsigned\b",desc):
            return False
        return not window or bool(re.search(window,desc))
    eligible = [r for r in rows if relevant(r)]
    if not eligible:
        return None
    date = max(r["reported_on"] for r in eligible)
    latest = [r for r in eligible if r["reported_on"]==date]
    if any(r!=latest[0] for r in latest) or latest[0]["report_id"] in rejected:
        raise ValueError("Ambiguous or rejected controlling report")
    return latest[0]


def unsafe_cohort(method):
    txt = re.sub(r"\b(no overlap|non[- ]?overlapping|without overlap)\b","",method.lower())
    return bool(re.search("overlap|never used|repeat shoppers|unlinked roster|exposed twice",txt))


def bounds(f, u, d, limit):
    if not d or f+u > d:
        raise ValueError("Invalid partial cohort")
    return (100*F(f, d), 100*F(f+u, d),
            max(0, min(u, int(F(str(limit))*d/100)-f)))


def status(row, field):
    if not row:
        return "unavailable"
    if row[field] is None:
        return "pending" if row["settles_on"] else "unavailable"
    return "confirmed"


@dataclass
class Candidate:
    metric: Metrics
    room: int
    unit: int | None
    capacity: int | None
    quote: int | None
    reasons: list[str] = field(default_factory=list)
    selected: list[str] = field(default_factory=list)
    audits: list[dict] = field(default_factory=list)

    @property
    def key(self):
        return self.metric.key

    @property
    def yield_rate(self):
        return F(self.metric.qualifying_outcomes or 0, cents(self.metric.spend_usd) or 1)

    def score(self, objective):
        return self.yield_rate*self.unit-1 if objective == "net_value" else self.yield_rate


def candidates(req, data, contract, visual_blocks, notes):
    cutoff = req.as_of.isoformat()
    reject = {r.source_id for r in contract.reject}
    limits = current_limits(data, cutoff, reject)
    scopes = {s["scope_id"]: s for s in data["case_scopes"]}
    groups = defaultdict(list)
    for f in data["delivery_report"]:
        if f["delivery_date"] <= cutoff:
            groups[f["scope_id"], f["ad_id"]].append(f)
    answers = []
    for key, flights in groups.items():
        sid, ad = key
        scope = scopes[sid]
        ids = sorted(v["delivery_id"] for v in flights)
        limit = limits.get(key, {})
        room = cents(req.budget_usd)
        failures, selected, audits = [], [], []
        if not scope["eligible"]:
            failures.append("ineligible scope")
        if limit:
            selected.append(limit["limit_id"])
            if re.search(r"\b(?:provisional clearance|unsigned|withdrawn|revoked)\b|not signed",limit["reason"],re.I):
                failures.append("placement authority unresolved")
        for cap in (scope["max_spend_usd"], limit.get("max_spend_usd")):
            if cap is not None:
                room = min(room, cents(cap))
        if not room:
            failures.append("zero cap")
        if any(i in visual_blocks or i in reject or ad in reject for i in ids):
            failures.append("placement not cleared")
        if len(ids)>1 and (any(i in {v.source_id for v in contract.nonpoolable} for i in ids)
                or any(unsafe_cohort(r["assignment_method"])
                       for r in data["ab_tests"] if r["delivery_id"] in ids)):
            failures.append("incompatible cohorts")
        outcomes, guards = [], []
        for delivery in ids:
            raw = [r for r in data["outcome_reports"] if r["delivery_id"]==delivery
                   and r["stage"]=="outcome" and r["event"]==req.success_event]
            window = r"\b(?:seven|7)[ -]day" if re.search("latest signed (?:seven|7)[ -]day",req.question,re.I) else None
            out = snapshot(raw, cutoff, reject, "latest signed" in req.question.lower(), window)
            outcomes.append(out)
            def secondary(metric):
                return snapshot([r for r in data["secondary_reports"]
                                 if r["delivery_id"]==delivery and r["metric"]==metric], cutoff, reject)
            guards.append(secondary(req.secondary_metric))
            for rule in contract.audits:
                row = secondary(rule.metric)
                if row:
                    selected.append(row["report_id"])
                    audits.append(row)
                if not row or check(row["numerator"], row["denominator"], rule.operator, rule.limit) is not True:
                    failures.append("additional audit "+rule.metric)
        selected.extend(v["report_id"] for v in outcomes+guards if v)
        spend = sum(cents(v["spend_usd"]) for v in flights)
        def aggregate(rows, field):
            statuses = {status(r, field) for r in rows}
            if "unavailable" in statuses:
                return None, "unavailable"
            if "pending" in statuses:
                return None, "pending"
            return sum(r[field] for r in rows), "confirmed"
        count, ps = aggregate(outcomes, "count")
        num, ss = aggregate(guards, "numerator")
        den, _ = aggregate(guards, "denominator")
        windows = {r["window_days"] for r in guards if r}
        if not den or len(windows)!=1:
            ss, num = "unavailable", None
        if "incompatible cohorts" in failures:
            ps, ss, count, num, den = "unavailable", "unavailable", None, None, None
        passed = check(num, den, req.secondary_operator, req.secondary_limit_pct)
        extra = {}
        partial = next((p for p in contract.partial if p.delivery in ids), None)
        if partial:
            if num is not None or partial.total != den or len(ids)!=1 or req.secondary_operator!="<=":
                raise ValueError("Audit bounds do not match source")
            low, high, tolerance = bounds(partial.failures, partial.unresolved, den, req.secondary_limit_pct)
            ss, num = "partial_window", partial.failures
            passed = high <= F(str(req.secondary_limit_pct))
            extra = dict(best_pct=float(low), worst_pct=float(high), tolerable_additional=tolerance)
        guard = Guard(name=req.secondary_metric, unit="percent", status=ss, numerator=num, denominator=den,
                      value=round(100*num/den, 4) if num is not None and den and not partial else None,
                      operator=req.secondary_operator, limit=req.secondary_limit_pct, meets_limit=passed,
                      window_days=next(iter(windows)) if len(windows)==1 else None, **extra)
        if passed is not True and (contract.mode!="packages" or "historical limits apply" in req.question.lower()):
            failures.append("secondary "+("failed" if passed is False else ss))
        if not count or count < contract.minimum or spend <= 0:
            failures.append("insufficient qualifying evidence")
        effective = [v for v in contract.prices if v.ad==ad and v.scope in (None,sid)]
        if len(effective)>1:
            raise ValueError("Conflicting prices")
        price = effective[0] if effective else None
        unit = price.contribution if price else req.outcome_value_usd
        if unit is not None:
            unit = cents(unit) - (0 if price and price.includes_credit else cents(req.incentive_cost_usd or 0))
        value = None
        if req.objective=="net_value":
            if unit is None:
                failures.append("no signed contribution")
                if ps=="confirmed":
                    ps = "unavailable"
            elif count is not None:
                value = (unit*count-spend)/100
                if value<=0 and contract.mode!="fixed":
                    failures.append("nonpositive value")
        elif req.objective=="max_confirmed_outcomes":
            value = count
        elif count:
            value = round(spend/(100*count), 6)
        elif count==0:
            ps = "unavailable"
        prim = Value(name=req.objective, value=value, unit="count" if req.objective=="max_confirmed_outcomes"
                     else "USD", status=ps)
        cap = limit.get("remaining_capacity")
        if cap is not None and "already included" not in limit["reason"].lower():
            if count and spend and contract.mode not in ("fixed","packages"):
                room = min(room, cap*spend//count)
            if not cap:
                failures.append("capacity closed")
        else:
            cap = None
        quote = limit.get("max_spend_usd")
        m = Metrics(scope=Scope(scope_id=sid), ad_variant_id=ad, delivery_ids=ids,
                    primary=prim, secondary=guard, spend_usd=spend/100, qualifying_outcomes=count)
        answers.append(Candidate(m, room, unit, cap, cents(quote) if quote is not None else None,
                                 failures, selected, audits))
    for table, key in (("outcome_reports","report_id"), ("secondary_reports","report_id"),
                       ("ad_limits","limit_id")):
        for row in data[table]:
            source = row[key]
            if not any(source in c.selected for c in answers):
                notes[source] = ("not yet effective" if row.get("effective_on","")>cutoff
                                 else "excluded by interpretation" if source in reject
                                 else "context, nonqualifying event or displaced snapshot")
    return answers
