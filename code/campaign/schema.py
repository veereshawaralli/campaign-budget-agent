"""Wire types. The optimizer uses integer cents internally."""
from datetime import date
from decimal import Decimal
from typing import Literal, Annotated
from pydantic import BaseModel, ConfigDict, Field, model_validator

Name = Annotated[str, Field(min_length=1)]
Money = Annotated[float, Field(ge=0, multiple_of=0.01)]
Count = Annotated[int, Field(ge=0)]
Rate = Annotated[float, Field(ge=0, le=100)]
Op = Literal["<=", ">="]
Objective = Literal["cost_per_outcome", "net_value", "max_confirmed_outcomes"]


def cents(n):
    raw = Decimal(str(n)) * 100
    if not raw.is_finite() or raw != int(raw):
        raise ValueError("Invalid currency precision")
    return int(raw)


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False,
                              str_strip_whitespace=True, validate_assignment=True)


class Request(Strict):
    case_id: Name
    campaign_id: Name
    question: Name
    as_of: date
    decision_deadline: date
    budget_usd: Money
    objective: Objective
    success_event: Name
    outcome_value_usd: Money | None
    incentive_cost_usd: Money | None
    secondary_metric: Name
    secondary_operator: Op
    secondary_limit_pct: Rate

    @classmethod
    def parse(cls, row):
        data = dict(row)
        for k in ("as_of", "decision_deadline"):
            data[k] = date.fromisoformat(data[k])
        for k in ("budget_usd", "outcome_value_usd", "incentive_cost_usd", "secondary_limit_pct"):
            data[k] = float(data[k]) if data[k] != "" else None
        return cls(**data)


class Scope(Strict):
    scope_id: Name


class Placement(Strict):
    ad_variant_id: Name
    scope: Scope

    @property
    def key(self):
        return self.scope.scope_id, self.ad_variant_id


class Allocation(Placement):
    allocation_usd: Annotated[Money, Field(gt=0)]


class Value(Strict):
    name: Name
    value: float | None
    unit: Literal["USD", "count", "percent"]
    status: Literal["confirmed", "pending", "unavailable", "partial_window", "projected"]

    @model_validator(mode="after")
    def status_check(self):
        if self.status in ("pending", "unavailable") and self.value is not None:
            raise ValueError("Unresolved metric has numeric value")
        if self.status in ("confirmed", "projected") and self.value is None:
            raise ValueError("Settled or projected result needs a value")
        return self


class Guard(Value):
    unit: Literal["percent"] = "percent"
    operator: Op
    limit: Rate
    meets_limit: bool | None
    numerator: Count | None
    denominator: Count | None
    window_days: Count | None
    best_pct: Rate | None = None
    worst_pct: Rate | None = None
    tolerable_additional: Count | None = None

    @model_validator(mode="after")
    def valid_rate(self):
        if self.status in ("unavailable", "pending") and self.meets_limit is not None:
            raise ValueError("Unresolved guard must have null meets_limit")
        if self.status == "confirmed" and (not self.denominator or self.numerator is None
                or self.numerator > self.denominator or self.meets_limit is None):
            raise ValueError("Invalid confirmed guard")
        return self


class Metrics(Placement):
    delivery_ids: list[Name] = Field(min_length=1)
    spend_usd: Money
    qualifying_outcomes: Count | None
    primary: Value
    secondary: Guard
    projected_outcomes: Count | None = None
    projected_net_usd: float | None = None
    projected_secondary: Guard | None = None


class Ref(Strict):
    source_id: Name
    detail: Name


class Creative(Strict):
    ad_variant_id: Name | None
    element: Name
    proposed_change: Name
    reference: Name | None
    source_id: Name


class Comparison(Strict):
    status: Literal["analyzed", "proposed"]
    comparison_id: Name | None
    arms: list[Name] = Field(min_length=2)
    varied: list[Name] = Field(min_length=1)
    held_fixed: list[Name]
    finding: Name | None = None
    decision_rule: Name | None = None
    estimated_cost_usd: Money | None = None
    available_for_test_usd: Money | None = None
    fits_budget: bool | None = None
    fits_deadline: bool | None = None
    feasible: bool | None = None
    timing: Name | None = None

    @model_validator(mode="after")
    def complete(self):
        if len(set(self.arms)) != len(self.arms):
            raise ValueError("Duplicate arm")
        if self.status == "analyzed" and not (self.comparison_id and self.finding):
            raise ValueError("Missing finding or comparison ID")
        if self.status == "proposed" and (self.comparison_id or not self.decision_rule):
            raise ValueError("Invalid proposal")
        if len({v is None for v in (self.estimated_cost_usd,
                                    self.available_for_test_usd, self.fits_budget)}) > 1:
            raise ValueError("Incomplete quote")
        return self


class Plan(Strict):
    case_id: Name
    allocations_json: list[Allocation]
    unallocated_budget_usd: Money
    decision_metrics_json: list[Metrics]
    creative_recommendations_json: list[Creative]
    comparisons_json: list[Comparison]
    evidence_refs_json: list[Ref] = Field(min_length=1)
    rationale: Name

    @model_validator(mode="after")
    def unique(self):
        for group in (self.allocations_json, self.decision_metrics_json):
            if len(group) != len({v.key for v in group}):
                raise ValueError("Duplicate placement")
        if not {a.key for a in self.allocations_json} <= {m.key for m in self.decision_metrics_json}:
            raise ValueError("Allocation lacks supporting metric")
        return self

    def validate_budget(self, req):
        if self.case_id != req.case_id or (cents(self.unallocated_budget_usd)
                + sum(cents(a.allocation_usd) for a in self.allocations_json) != cents(req.budget_usd)):
            raise ValueError("Budget or request mismatch")
