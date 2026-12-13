"""Independent integer oracle. Prices, guards, deliveries and policies come from raw evidence."""
import re
from decimal import Decimal as D
from fractions import Fraction as Q
from itertools import product
from collections import defaultdict


def linear(rates,limits):
    """Exact simplex with integer branching. Every constraint is a subset sum <= cents."""
    keys=list(rates)
    if not keys:
        return 0
    n=len(keys)
    best=Q(0)
    nodes=[([0]*n,[])]
    remaining=10000
    while nodes:
        lower,extra=nodes.pop()
        bounds=limits+extra
        table=[]
        for j,(members,cap) in enumerate(bounds):
            row=[int(k in members) for k in keys]
            rhs=cap-sum(x*y for x,y in zip(row,lower))
            if rhs<0:
                break
            table.append(list(map(Q,row+[int(i==j) for i in range(len(bounds))]+[rhs])))
        else:
            basic=list(range(n,n+len(bounds)))
            table.append([-Q(rates[k]) for k in keys]+[Q(0)]*len(bounds)+
                         [sum(Q(rates[k])*v for k,v in zip(keys,lower))])
            while True:
                remaining-=1
                if remaining<0:
                    raise TimeoutError("Oracle pivot budget")
                col=next((i for i,x in enumerate(table[-1][:-1]) if x<0),None)
                if col is None:
                    break
                _,_,r=min((v[-1]/v[col],basic[i],i) for i,v in enumerate(table[:-1]) if v[col]>0)
                basic[r]=col
                pivot=table[r]=[v/table[r][col] for v in table[r]]
                for j,row in enumerate(table):
                    if j!=r and row[col]:
                        table[j]=[a-b*row[col] for a,b in zip(row,pivot)]
            if table[-1][-1]<=best:
                continue
            for j,i in enumerate(basic):
                if i<n and table[j][-1].denominator!=1:
                    floor=lower[i]+int(table[j][-1])
                    nodes.append((lower,extra+[({keys[i]},floor)]))
                    raised=lower.copy()
                    raised[i]=floor+1
                    nodes.append((raised,extra))
                    break
            else:
                best=table[-1][-1]
    return best


def discrete(options,bounds,operator,threshold,local=None,exclusive=()):
    """Enumerate subsets of independently priced indivisible options, including no buy.
    Each part contains a placement key, cents, objective value and projected ratio counts.
    """
    if len(options)>16:
        raise TimeoutError("Option enumeration budget")
    plans={():0}
    for flags in product((False,True),repeat=len(options)):
        chosen={k for k,on in zip(options,flags) if on}
        if any(len(chosen.intersection(group))>1 for group in exclusive):
            continue
        parts=[part for k in chosen for part in options[k]]
        spend={p[0]:p[1] for p in parts}
        if len(spend)!=len(parts) or any(sum(spend.get(k,0) for k in keys)>cap for keys,cap in bounds):
            continue
        if parts and threshold is not None:
            count=sum(p[3] for p in parts)
            denom=sum(p[4] for p in parts)
            if not denom or (100*count>threshold*denom if operator=="<=" else 100*count<threshold*denom):
                continue
            if local is not None:
                def violates(scope):
                    group=[p for p in parts if p[0][0]==scope]
                    return 100*sum(p[3] for p in group)>local*sum(p[4] for p in group)
                if any(violates(k[0]) for k in spend):
                    continue
        signature=tuple(sorted(spend.items()))
        plans[signature]=max(plans.get(signature,float("-inf")),sum(p[2] for p in parts))
    return plans


def packages(question,groups,scopes,capacity):
    # Parse explicit standalone forecasts and linked bundles independently of model output.
    options={}
    def key(ad,region):
        return next(k for k in groups if k[1]==ad and scopes[k[0]]["region"]==region)
    for amount,ad,region,units,base,bad in re.findall(
            r"spend \$([\d.]+) on (\w+) in ([\w -]+?) for (\d+) qualifying \w+ from (\d+) \w+ with (\d+) expected",question,re.I):
        k=key(ad,region)
        options[k]=[(k,int(D(amount)*100),int(units),int(bad),int(base))]
    linked=[]
    for amount,region,ad,units in re.findall(r"\$([\d.]+) on (\w+) (\w+) for (\d+)",question):
        m=re.search(r"(\d+)(?: \w+)? from (\d+) "+re.escape(region)+r" installs",question)
        if not m:
            raise ValueError("Missing bundle forecast")
        linked.append((key(ad,region),int(D(amount)*100),int(units),int(m[1]),int(m[2])))
    if linked:
        options["bundle"]=linked
    if not options or ("three fixed" in question and len(options)!=3):
        raise ValueError("Incomplete independent option parsing")
    return {name:parts for name,parts in options.items()
            if all(capacity[k] is None or units<=capacity[k] for k,_,units,_,_ in parts)}


def latest(rows,question,fail,primary=False):
    pool=[]
    for row in rows:
        text=(row.get("measurement_definition") or "").casefold()
        words=set(re.findall("[a-z]+",text))
        if words.intersection({"unsigned","withdrawn","revoked","provisional","draft"}) or any(
                s in text for s in ("not signed","not yet signed","operational dashboard","dashboard placeholder","planning attribution")):
            continue
        if primary and "latest signed" in question:
            if "signed" not in words:
                continue
            if "signed seven-day" in question and not any(s in text for s in ("seven-day","7-day","7 day","seven day")):
                continue
        pool.append(row)
    if not pool:
        return {}
    top=max(x["reported_on"] for x in pool)
    leaders=[x for x in pool if x["reported_on"]==top]
    if len(leaders)!=1:
        fail.append("ambiguous source date")
    return leaders[0]


def verify(raw,records,scopes,flights,groups,metrics,alloc,trace,citations,fail,review):
    text=raw["question"]
    q=text.lower()
    obj=raw["objective"]
    budget=int(D(raw["budget_usd"])*100)
    cutoff=raw["as_of"]
    threshold=Q(raw["secondary_limit_pct"])
    op=raw["secondary_operator"]
    money={k:int(v*100) for k,v in alloc.items()}
    fixed=bool(re.search("no partial blocks|full-budget alternatives",q))
    single=fixed or bool(re.search(r"one more \$[\d.]+ block|at most one|single reservation",q))
    package="fixed booking options" in q and "combined projected" in q
    if (trace["contract"]["mode"]=="packages")!=package:
        fail.append("unauthorized projection policy")
    min_match=re.search(r"at least (\d+) confirmed outcomes",q)
    minimum=int(min_match[1]) if min_match else 1
    limits=[(set(groups),budget)]
    for sid,s in scopes.items():
        if s["max_spend_usd"] is not None:
            limits.append(({k for k in groups if k[0]==sid},int(D(str(s["max_spend_usd"]))*100)))
    dates=re.findall(r"shared cap published and effective on ([\d-]+) (?:is|was) \$(\d+(?:\.\d+)?)",q)
    active=[(day,n) for day,n in dates if day<=cutoff]
    if active or "shared cap is $" in q:
        members=re.search(r"shared cap covers (.*?) together",text,re.I)
        amount=max(active)[1] if active else re.search(r"shared cap is \$([\d.]+)\b",q)[1]
        if members:
            limits.append(({k for k in groups if re.search(r"\b"+re.escape(k[1])+r"\b",members[1])},int(D(amount)*100)))
        else:
            review.append("Unresolved shared cap membership")
    elif trace["contract"]["shared"]:
        review.append("Unconfirmed shared spending terms")
    rates,choices,capacity={},{},{}
    interpreted=trace["contract"]
    for v in interpreted["nonpoolable"]:
        if not any(row["delivery_id"]==v["source_id"] and v["quote"] in row["assignment_method"]
                   for row in records["ab_tests"]):
            fail.append("unsupported cohort exclusion")
    for v in interpreted["audits"]:
        if not any(r["metric"]==v["metric"] for r in records["secondary_reports"]):
            fail.append("unsupported secondary control")
    for v in interpreted["reject"]:
        if not any(v["source_id"] in row.values() and any(v["quote"] in str(x) for x in row.values())
                   for table in ("outcome_reports","secondary_reports","ad_limits","ab_tests") for row in records[table]):
            fail.append("unsupported authority exception")
    for v in interpreted["visual"]:
        delivery=flights.get(v["delivery"])
        supported=delivery and any(
            r["scope_id"]==delivery["scope_id"] and r["ad_id"]==delivery["ad_id"] and r["limit_id"]==v.get("source_id")
            and r["effective_on"]<=cutoff and v["quote"] in r["reason"] for r in records["ad_limits"])
        if not supported and v["quote"] not in text and v["quote"] not in trace["evidence"]["brief"]:
            fail.append("visual source or scope mismatch")
    for delivery in trace.get("visual_blocks",[]):
        if not any(v["delivery"]==delivery for v in interpreted["visual"]):
            fail.append("unsupported visual exclusion "+delivery)
        else:
            review.append("Adjudicate visual exclusion "+delivery)
    if trace["contract"]["audits"] and "zero live-mode misroutes" not in q:
        review.append("Unparsed secondary authorization")
    def near(actual,expected):
        return actual is None if expected is None else actual is not None and abs(Q(str(actual))-Q(expected))<=Q(1,10000)
    for k,ids in groups.items():
        sid,ad=k
        m=metrics[k]
        spend=sum(int(D(str(flights[i]["spend_usd"]))*100) for i in ids)
        if sorted(m["delivery_ids"])!=sorted(ids) or D(str(m["spend_usd"]))*100!=spend:
            fail.append("delivery attribution or spend "+ad)
        rows=[x for x in records["ad_limits"] if x["effective_on"]<=cutoff and (x["scope_id"],x["ad_id"])==k]
        rows.sort(key=lambda x:(x["effective_on"],x["reported_on"]),reverse=True)
        lim=rows[0] if rows else {}
        if len(rows)>1 and all(lim[v]==rows[1][v] for v in ("effective_on","reported_on")):
            fail.append("ambiguous approval "+ad)
        if lim and lim["limit_id"] not in citations:
            fail.append("missing limit citation "+ad)
        reason=lim.get("reason","").lower()
        quote=lim.get("max_spend_usd")
        room=int(D(str(quote))*100) if quote is not None else budget
        cap=capacity[k]=None if "already included" in reason else lim.get("remaining_capacity")
        primary=[]
        guard=[]
        qualified=cap!=0 and not any(w in reason for w in ("provisional clearance","unsigned","withdrawn","revoked","not signed"))
        for i in ids:
            first=latest([x for x in records["outcome_reports"] if x["delivery_id"]==i
                and x["stage"]=="outcome" and x["event"]==raw["success_event"]],q,fail,True)
            second=latest([x for x in records["secondary_reports"] if x["delivery_id"]==i and x["metric"]==raw["secondary_metric"]],q,fail)
            primary.append(first)
            guard.append(second)
            for r in (first,second):
                if r and r["report_id"] not in citations:
                    fail.append("missing controlling source "+i)
            if "zero live-mode misroutes" in q:
                extra=latest([x for x in records["secondary_reports"] if x["delivery_id"]==i and
                            x["metric"]=="live_mode_misrouting_rate"],q,fail)
                if extra and extra["report_id"] not in citations:
                    fail.append("missing live-mode citation "+i)
                qualified &= extra.get("numerator")==0 and bool(extra.get("denominator"))
            if i in trace.get("visual_blocks",[]):
                if k in alloc:
                    fail.append("blocked placement "+i)
        def total(rows,field):
            return sum(x[field] for x in rows) if all(x.get(field) is not None for x in rows) else None
        units=total(primary,"count")
        num=total(guard,"numerator")
        den=total(guard,"denominator")
        windows={x.get("window_days") for x in guard if x}
        window=next(iter(windows)) if len(windows)==1 else None
        if len(ids)>1:
            review.append("Verify distinct cohorts for "+ad)
            if any(re.search(r"(?<!no )\boverlap|never used|repeat shoppers|unlinked roster|exposed twice",
                        x["assignment_method"],re.I) for x in records["ab_tests"] if x["delivery_id"] in ids):
                units=num=den=None
                qualified=False
        s=m["secondary"]
        if (s["unit"],s["name"],s["operator"],Q(str(s["limit"])),s["window_days"])!=(
                "percent",raw["secondary_metric"],op,threshold,window):
            fail.append("wrong secondary definition "+ad)
        if len(windows)!=1 or not den:
            num=None
        rate=Q(100*num,den) if num is not None and den else None
        passed=None if rate is None else rate<=threshold if op=="<=" else rate>=threshold
        state="confirmed" if rate is not None else "pending" if all(x.get("numerator") is not None or x.get("settles_on") for x in guard) and den and window else "unavailable"
        partial=re.search(r"records (\d+) misroutes among the (\d+) adjudicated",q)
        if partial and den and num is None and "worst-case" in q:
            num,reviewed=map(int,partial.groups())
            high=Q(100*(num+den-reviewed),den)
            passed=high<=threshold
            state="partial_window"
            if (reviewed>den or not near(s.get("best_pct"),Q(num*100,den)) or not near(s.get("worst_pct"),high)
                or s.get("tolerable_additional")!=min(den-reviewed,max(0,int(threshold*den/100)-num))):
                fail.append("incorrect audit bounds")
        if (s["status"],s["numerator"],s["denominator"],s["meets_limit"])!=(state,num,den,passed) or not near(s["value"],rate):
            fail.append("secondary arithmetic or settlement "+ad)
        qualified &= bool((passed or package) and units and units>=minimum and spend)
        unit=None
        value=None
        if obj=="net_value":
            match=re.search(r"contribution is \$([0-9.]+)\b",reason)
            per_ad=re.search(r"\$([\d.]+) (?:per qualifying unit )?for "+re.escape(ad)+r"\b",text)
            if "published and effective on" in q:
                dated=[(day,clause) for day,clause in re.findall(r"published and effective on ([0-9-]+) (.*?)(?:\.\s|$)",text)
                       if day<=cutoff and re.search(r"\b"+re.escape(ad)+r"\b",clause)]
                per_ad=re.search(r"\$([\d.]+) (?:per qualifying unit )?for "+re.escape(ad)+r"\b",max(dated)[1]) if dated else None
            margin=match[1] if match else per_ad[1] if per_ad else raw["outcome_value_usd"]
            if margin:
                cost=0 if per_ad and "already reflect" in q else D(raw["incentive_cost_usd"] or "0")
                unit=int((D(margin)-cost)*100)
                if units is not None:
                    value=Q(unit*units-spend,100)
            else:
                qualified=False
                review.append("Unresolved contribution "+ad)
        elif units is not None:
            value=units if obj=="max_confirmed_outcomes" else Q(spend,100*units) if units else None
        p=m["primary"]
        status="confirmed" if value is not None else "pending" if units is None and all(
            x.get("count") is not None or x.get("settles_on") for x in primary) else "unavailable"
        if (m["qualifying_outcomes"]!=units or p["name"]!=obj or p["status"]!=status or
                p["unit"]!=("count" if obj=="max_confirmed_outcomes" else "USD") or not near(p["value"],value)):
            fail.append("primary arithmetic or settlement "+ad)
        if cap is not None and not (fixed or package) and units:
            room=min(room,cap*spend//units)
        limits.append(({k},room if qualified else 0))
        if not qualified:
            if k in money:
                fail.append("unqualified spend "+ad)
            continue
        slope=Q(units,spend) if unit is None else Q(units*unit-spend,spend)
        if single:
            amount=room if fixed else min(bound for group,bound in limits if k in group)
            if fixed and quote is None or not amount or any(k in g and amount>v for g,v in limits):
                continue
            score=slope*amount
            if fixed:
                count=amount*units//spend
                if cap is not None:
                    count=min(count,cap)
                if m.get("projected_outcomes")!=count:
                    fail.append("projection "+ad)
                score=count if unit is None else count*unit-amount
                if unit is not None and not near(m.get("projected_net_usd"),Q(score,100)):
                    fail.append("booking net "+ad)
            choices[k]=(amount,slope if obj=="cost_per_outcome" else score)
        else:
            rates[k]=slope
    if any(sum(money.get(k,0) for k in group)>v for group,v in limits):
        fail.append("individual, capacity or shared cap")
    try:
        if package:
            options=packages(text,groups,scopes,capacity)
            local=re.search(r"also a ([\d.]+)%",q)
            plans=discrete(options,limits,op,threshold,Q(local[1]) if local else None)
            for k,cost in money.items():
                projection=metrics[k].get("projected_secondary") or {}
                if not any(part[:2]==(k,cost) and part[2:]==(metrics[k].get("projected_outcomes"),
                        projection.get("numerator"),projection.get("denominator"))
                        for parts in options.values() for part in parts):
                    fail.append("unsupported package projection")
            if plans.get(tuple(sorted(money.items())))!=max(plans.values()):
                fail.append("dominated or infeasible package")
        elif single:
            best=max([0]+[v for _,v in choices.values()])
            if not (not money and best==0 or any(money=={k:cost} and v==best for k,(cost,v) in choices.items())):
                fail.append("dominated plan or split reservation")
        else:
            optimum=linear(rates,limits)
            if sum(rates.get(k,0)*v for k,v in money.items())!=optimum:
                if trace["contract"]["visual"] or trace["contract"]["nonpoolable"] or trace["contract"]["reject"]:
                    review.append("Recheck restricted optimum against interpreted exclusions")
                else:
                    fail.append("dominated plan")
    except TimeoutError as err:
        review.append(str(err))
