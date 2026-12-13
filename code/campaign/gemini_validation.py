"""Strict wire checks and bounded, data-free diagnostics for Gemini responses."""
import json
import re
from pydantic import BaseModel, ValidationError
from .gemini_quota import QuotaStop
from .contract_sources import SourceError,ISSUES,KINDS,SAFE_ID
from .selection import ChoiceError
from .playback import TimeError
from .reference_domains import InvalidReference

REFERENCE_ISSUES={"missing_selection","malformed_selection","unbound_selection","contradictory_selection","unseen_delivery","wrong_identifier_type","unknown_identifier","duplicate_reference",
                  "unmatched_placement","delivery_not_applicable","cross_case","missing_retrieval","after_cutoff",
                  "unverified_peer"}

# Never interpolate a model's field names, values, error messages or quotations into prompts.
EVIDENCE_ERRORS={
    "Invalid commercial selection","Ambiguous test authority","Ambiguous margin","Missing signed contribution",
    "Unverified test terms","Ambiguous authority",
    "Invalid evidence reference","Wrong source type","Missing shared budget","Missing fixed-cohort audit","Missing package terms",
    "Invalid rejection authority","Inactive authority","Unverified or omitted evidence threshold",
    "Unknown delivery requested","Unknown delivery","Unknown ad","Unsupported quotation",
    "Missing placement test quote","Missing requested test quote","Unknown citation",
    "Missing start","Missing deadline","Missing independent zero tolerance audit",
    "Missing zero-tolerance audit","Unsupported package forecast","Unsupported package objective",
    "Exclusive booking required","Full reservation required","Unverified minimum evidence",
    "Wrong contribution for ad","Wrong shared cap","Unverified shared members","Possible omitted governing term",
    "Stale commercial authority","Omitted visual restriction","Unknown local threshold","Conflicting prices",
    "Unverified creative","Unverified creative segment","Creative placement mismatch","Creative timestamp mismatch",
    "Unsupported visual quotation","Unverified experiment variable","Unverified caption evidence",
    "Unverified delivery message","Missing peer inspection","Incomplete creative or test request",
    "Explanation contains unverified numeric claims","Unknown identifier in model answer","Inactive approval cited",
    "Unapproved crop","Unverified test date","Rule for other placement","Reversed visual restriction",
    "Unverified delivery exclusion","Unsupported report rejection","Invalid assignment citation",
    "No mandatory visual authority","Cue lacks support in placement terms","Unverified card","Price scope",
    "Not an account price","Inactive margin terms","Incentive treatment","Projected authorization missing",
    "Readout delay","Unverified readout delay","Wrong projected placement","Unverified cohort",
    "Unknown audit metric","Unverified secondary rule","Model cannot replace recorded comparison",
    "No visual inspection of proposed segment","Missing opening evidence","Missing segment evidence",
    "Missing pending report","Ineligible explanation allocation","Unbound numerical claim in rationale",
}
EVIDENCE_ERRORS.update(prefix+field for prefix in ("Wrong ","Mismatched ","Unsigned number for ")
                       for field in ("per_arm","setup","total_media","required","daily","available","amount",
                                     "limit","failures","total","contribution"))
FIXED={"Duplicate JSON key","Malformed JSON","Empty response","Vision batch alignment","Missing wire field",
       "Untrusted instruction in authored response","Unsafe instruction-like output","Instruction in untrusted evidence",
       "Incomplete response","Response processing failed","Historical validation detail unavailable","Invalid schema",
       "Reconcile model identity or usage","Unexpected token accounting"} | EVIDENCE_ERRORS
BLOCKED={"Unsafe instruction-like output","Untrusted instruction in authored response","Instruction in untrusted evidence",
         "Response processing failed","Incomplete response","Reconcile model identity or usage","Unexpected token accounting"}
TYPES={"missing","extra_forbidden","int_type","float_type","string_type","bool_type","list_type","json_invalid",
       "literal_error","string_too_short","greater_than_equal","less_than_equal","multiple_of","too_short",
       "date_parsing","date_from_datetime_parsing","date_type","model_type","finite_number","value_error"}


def schema_fields(node):
    fields=set(node.get("properties",{}))
    for value in node.values():
        if isinstance(value,dict):
            fields.update(schema_fields(value))
    return fields


def clean(detail,cls):
    """Also sanitize on read. Historical rows carry no validation metadata."""
    if detail is None:
        return {"reason":"Historical validation detail unavailable"}
    reason=detail.get("reason") if isinstance(detail,dict) else None
    if not isinstance(reason,str) or reason not in FIXED:
        return {"reason":"Response processing failed"}
    result={"reason":reason}
    for key,allowed in (("issue",ISSUES|REFERENCE_ISSUES),("source_kind",KINDS)):
        if isinstance(detail.get(key),str) and detail[key] in allowed:
            result[key]=detail[key]
    if isinstance(detail.get("reference_id"),str) and SAFE_ID.fullmatch(detail["reference_id"]):
        result["reference_id"]=detail["reference_id"]
    if isinstance(detail.get("reference_sha256"),str) and re.fullmatch("[0-9a-f]{64}",detail["reference_sha256"]):
        result["reference_sha256"]=detail["reference_sha256"]
    if (result.get("source_kind") in KINDS-{"unknown"} and isinstance(detail.get("source_id"),str)
            and SAFE_ID.fullmatch(detail["source_id"])):
        result["source_id"]=detail["source_id"]
    if isinstance(detail.get("type"),str) and detail["type"] in TYPES:
        result["type"]=detail["type"]
    fields=schema_fields(cls.model_json_schema())
    if isinstance(detail.get("path"),list):
        result["path"]=[k for k in detail["path"][:12] if
                        (type(k)==int and 0<=k<100000) or (isinstance(k,str) and k in fields)]
    return result


class ValidationStop(QuotaStop):
    def __init__(self,detail,cls,*,corrected=False):
        self.detail=clean(detail,cls)
        self.corrected=corrected
        kind="Corrected request invalid" if corrected else "Terminal invalid response"
        label=" ".join([self.detail["reason"],self.detail.get("type",""),
                        ".".join(map(str,self.detail.get("path",[])))]).strip()
        context=" ".join(self.detail[k] for k in ("issue","source_kind","source_id","reference_id") if k in self.detail)
        super().__init__(kind+" | "+label+(" | "+context if context else ""))


def diagnostic(exc,cls):
    if isinstance(exc,TimeError):
        return clean(dict(reason="Creative timestamp mismatch",path=["recommendations",0,exc.field]),cls)
    if isinstance(exc,(SourceError,InvalidReference,ChoiceError)):
        return clean(exc.detail(),cls)
    if isinstance(exc,ValidationError):
        error=exc.errors(include_input=False,include_context=False,include_url=False)[0]
        return clean(dict(reason="Invalid schema",type=error["type"],path=list(error["loc"])),cls)
    if isinstance(exc,MissingField):
        return clean(dict(reason="Missing wire field",path=exc.path),cls)
    reason=exc.args[0] if isinstance(exc,ValueError) and exc.args else None
    if isinstance(reason,str) and reason.startswith("Unsupported quotation "):
        reason="Unsupported quotation"
    return clean({"reason":reason},cls)


class MissingField(ValueError):
    def __init__(self,path):
        self.path=path
        super().__init__("Missing wire field")


def complete(value,path=()):
    # Pydantic defaults are valid in local code, but every wire property is required.
    if isinstance(value,BaseModel):
        for name in type(value).model_fields:
            if name not in value.model_fields_set:
                raise MissingField([*path,name])
            complete(getattr(value,name),(*path,name))
    elif isinstance(value,list):
        for i,item in enumerate(value):
            complete(item,(*path,i))


def unique(pairs):
    obj={}
    for key,value in pairs:
        if key in obj:
            raise ValueError("Duplicate JSON key")
        obj[key]=value
    return obj


def unwrap(raw):
    if not isinstance(raw,str) or not raw.strip():
        raise ValueError("Empty response")
    text=raw.removeprefix("\ufeff").strip()
    match=re.fullmatch(r"```(?:json)?\s*\n(.*?)\n\s*```",text,re.S|re.I)
    if match:
        text=match[1].strip()
    try:
        json.loads(text,object_pairs_hook=unique)
    except (json.JSONDecodeError,RecursionError):
        raise ValueError("Malformed JSON") from None
    return text


GUIDANCE={
 "contract":"""Extract only decision rules. Use minimum 1 unless a confirmed-outcome threshold is explicitly given.
Keep requested_analysis a list of strings. Do not quote rows as new rules. Ratios, pooled measurements and
funnel stages are analysis requests, never caps, prices or extra audits. For each exceptional term copy
one nonempty contiguous verbatim quote from its governing source, with its real ID. No empty citations or
placeholder list elements. Ensure each signed restriction is present. Give inspect only real delivery IDs.
Check nonnegative integer counts, percentage points from 0 to 100, and prices with at most two decimals.""",
 "vision":"""Return exactly one observation per supplied image, in order from frame_index 0. Describe visible
content only. Use empty visible_text if illegible and null present when uncertain. Never infer missing frames.""",
 "explanation":"""Use only verified reference IDs, cited phrases, actual inspected windows and funded fact slots.
A proposed comparison needs two distinct arms, one changed variable and a settled switch condition.
Do not invent cost, feasibility, dates or references. Use null for absent nullable values.""",
}


def correction(task,detail):
    # This suffix is part of the actual wire request and its content hash. No nonce or replay of raw output.
    location=" ".join(detail[k] for k in ("issue","source_kind") if k in detail)
    return ("\nRe-extract independently from the original evidence. Previous validation issue: "+
            " ".join([detail["reason"],detail.get("type",""),".".join(map(str,detail.get("path",[])))])+
            (" "+location if location else "")+
            ".\nReturn one complete JSON object, no markdown, comments, trailing commas or duplicate keys. "
            "Include every nested field. Use real JSON booleans, numbers and null, not strings. "
            "Use [] for absent lists. Never omit restrictions to satisfy validation.\n"+(GUIDANCE[task] if task!="brief" else "Bind every gate and witness to its exact placement. Only propose a qualitative change."))
