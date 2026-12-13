"""Integer cents, exact marginal returns, enumerated exclusive bookings."""
from itertools import combinations
from fractions import Fraction as F
from .schema import Guard, cents
from .evidence import check


def constraints(req, data, terms, candidates):
    keys = {c.key for c in candidates}
    caps = [(keys, cents(req.budget_usd))]
    for s in data["case_scopes"]:
        if s["max_spend_usd"] is not None:
            caps.append(({k for k in keys if k[0]==s["scope_id"]}, cents(s["max_spend_usd"])))
    for cap in terms.shared:
        caps.append(({k for k in keys if k[1] in cap.ads}, cents(cap.amount)))
    return [(group, v) for group, v in caps if group]


def divisible(items, caps, objective):
    # Branch over cents only for crossing constraints. The unconstrained
    # fractional knapsack bound is exact for the relaxation used to prune.
    order = sorted(items, key=lambda c: (-c.score(objective), c.key))
    crossing = any(a & b and a-b and b-a for (a,_),(b,_) in combinations(caps,2))
    best, score = {}, F(0)

    nodes=0
    def search(i, left, val, current):
        nonlocal best, score,nodes
        nodes+=1
        if nodes>500000:
            raise TimeoutError("Allocation search bound exceeded")
        if i==len(order):
            if val>score:
                best, score = current.copy(), val
            return
        c = order[i]
        unit = c.score(objective)
        if val+unit*left[0] <= score:
            return
        idx = [j for j,(g,_) in enumerate(caps) if c.key in g]
        amount = min([c.room]+[left[j] for j in idx])
        for x in range(amount, -1 if crossing else amount-1, -1):
            if x:
                current[c.key] = x
            else:
                current.pop(c.key, None)
            search(i+1, [n-x if j in idx else n for j,n in enumerate(left)], val+x*unit, current)
            if i+1==len(order) or val+x*unit+(left[0]-x)*order[i+1].score(objective)<=score:
                break
        current.pop(c.key, None)

    search(0, [n for _,n in caps], F(0), {})
    return best


def solve(req, data, terms, candidates, alternatives):
    items = [c for c in candidates if not c.reasons and c.room]
    caps = constraints(req, data, terms, candidates)
    available = {c.key:c for c in items}

    def valid(plan):
        return all(k in available and 0 < x <= available[k].room for k,x in plan.items()) and all(
            sum(plan.get(k,0) for k in group)<=n for group,n in caps)

    if terms.mode=="divisible":
        result = divisible(items, caps, req.objective)
        if not valid(result):
            raise ValueError("Infeasible split")
        return result
    best, result, winning = (0,0), {}, []
    if terms.mode=="packages":
        if not terms.packages or len(terms.packages)>16:
            raise ValueError("Missing or excessive option set")
        for n in range(1,len(terms.packages)+1):
            for selected in combinations(terms.packages,n):
                if any(set(p.excludes)&{z.name for z in selected} for p in selected):
                    continue
                parts = [v for p in selected for v in p.parts]
                plan = {(v.scope,v.ad):cents(v.cost) for v in parts}
                if len(plan)!=len(parts) or not valid(plan):
                    continue
                if any(not v.denominator or v.numerator>v.denominator or
                       (available[v.scope,v.ad].capacity is not None and
                        v.outcomes>available[v.scope,v.ad].capacity) for v in parts):
                    continue
                num = sum(v.numerator for v in parts)
                den = sum(v.denominator for v in parts)
                passed = check(num,den,req.secondary_operator,req.secondary_limit_pct)
                for scope in {p.scope for p in parts}:
                    local = [v for v in parts if v.scope==scope]
                    if terms.local_ceiling is not None and not check(sum(v.numerator for v in local),
                           sum(v.denominator for v in local),"<=",terms.local_ceiling):
                        passed = False
                value = sum(v.outcomes for v in parts)
                alternatives.append(dict(options=[z.name for z in selected], passed=passed,
                                         projected=value, numerator=num, denominator=den))
                rank = (value,-sum(plan.values()))
                if passed and rank>best:
                    best,result,winning = rank,plan,parts
        for p in winning:
            m = available[p.scope,p.ad].metric
            m.projected_outcomes = p.outcomes
            m.projected_secondary = Guard(name=req.secondary_metric, unit="percent", value=100*p.numerator/p.denominator,
                status="projected", operator=req.secondary_operator, limit=req.secondary_limit_pct,
                meets_limit=check(p.numerator,p.denominator,req.secondary_operator,req.secondary_limit_pct),
                numerator=p.numerator, denominator=p.denominator, window_days=None)
        return result
    for c in items:
        x = c.quote if terms.mode=="fixed" else min([c.room]+[n for g,n in caps if c.key in g])
        if not x or not valid({c.key:x}):
            continue
        projected = c.yield_rate*x
        if terms.mode=="fixed":
            projected = int(projected)
            if c.capacity is not None:
                projected = min(projected,c.capacity)
            c.metric.projected_outcomes = projected
        value = projected
        if req.objective=="net_value":
            value = projected*c.unit-x
            c.metric.projected_net_usd = round(float(value/100), 2)
        elif req.objective=="cost_per_outcome":
            value = c.yield_rate
        alternatives.append(dict(key=c.key, amount_cents=x, objective=str(value)))
        if (value,-x)>best:
            best,result = (value,-x),{c.key:x}
    return result
