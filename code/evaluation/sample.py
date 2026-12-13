"""Only imported for sample runs and evaluation. No worked plans in the agent."""
import csv
import json
from collections import Counter
from decimal import Decimal as D
from .audit import key,same

RESERVED = frozenset("case_"+i for i in "03 13 17 25 26 27 32 636 637".split())


def compare(p, expected):
    def amounts(rows):
        return {key(r):D(str(r["allocation_usd"])) for r in rows}
    def metrics(rows):
        return {key(r):r for r in rows}
    actual = metrics(p["decision_metrics_json"])
    wanted = metrics(expected["decision_metrics_json"])
    checks = dict(allocation=amounts(p["allocations_json"])==amounts(expected["allocations_json"]),
                  residual=same(p["unallocated_budget_usd"],expected["unallocated_budget_usd"],"0"),
                  placement_set=actual.keys()==wanted.keys())
    for field in ["primary","secondary"]:
        checks[field] = checks["placement_set"] and all(all(
            same(actual[k][field].get(name),value,"0.00501") if name=="value" else
            actual[k][field].get(name)==value for name,value in m[field].items()) for k,m in wanted.items())
    def shape(v):
        return Counter((x["status"],x["comparison_id"],tuple(sorted(x["arms"])) if x["status"]=="analyzed"
                        else len(x["arms"])) for x in v["comparisons_json"])
    checks["comparison_structure"] = shape(p)==shape(expected)
    checks["creative_count"] = len(p["creative_recommendations_json"])==len(expected["creative_recommendations_json"])
    def cited(v):
        return {x["source_id"] for x in v["evidence_refs_json"]}
    checks["all_worked_references"] = cited(expected)<=cited(p)
    return checks


def load_csv(file,allowed=None):
    with file.open(encoding="utf-8-sig",newline="") as f:
        rows = {}
        for row in csv.DictReader(f):
            cid = row["case_id"]
            if allowed is not None and cid not in allowed:
                continue
            if cid in rows:
                raise ValueError("Duplicate row "+cid)
            rows[cid] = {k:json.loads(v) if k.endswith("_json") else
                          float(v) if k=="unallocated_budget_usd" else v for k,v in row.items()}
    return rows
