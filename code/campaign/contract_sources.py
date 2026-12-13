"""As-of evidence catalog for governing clauses. Performance rows never grant authority."""
from dataclasses import dataclass
from typing import Literal
import re
from .store import KEYS
from .terms import current_limits

GOVERNED=("prices","shared","slots","audits","packages","partial","visual")
KINDS={"request","brief",*KEYS,"peer_deliveries","peer_scopes","unknown","ambiguous"}
ISSUES={"missing_source","unsupported_source_type","quotation_mismatch","inactive_approval",
        "ambiguous_source","ambiguous_authority"}
SAFE_ID=re.compile(r"(?:case|campaign|ad|ad-limit|delivery|scope|outcome-report|secondary-report|ab-test|video-segment)_\d{1,12}")


@dataclass(frozen=True)
class Authority:
    source_id: str
    kind: Literal["request","brief","ad_limits"]
    field: Literal["question","brief","reason"]
    text: str


class SourceError(ValueError):
    """Keep the original failure class. Never expose arbitrary ID, quotation or model text."""
    def __init__(self,group,index,issue,kind,source_id):
        super().__init__("Wrong source type")
        self.group,self.index=group,index
        self.issue=issue
        self.kind=kind
        self.safe_id=source_id if kind!="unknown" and SAFE_ID.fullmatch(source_id) else None

    def detail(self):
        key="quote" if self.issue=="quotation_mismatch" else "source_id"
        d=dict(reason="Wrong source type",issue=self.issue,source_kind=self.kind,path=[self.group,self.index,key])
        if self.safe_id:
            d["source_id"]=self.safe_id
        return d


def authorities(request,brief,active):
    rows=[Authority(request["case_id"],"request","question",request["question"]),
          Authority(request["campaign_id"],"brief","brief",brief)]
    rows.extend(Authority(k,"ad_limits","reason",v["reason"]) for k,v in sorted(active.items()))
    if len({r.source_id for r in rows})!=len(rows):
        raise ValueError("Ambiguous governing sources")
    return {r.source_id:r for r in rows}


def catalog(req,data,active):
    governing=authorities(req.model_dump(mode="json"),data["brief"],active)
    kinds={req.case_id:"request",req.campaign_id:"brief"}
    for table,key in {**KEYS,"peer_scopes":"scope_id","peer_deliveries":"delivery_id"}.items():
        for row in data.get(table,[]):
            name=row[key]
            # A comparison has multiple arms, but is never governing authority.
            if name in kinds and not (table=="ab_tests" and kinds[name]==table):
                kinds[name]="ambiguous"
            else:
                kinds[name]=table
    return governing,kinds


def resolve(governing,kinds,group,index,term):
    src=term.source_id
    kind=kinds.get(src,"unknown")
    if kind=="unknown":
        issue="missing_source"
    elif kind=="ambiguous":
        issue="ambiguous_source"
    elif src not in governing:
        issue="inactive_approval" if kind=="ad_limits" else "unsupported_source_type"
    elif not term.quote.strip() or term.quote not in governing[src].text:
        issue="quotation_mismatch"
    else:
        return governing[src].text
    raise SourceError(group,index,issue,kind,src)


def wire_catalog(payload):
    """Build from the exact tabular context sent to the model, before text compression."""
    request=payload["request"]
    limits=payload["ad_limits"]
    if isinstance(limits,dict):
        limits=[dict(zip(limits["columns"],row,strict=True)) for row in limits["rows"]]
    active=current_limits({"ad_limits":limits},request["as_of"],set())
    approved={row["limit_id"]:row for row in active.values()}
    if len(approved)!=len(active):
        raise ValueError("Ambiguous governing sources")
    mapping=authorities(request,payload["brief"],approved)
    return {k:[v.kind,v.field] for k,v in mapping.items()}


SOURCE_INSTRUCTIONS="""
For prices, shared, slots, audits, packages, partial and visual, source_id must be a key of
governing_sources. The pair identifies the only table and text field to quote literally for that ID.
Use [] when no exceptional rule applies. Do not reproduce standard case scope caps, eligibility,
budget, primary/secondary settings or ad-specific spend limits as exceptional rules. The planner
reads these directly. A pooled performance comparison never pools market budgets. Actual spend,
outcomes, delivery failures, segment metrics and arm spend are observations only. An extra audit
requires a separate explicit rule. Put analysis requests in requested_analysis. Do not cite a
table label, rendered row, invented string, or a different source for a governing clause.
Keep applicable signed terms. Use the original report or assignment identifiers for reject,
comparison_changes and nonpoolable, with literal evidence from those sources."""
