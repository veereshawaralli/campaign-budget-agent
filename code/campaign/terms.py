"""Contract shared by semantic extraction, solver and trace."""
import re
from datetime import date
from typing import Literal
from pydantic import Field
from .schema import Strict, Name, Money, Count, Rate, Op


class Citation(Strict):
    source_id: Name
    quote: Name


class Cap(Citation):
    ads: list[Name] = Field(min_length=1)
    amount: Money


class Price(Citation):
    ad: Name
    scope: Name | None = None
    contribution: Money
    includes_credit: bool


class Audit(Citation):
    metric: Name
    operator: Op
    limit: Rate


class Partial(Citation):
    delivery: Name
    failures: Count
    unresolved: Count
    total: Count


class Part(Strict):
    scope: Name
    ad: Name
    cost: Money
    outcomes: Count
    numerator: Count
    denominator: Count


class Package(Citation):
    name: Name
    parts: list[Part] = Field(min_length=1)
    excludes: list[str]


class Slot(Citation):
    name: Name
    per_arm: Money | None = None
    total_media: Money | None = None
    setup: Money = 0
    required: Count = 0
    available: Count | None = None
    daily: Count | None = None
    start: date | None = None
    review_days: Count = 0
    result_by: date | None = None


class VisualRule(Citation):
    delivery: Name
    cue: Name
    required: bool
    crop_top_pct: Rate = 100
    before_cue: Name | None = None
    card: Count | None = None


class Contract(Strict):
    mode: Literal["divisible", "one", "fixed", "packages"] = "divisible"
    minimum: Count = 1
    shared: list[Cap] = []
    prices: list[Price] = []
    audits: list[Audit] = []
    partial: list[Partial] = []
    packages: list[Package] = []
    local_ceiling: Rate | None = None
    slots: list[Slot] = []
    visual: list[VisualRule] = []
    inspect: list[str] = []
    reject: list[Citation] = []
    nonpoolable: list[Citation] = []
    comparison_changes: list[Citation] = []
    special_terms: list[Citation] = []
    requested_analysis: list[str] = []
    propose: bool = False
    creative: bool = False
    zero_only_ad: str | None = None


def current_limits(data, cutoff, rejected):
    grouped = {}
    for row in data["ad_limits"]:
        if max(row["effective_on"], row["reported_on"]) > cutoff:
            continue
        grouped.setdefault((row["scope_id"], row["ad_id"]), []).append(row)
    result = {}
    for key, items in grouped.items():
        usable = items
        if not usable:
            raise ValueError("Unresolved placement authority")
        def rank(row):
            return row["effective_on"], row["reported_on"]
        top = max(usable, key=rank)
        if top["limit_id"] in rejected:
            raise ValueError("Rejected controlling approval")
        if sum(rank(v) == rank(top) for v in usable) != 1:
            raise ValueError("Conflicting simultaneous approvals")
        result[key] = top
    return result


def active_prices(text,cutoff):
    from .commercial import account_clauses
    return [match for match,_ in account_clauses(text,cutoff)]


def basic_contract(req, data):
    """Conservative, inspectable offline baseline. No imitation of semantic inference."""
    text = req.question
    t = Contract(propose=bool(re.search(r"\b(test|testable|experiment|a/b)\b", text, re.I)))
    minimum = re.search(r"at least (\d+) confirmed outcomes", text, re.I)
    if minimum:
        t.minimum = int(minimum[1])
    if re.search("zero live-mode misroutes",text,re.I):
        t.audits.append(Audit(source_id=req.case_id,quote=text,metric="live_mode_misrouting_rate",operator="<=",limit=0))
    audit=re.search(r"records (\d+) misroutes? among the (\d+) adjudicated",text,re.I)
    total=re.search(r"(\d+)[- ]checkouts?",text,re.I)
    if audit and total and "worst-case" in text.lower():
        unresolved=int(total[1])-int(audit[2])
        possible=[x for x in data["secondary_reports"] if x["metric"]==req.secondary_metric and
                  x["denominator"]==int(total[1]) and x["numerator"] is None and x["reported_on"]<=str(req.as_of)]
        if len(possible)==1 and unresolved>=0:
            t.partial.append(Partial(source_id=req.case_id,quote=text,delivery=possible[0]["delivery_id"],
                                     failures=int(audit[1]),unresolved=unresolved,total=int(total[1])))
    conditional = re.search(r"(ad_\w+) only if .*?settled count of zero", text, re.I)
    if conditional:
        t.zero_only_ad = conditional[1]
    if re.search(r"no partial blocks|full-budget alternatives", text, re.I):
        t.mode = "fixed"
    elif re.search(r"one more \$[\d.]+ block|at most one|single reservation", text, re.I):
        t.mode = "one"
    from .commercial import price_candidates, slots
    from .selection import shared_cap
    request=req.model_dump(mode="json")
    t.shared=shared_cap(request,{r["ad_id"] for r in data["delivery_report"]})
    t.prices=price_candidates(request,data,strict=False)
    t.slots=slots(request,data)
    if t.slots:
        t.propose=True
    if "fixed booking options" in text.lower():
        from .selection import Selections
        choices=Selections.build(dict(data,request=request))
        t.mode=choices.scalars["mode"]
        t.packages=list(choices.groups["packages"].values())
        t.local_ceiling=choices.scalars["local_ceiling"]
    return t
