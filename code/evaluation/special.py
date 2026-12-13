"""Independent quote, plan and test checks against the actual signed text."""
from decimal import Decimal as D
from datetime import date, timedelta
import re


def verify_proposal(request, raw, brief, proposed, balance, fail, review):
    current={}
    for row in raw["ad_limits"]:
        if max(row["effective_on"],row["reported_on"])<=request["as_of"]:
            key=row["scope_id"],row["ad_id"]
            if key not in current or (row["effective_on"],row["reported_on"])>(
                    current[key]["effective_on"],current[key]["reported_on"]):
                current[key]=row
    terms=[r for r in current.values() if "provisional" not in r["reason"].lower()]
    text = request["question"]+" "+ " ".join(v["reason"] for v in terms)
    prices = re.findall(r"\$(\d+(?:\.\d+)?) (?:of media )?(?:per|for each) arm",text,re.I)
    if not prices:
        if "per arm" in text and "$" in text:
            review.append("Check alternative inventory pricing")
        return
    if not proposed:
        fail.append("missing priced comparison")
        return
    m = re.search(r"setup (?:is |of )?\$(\d+(?:\.\d+)?)",text,re.I)
    trailing=re.search(r"\$(\d+(?:\.\d+)?)\s+(?:one-time\s+)?setup fee",text,re.I)
    if trailing and m:
        fail.append("ambiguous setup fee")
    total = D(prices[-1])*2+(D((m or trailing)[1]) if m or trailing else D(0))
    q = proposed[0]
    if q.get("estimated_cost_usd") is None or D(str(q["estimated_cost_usd"]))!=total:
        fail.append("wrong test price")
    allowance = re.search(r"Testing allowance\*\* Up to USD (\d+)",brief)
    correct = total<=min(balance,D(allowance[1]) if allowance else balance)
    if q.get("fits_budget")!=correct:
        fail.append("incorrect affordability")
    counts = re.search(r"(\d+) (?:unique|distinct).*?(\d+) available per arm.*?(\d+) (?:assigned )?per arm (?:per|each) day",text,re.I)
    if counts:
        size,available,daily = map(int,counts.groups())
        if size>available and q.get("feasible"):
            fail.append("inventory shortfall")
        start = re.search(r"(?:begins |slot is )(\d{4}-\d\d-\d\d|[A-Z][a-z]+ \d+)",text)
        end = re.search(r"(?:by |whether the |the )([A-Z][a-z]+ \d+|\d{4}-\d\d-\d\d)",request["question"])
        if not end and "by that review" in request["question"].lower():
            end=re.search(r"review is on ([A-Z][a-z]+ \d+)",request["question"])
        wait = re.search(r"allow (one|two|three|\d+) (?:more )?days? after delivery",text,re.I)
        if start and end and wait and daily:
            def when(v):
                if v[0].isdigit():
                    return date.fromisoformat(v)
                from datetime import datetime
                return datetime.strptime(v+" "+request["as_of"][:4],"%B %d %Y").date()
            delay = {"one":1,"two":2,"three":3}.get(wait[1].lower(),wait[1])
            settles = when(start[1])+timedelta(days=(size+daily-1)//daily+int(delay))
            if q.get("fits_deadline")!=(settles<=when(end[1])):
                fail.append("incorrect settlement date")
            if q.get("feasible")!=(correct and size<=available and settles<=when(end[1])):
                fail.append("incorrect test feasibility")
        elif not daily and size and q.get("feasible"):
            fail.append("no delivery capacity")
        else:
            review.append("Readout date or inventory unverified")
