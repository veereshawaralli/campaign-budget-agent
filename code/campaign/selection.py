"""Resolve typed evidence selections before business validation, for fresh and cached wires."""
from dataclasses import dataclass
from datetime import date
import hashlib
import re
from .commercial import price_candidates, slots, unique, USD
from .reference_domains import rows
from .terms import Cap, Partial, Audit, Part, Package, Citation

POLICY="""
Use the evidence_choices catalog for exceptional numeric terms. A choice binds the entire
typed record to its source. Select each applicable controlling choice exactly once, never
copy or calculate its values. The service restores citations, dates, costs and counts.
Empty lists are mandatory when no choices exist for these groups. A price means authorized
unit contribution only. Budget, scope, approval, historical spend, arm media, production
fees, acquisition cost, incentives and peer offers are never unit prices. A request for an
experiment alone does not imply a price. Interpret intent, eligibility, assignments, visual
cues, comparison validity and which evidence to inspect. Preserve material exceptions.
For comparison_changes, reject and nonpoolable, the choices are OPTIONAL evidence citations.
Select only the specific citations that demonstrate an actual confound, invalidity or pooling
problem. Ordinary randomized assignment is not a reason to reject. Never select a citation only
because it exists. Use [] for these three fields by default. Use the supplied source_id and choice.
If a material governing term cannot be expressed, cite it under special_terms for review.
"""


def booking_options(req,data):
    """Parse linked standalone and bundle forecasts only when every placement is unique."""
    q=req["question"]
    if not re.search("fixed booking options",q,re.I):
        return []
    if (not re.search(r"\bsigned\b",q,re.I) or "combined projected" not in q.lower()
            or re.search(r"not signed|historical limits apply|unsigned|revoked",q,re.I)):
        raise ValueError("Projected authorization missing")
    regions={s["scope_id"]:s["region"] for s in rows(data,"case_scopes")}
    pairs={(d["scope_id"],d["ad_id"]) for d in rows(data,"delivery_report")}
    options=[]
    pattern=r"([^.:!?]+):\s*spend (.+?)(?=\.\s|$)"
    for m in re.finditer(pattern,q,re.I):
        name=m[1].strip()
        terms=re.findall(USD+r" on (?:(.+?) )?(ad_\w+)(?: in (.+?))? for (\d+)\b",m[2])
        if not terms or len(terms)!=m[2].count("$"):
            raise ValueError("Unsupported package forecast")
        parts=[]
        for amount,before,ad,after,n in terms:
            market=before or after
            candidates=[s for s,a in pairs if a==ad and regions[s].casefold()==market.casefold()]
            if len(candidates)!=1:
                raise ValueError("Wrong projected placement")
            if len(terms)==1:
                counts=[(num,den) for den,num in re.findall(r"from (\d+) \w+ with (\d+) expected",m[2])]
            else:
                detail=q[m.end():].lstrip(". ").split(".")[0]
                counts=re.findall(r"(\d+)(?: \w+)? from (\d+) "+re.escape(market)+r"\b",detail)
            if len(counts)!=1 or int(counts[0][0])>int(counts[0][1]) or int(counts[0][1])<=0:
                raise ValueError("Unsupported package forecast")
            parts.append(Part(scope=candidates[0],ad=ad,cost=float(amount),outcomes=int(n),
                              numerator=int(counts[0][0]),denominator=int(counts[0][1])))
        options.append(Package(source_id=req["case_id"],quote=q,name=name,parts=parts,excludes=[]))
    if (not options or len({v.name for v in options})!=len(options)
            or sum(len(p.parts) for p in options)!=len(re.findall(r"\$[\d.]+ on ",q))):
        raise ValueError("Unsupported package forecast")
    if any(len(x.parts)>1 for x in options):
        if not re.search(r"bundle overlaps both standalone",q,re.I) or len(options)!=3:
            raise ValueError("Unsupported package forecast")
        bundles=[x for x in options if len(x.parts)>1]
        if len(bundles)!=1:
            raise ValueError("Unsupported package forecast")
        bundle=bundles[0]
        bundle.excludes=[p.name for p in options if p!=bundle]
    return options


def shared_cap(request,ads):
    q=request["question"]
    members=re.findall(r"shared cap covers ([^.]+)",q,re.I)
    prices={}
    for day,value in re.findall(r"shared cap(?: published and effective on (\d{4}-\d\d-\d\d))? (?:was|is) "+USD,q,re.I):
        if day and date.fromisoformat(day)>date.fromisoformat(request["as_of"]):
            continue
        if day in prices:
            raise ValueError("Wrong shared cap")
        prices[day]=value
    if not re.search(r"shared cap",q,re.I):
        return []
    if (len(members)!=1 or not prices or
            re.search(r"(?:withdrawn|provisional|draft|unsigned|revoked) shared cap",q,re.I)):
        raise ValueError("Missing shared budget")
    targets=sorted({a for a in ads if re.search(r"\b"+re.escape(a)+r"\b",members[0])})
    if len(targets)<2 or set(re.findall(r"\bad_\w+",members[0]))-set(targets):
        raise ValueError("Unverified shared members")
    return [Cap(source_id=request["case_id"],quote=q,ads=targets,amount=float(prices[max(prices)]))]


def secondary(request,data):
    q=request["question"]
    reports=rows(data,"secondary_reports")
    cite=dict(source_id=request["case_id"],quote=q)
    audits=[]
    if re.search("zero live-mode misroutes",q,re.I):
        audits.append(Audit(**cite,metric="live_mode_misrouting_rate",operator="<=",limit=0))
    for metric in sorted({r["metric"] for r in reports}):
        for op,n in re.findall(r"\b"+re.escape(metric)+r"\s*(<=|>=)\s*(\d+(?:\.\d+)?)%",q):
            audits.append(Audit(**cite,metric=metric,operator=op,limit=float(n)))
    partial=[]
    if re.search("worst-case",q,re.I):
        audit=unique(re.findall(r"records (\d+) misroutes? among the (\d+) adjudicated",q,re.I),"Unverified cohort")
        total=unique(re.findall(r"(\d+)[- ]checkouts?\b",q,re.I),"Unverified cohort")
        if not audit or not total:
            raise ValueError("Unverified cohort")
        fails,seen=map(int,audit)
        remaining=int(total)-seen
        stated=re.findall(r"(\d+) unresolved checkouts",q,re.I)
        own={d["delivery_id"] for d in rows(data,"delivery_report")}
        matches={r["delivery_id"] for r in reports if r["delivery_id"] in own and
                 r["metric"]==request["secondary_metric"] and r["denominator"]==int(total)
                 and r["numerator"] is None and r["reported_on"]<=request["as_of"]}
        if len(matches)!=1 or fails>seen or remaining<0 or any(int(n)!=remaining for n in stated):
            raise ValueError("Unverified cohort")
        partial.append(Partial(**cite,delivery=next(iter(matches)),failures=fails,total=int(total),unresolved=remaining))
    return audits,partial



OPTIONAL={"nonpoolable","comparison_changes","reject"}


def assignments(data):
    """Offer selectable citations, never infer invalid assignment from membership alone."""
    available={name:{} for name in OPTIONAL}
    own={r["delivery_id"] for r in rows(data,"delivery_report")}
    def add(group,source,quote):
        if isinstance(quote,str) and quote.strip():
            available[group][source,quote]=Citation(source_id=source,quote=quote)
    for r in rows(data,"ab_tests"):
        for field in ("assignment_method","held_fixed","changed_element"):
            add("comparison_changes",r["comparison_id"],r.get(field))
        method=r.get("assignment_method") or ""
        # A clear disjoint assignment alone is evidence for neither exclusion nor overlap.
        if re.fullmatch(r"randomi[sz]ed (?:across|within|into) (?:distinct|disjoint) cohorts(?: with no overlap)?[.]?",method,re.I):
            continue
        add("nonpoolable",r["delivery_id"],method)
        if r["delivery_id"] in own:
            add("reject",r["delivery_id"],method)
    for table in ("outcome_reports","secondary_reports"):
        for r in rows(data,table):
            quote=r.get("measurement_definition")
            if quote and re.search(r"dashboard|operational|provisional|withdrawn|superseded|draft|planning|incorrect|duplicate|unsigned",quote,re.I):
                add("reject",r["report_id"],quote)
    # The active limit itself cannot be rejected to revive an older or larger allowance.
    # Superseded limits are handled by current_limits, never submitted as new overrides.
    return {k:list(available[k].values()) for k in sorted(available)}


class ChoiceError(ValueError):
    def __init__(self,group,index,issue):
        super().__init__("Invalid commercial selection")
        self.path=[group] if index is None else [group,index]
        self.issue=issue

    def detail(self):
        return dict(reason=self.args[0],path=self.path,issue=self.issue)


@dataclass
class Selections:
    groups:dict[str,dict[str,Citation]]
    scalars:dict

    @classmethod
    def build(cls,data):
        req=data["request"]
        q=req["question"]
        ads={r["ad_id"] for r in rows(data,"delivery_report")}
        audits,partial=secondary(req,data)
        options=booking_options(req,data)
        groups=dict(prices=price_candidates(req,data),slots=slots(req,data),
                    shared=shared_cap(req,ads),audits=audits,partial=partial,packages=options,**assignments(data))
        minimum=unique(re.findall(r"at least (\d+) confirmed outcomes",q,re.I),"Unverified minimum evidence")
        ceiling=unique(re.findall(r"(\d+(?:\.\d+)?)% [\w -]+ cap in every funded market",q,re.I),"Unknown local threshold")
        zero=unique(re.findall(r"(ad_\w+) only if [^.]*?settled count of zero",q,re.I),"Unknown ad")
        if zero and zero not in ads:
            raise ValueError("Unknown ad")
        scalars=dict(minimum=int(minimum or 1),local_ceiling=float(ceiling) if ceiling else None,zero_only_ad=zero)
        if options:
            scalars["mode"]="packages"
        elif re.search("no partial blocks|full-budget alternatives",q,re.I):
            scalars["mode"]="fixed"
        elif re.search(r"one more \$[\d.]+ block|at most one|single reservation",q,re.I):
            scalars["mode"]="one"
        result={}
        for group,items in groups.items():
            result[group]={}
            for term in items:
                key=hashlib.sha256((req["case_id"]+":"+group+":"+term.model_dump_json()).encode()).hexdigest()[:16]
                if key in result[group]:
                    raise ValueError("Ambiguous authority")
                result[group][key]=term
        return cls(result,scalars)

    def project(self,schema):
        props=schema["properties"]
        for field,value in self.scalars.items():
            if value is None:
                props[field]={"type":"null"}
            elif isinstance(value,str):
                props[field]={"type":"string","enum":[value]}
            else:
                props[field].update(minimum=value,maximum=value)
                if isinstance(props[field]["type"],list):
                    props[field]["type"]="number"
        if "mode" not in self.scalars:
            props["mode"]["enum"].remove("packages")
        summary={}
        for name,choices in self.groups.items():
            group=props[name]
            group["maxItems"]=len(choices)
            if choices:
                group["minItems"]=0 if name in OPTIONAL else len(choices)
                fields={"choice":{"type":"string","enum":sorted(choices)}}
                if name in OPTIONAL:
                    fields["source_id"]=dict(type="string",enum=sorted({v.source_id for v in choices.values()}))
                if name=="partial":
                    fields["delivery"]=group["items"]["properties"]["delivery"]
                group["items"]=dict(type="object",properties=fields,required=list(fields),additionalProperties=False)
                summary[name]={key:v.model_dump(mode="json",exclude=set() if name in OPTIONAL else {"quote"}) for key,v in choices.items()}
        return summary

    def expand(self,wire):
        if not isinstance(wire,dict):
            raise ValueError("Invalid schema")
        result=dict(wire)
        for name,choices in self.groups.items():
            items=wire.get(name)
            if type(items) is not list:
                raise ChoiceError(name,None,"missing_selection")
            seen=set()
            expanded=[]
            for i,item in enumerate(items):
                fields={"choice","delivery"} if name=="partial" else {"choice"}
                if name in OPTIONAL:
                    fields.add("source_id")
                if type(item) is not dict or set(item)!=fields or type(item["choice"]) is not str:
                    raise ChoiceError(name,i,"malformed_selection")
                key=item["choice"]
                if key not in choices or key in seen:
                    raise ChoiceError(name,i,"unbound_selection")
                term=choices[key]
                if name in OPTIONAL and item["source_id"]!=term.source_id:
                    raise ChoiceError(name,i,"unbound_selection")
                if name=="partial" and item["delivery"]!=term.delivery:
                    raise ChoiceError(name,i,"unbound_selection")
                seen.add(key)
                expanded.append(term.model_dump(mode="json"))
            if name not in OPTIONAL and seen!=choices.keys():
                raise ChoiceError(name,None,"missing_selection")
            result[name]=expanded
        for name,value in self.scalars.items():
            if name not in wire or type(wire[name]) is bool or wire[name]!=value:
                raise ChoiceError(name,None,"contradictory_selection")
        if wire.get("mode")=="packages" and not self.groups["packages"]:
            raise ChoiceError("mode",None,"contradictory_selection")
        return result


def intervention(question):
    """Explicit mandatory edits, independent of the model's intent flags."""
    for sentence in re.split(r"[.!?\n]",question):
        if re.search(r"\b(?:not|no|only if|unless|if|avoid|without|never|whether)\b",sentence,re.I):
            continue
        if re.search(r"\b(?:write|propose|recommend|design|suggest|give)\b.{0,70}\btestable (?:sentence|copy|caption|headline)\b",sentence,re.I):
            return "caption"
        if (re.search(r"\b(?:recommend|design|propose|suggest|write)\b",sentence,re.I)
                and re.search(r"\b(?:test|experiment)\b",sentence,re.I)):
            if re.search(r"\b(?:opening|first shot)\b",sentence,re.I):
                return "opening"
            if re.search(r"\b(?:delivery[- ]message|caption|copy|headline)\b",sentence,re.I):
                return "caption"
    return None


def require_intervention(schema,payload,kind):
    props=schema["properties"]
    edits=props["recommendations"]
    item=edits["items"]["properties"]
    context=payload["context"]
    if kind=="caption":
        targets={r["ad"] for r in rows(payload,"selected")}
        ads=rows(context,"ads")
        peer=bool(re.search(r"\bpeer\b",payload["request"]["question"],re.I))
        sources={r["ad_id"] for r in ads if r.get("ad_copy") and r["ad_source"]==("peer" if peer else "campaign")}
        if peer:
            named={a["ad_id"] for a in ads if a.get("brand") and a["ad_id"] in sources and
                   a["brand"].casefold() in payload["request"]["question"].casefold()}
            if named:
                sources&=named
            if re.search(r"first[- ]order",payload["request"]["question"],re.I):
                sources&={a["ad_id"] for a in ads if re.search(r"first[- ]order",a.get("ad_copy") or "",re.I)}
            observed={r["delivery"] for r in rows(payload,"media")}
            sources&={r["ad_id"] for r in rows(context,"peer_deliveries") if r["delivery_id"] in observed}
        element="caption"
    else:
        observed={r["segment"]:r["delivery"] for r in rows(payload,"media") if r.get("segment")}
        sources=set(observed)
        targets={r["ad_id"] for r in rows(context,"delivery_report") if r["delivery_id"] in observed.values()}
        element="opening shot"
    for field,allowed in (("source_id",sources),("ad_variant_id",targets)):
        ids=sorted(allowed & set(item[field].get("enum",[])))
        if not ids or edits.get("maxItems")==0:
            raise ValueError("Incomplete creative or test request")
        item[field]={"type":"string","enum":ids}
    item["element"]["enum"]=[element]
    item["reference"]={"type":"string"}
    for name in ("proposals","recommendations"):
        props[name].update(minItems=1,maxItems=1)
    proposal=props["proposals"]["items"]["properties"]
    proposal["varied"]["items"]["enum"]=[element]
    for key in ("estimated_cost_usd","available_for_test_usd","fits_budget","fits_deadline","feasible","timing","finding"):
        proposal[key]={"type":"null"}
