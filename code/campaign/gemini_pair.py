"""Offline pairing experiment only. Deliberately absent from the production transport allowlist."""
import hashlib
from pydantic import Field
from .schema import Strict,Name
from .provider import Contract,contract_payload,validate_terms,sources,compact,ATTACK


class Interpretation(Strict):
    case_id: Name
    evidence_sha256: Name
    terms: Contract


class Pair(Strict):
    cases: list[Interpretation]=Field(min_length=2,max_length=2)


def envelope(req,data):
    payload=contract_payload(req.model_dump(mode="json"),data)
    raw=compact(payload)
    if "[quarantined untrusted text]" in raw or ATTACK.search(raw):
        raise ValueError("Untrusted input")
    return dict(case_id=req.case_id,evidence_sha256=hashlib.sha256(raw.encode()).hexdigest(),evidence=payload)


def pack(items):
    if len(items)!=2 or set(sources(*items[0])).intersection(sources(*items[1])):
        raise ValueError("Overlapping source namespaces")
    cases=[envelope(*item) for item in items]
    if len(compact(cases).encode())>70000:
        raise ValueError("Pair exceeds experimental context limit")
    return dict(instruction="Interpret each item only from its own evidence. Preserve each case_id and evidence_sha256.",
                cases=cases)


def compare(items,individual,paired):
    """Require exact equality with separately captured individual results on each item.
    No implicit acceptance or production enablement, even for an exact match.
    """
    expected=pack(items)["cases"]
    records=Pair.model_validate_json(paired).cases
    if len(individual)!=2:
        raise ValueError("Missing independent controls")
    for (req,data),meta,row,single in zip(items,expected,records,individual):
        control=Interpretation.model_validate_json(single)
        if (row.case_id!=req.case_id or row.evidence_sha256!=meta["evidence_sha256"] or
                row!=control):
            raise ValueError("Case, source, or interpretation mismatch")
        validate_terms(req,data,row.terms)
    return {"exact_matches":2,"requires_human_review":True,"production_enabled":False}
