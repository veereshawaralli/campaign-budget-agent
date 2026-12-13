"""One case-scoped ID domain for JSON schemas and the local reference validator."""
from dataclasses import dataclass
import hashlib
import re
from .store import KEYS
from .contract_sources import SAFE_ID


def classify_unseen(root,req,value):
    """After rejection, distinguish an absent ID from a bad join. Return no external data."""
    import sqlite3
    if not re.fullmatch(r"delivery_\d{1,12}",value) or not (root/"delivery_report.sqlite").is_file():
        return "unseen_delivery"
    db=sqlite3.connect((root/"delivery_report.sqlite").resolve().as_uri()+"?mode=ro&immutable=1",uri=True)
    try:
        db.execute("ATTACH ? AS sc",((root/"case_scopes.sqlite").resolve().as_uri()+"?mode=ro&immutable=1",))
        db.execute("PRAGMA query_only=ON")
        result=db.execute("""SELECT CASE
              WHEN c.case_id IS NOT NULL AND c.case_id<>? THEN 'cross_case'
              WHEN d.delivery_date>? THEN 'after_cutoff'
              WHEN c.case_id IS NULL THEN 'unverified_peer'
              ELSE 'missing_retrieval' END
            FROM delivery_report d LEFT JOIN sc.case_scopes c ON c.scope_id=d.scope_id
            WHERE d.delivery_id=?""",(req.case_id,str(req.as_of),value)).fetchone()
        return result[0] if result else "unseen_delivery"
    finally:
        db.close()


def rows(data,key):
    """Accept the exact column encoding that contract_payload uses. Never truncate a row."""
    table=data.get(key,[])
    if isinstance(table,list):
        return table
    if not isinstance(table,dict) or set(table)!={"columns","rows"}:
        raise ValueError("Malformed evidence table")
    names=table["columns"]
    if len(set(names))!=len(names) or any(len(row)!=len(names) for row in table["rows"]):
        raise ValueError("Malformed evidence table")
    return [dict(zip(names,row,strict=True)) for row in table["rows"]]


class InvalidReference(ValueError):
    def __init__(self,path,value,issue):
        super().__init__("Unknown delivery requested" if path[0]=="inspect" else "Invalid evidence reference")
        self.path,self.value,self.issue=path,value,issue

    def detail(self):
        out=dict(reason=self.args[0],issue=self.issue,path=self.path,
                 reference_sha256=hashlib.sha256(self.value.encode("utf8")).hexdigest())
        # Only canonical project IDs are displayable. Unknown model strings stay private.
        if SAFE_ID.fullmatch(self.value):
            out["reference_id"]=self.value
        return out


def restrict(node,choices,*,outer=None,nullable=False):
    allowed=sorted(choices)
    if nullable:
        allowed.append(None)
    if allowed:
        node["enum"]=allowed
    elif outer is not None:
        outer["maxItems"]=0
    else:
        raise ValueError("Missing evidence domain")


@dataclass
class Domains:
    fields:dict
    types:dict
    pairs:set

    def project(self,schema):
        props=schema["properties"]
        for path,values in self.fields.items():
            group=props[path[0]]
            node=group
            for field in path[1:]:
                node=node["items"]["properties"][field]
            if node["type"]=="array":
                node=node["items"]
            restrict(node,values,outer=group,nullable=isinstance(node["type"],list))

    def ensure(self,path,indices,value):
        if value is None or value in self.fields[path]:
            return
        kind=self.types.get(value)
        if kind=="delivery":
            issue="delivery_not_applicable"
        elif kind:
            issue="wrong_identifier_type"
        elif re.fullmatch(r"delivery_\d+",value):
            issue="unseen_delivery"
        elif SAFE_ID.fullmatch(value):
            issue="wrong_identifier_type"
        else:
            issue="unknown_identifier"
        raise InvalidReference(indices,value,issue)

    def validate(self,terms,*,delivery_fields=None):
        for path in self.fields:
            group=path[0]
            early=group in {"inspect","visual","partial","nonpoolable","comparison_changes","reject"}
            if delivery_fields is not None and early!=delivery_fields:
                continue
            values=getattr(terms,group)
            if group=="inspect":
                seen=set()
                for i,value in enumerate(values):
                    self.ensure(path,[group,i],value)
                    if value in seen:
                        raise InvalidReference([group,i],value,"duplicate_reference")
                    seen.add(value)
            elif group=="zero_only_ad":
                self.ensure(path,[group],values)
            else:
                for i,term in enumerate(values):
                    if group=="packages":
                        for j,part in enumerate(term.parts):
                            self.ensure(path,[group,i,"parts",j,path[-1]],getattr(part,path[-1]))
                    elif group=="shared":
                        for j,value in enumerate(term.ads):
                            self.ensure(path,[group,i,"ads",j],value)
                    else:
                        self.ensure(path,[group,i,path[-1]],getattr(term,path[-1]))
        if delivery_fields:
            return
        for i,price in enumerate(terms.prices):
            if price.scope and (price.scope,price.ad) not in self.pairs:
                raise InvalidReference(["prices",i,"scope"],price.scope,"unmatched_placement")
        for i,package in enumerate(terms.packages):
            for j,part in enumerate(package.parts):
                if (part.scope,part.ad) not in self.pairs:
                    raise InvalidReference(["packages",i,"parts",j,"scope"],part.scope,"unmatched_placement")


def domains(request,data,*,strict=False):
    cutoff=request["as_of"]
    flights=rows(data,"delivery_report")
    peers=rows(data,"peer_deliveries")
    ads=rows(data,"ads")
    index={x["ad_id"]:x for x in ads}
    if len(index)!=len(ads):
        raise ValueError("Ambiguous ad inventory")
    scopes={r["scope_id"]:r.get("case_id") for r in rows(data,"case_scopes")+rows(data,"peer_scopes")}
    ids=set()
    media=set()
    for group,kind in ((flights,"campaign"),(peers,"peer")):
        for f in group:
            did=f["delivery_id"]
            ad=index.get(f["ad_id"])
            if did in ids or (f.get("delivery_date") or "")>cutoff or ad is None:
                raise ValueError("Invalid delivery inventory")
            if strict:
                expected=request["case_id"] if kind=="campaign" else None
                if (scopes.get(f["scope_id"],False)!=expected or ad.get("ad_source")!=kind
                        or ad.get("campaign_id")!=request["campaign_id"]):
                    raise ValueError("Delivery ownership mismatch")
            ids.add(did)
            if ad.get("media_path") or not strict and "media_path" not in ad:
                media.add(did)
    if strict:
        named=set(re.findall(r"\bdelivery_\d+\b",request["question"]))
        if named-ids:
            raise ValueError("Requested delivery absent at cutoff")
        for table in ("ab_tests","outcome_reports","secondary_reports","video_segment_metrics"):
            for item in rows(data,table):
                if item["delivery_id"] not in ids or (item.get("reported_on") or "")>cutoff:
                    raise ValueError("Incomplete or future delivery join")
    own={f["delivery_id"] for f in flights}
    pairs={(f["scope_id"],f["ad_id"]) for f in flights}
    ad_ids={a for _,a in pairs}
    scope_ids={s for s,_ in pairs}
    tests=rows(data,"ab_tests")
    assigned={v["delivery_id"] for v in tests}&ids
    secondary=rows(data,"secondary_reports")
    pending={v["delivery_id"] for v in secondary if v.get("numerator") is None and
             v.get("metric")==request.get("secondary_metric")}&own
    reports={v["report_id"] for v in rows(data,"outcome_reports")+secondary}
    limits={v["limit_id"] for v in rows(data,"ad_limits") if (v.get("effective_on") or "")<=cutoff}
    types={request["case_id"]:"request",request["campaign_id"]:"brief"}
    for table,field in {**KEYS,"peer_scopes":"scope_id"}.items():
        for r in rows(data,table):
            types[r[field]]=table
    types.update(dict.fromkeys(ids,"delivery"))
    fields={
        ("inspect",):media, ("visual","delivery"):media, ("partial","delivery"):pending,
        ("nonpoolable","source_id"):assigned, ("comparison_changes","source_id"):{t["comparison_id"] for t in tests},
        ("reject","source_id"):reports|limits|(assigned&own), ("special_terms","source_id"):set(types),
        ("prices","ad"):ad_ids, ("prices","scope"):scope_ids, ("shared","ads"):ad_ids,
        ("packages","parts","ad"):ad_ids, ("packages","parts","scope"):scope_ids,
        ("zero_only_ad",):ad_ids, ("audits","metric"):{v["metric"] for v in secondary}}
    return Domains(fields,types,pairs)


def explanation_schema(schema,payload):
    """Match the kinds of references the grounded creative renderer can verify."""
    props=schema["properties"]
    verified=set(payload["verified"])
    edits=props["recommendations"]
    item=edits["items"]["properties"]
    selected={r["ad"] for r in rows(payload,"selected")}
    ads={r["ad_id"] for r in rows(payload["context"],"ads") if r.get("ad_copy")}
    media=rows(payload,"media")
    segments={r["segment"] for r in media if r.get("segment") and r.get("delivery")}
    inspected={r["delivery"] for r in media if r.get("delivery") and r.get("segment") in segments&verified}
    sources=(ads|segments|inspected)&verified
    targets=selected|{f["ad_id"] for f in rows(payload["context"],"delivery_report")
                      if any(m.get("segment") in segments and m.get("delivery")==f["delivery_id"] for m in media)}
    restrict(item["source_id"],sources,outer=edits)
    restrict(item["ad_variant_id"],targets,outer=edits)
    references=props["references"]
    restrict(references["items"]["properties"]["source_id"],verified,outer=references)
    proposal=props["proposals"]["items"]["properties"]
    proposal["status"]["enum"]=["proposed"]
    proposal["comparison_id"]={"type":"null"}
    proposal["arms"].update(minItems=2,maxItems=2)
    proposal["varied"].update(minItems=1,maxItems=1)


INSTRUCTIONS="""
The schema enumerates actual references for this request. Copy exact opaque IDs, never infer
a range or sequence. Inspect only delivery IDs with media that affect a decision, never ad,
scope, comparison, segment or report IDs. Use [] when none. A request to compare performance
or write a copy sentence alone does not require watching every video. Preserve mandatory
cues, explicit media inspection and required comparison evidence. partial.delivery must name
a pending matching secondary cohort. For nonpoolable cite an assigned delivery, for
comparison_changes cite its comparison. Never invent a reference if no rule applies."""
