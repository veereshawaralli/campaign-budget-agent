"""Scored routing. Separate reusable interpretation from each placement's observed results."""
from collections import Counter
from functools import lru_cache
import re
from .agent import offline_story
from .directive import Directive, PROMPT
from .gemini import Gemini
from .inference import visual_need,step_ms,VISUAL
from .media import decode,ocr
from .provider import Inspection,VISION,ATTACK,compact
from .schema import Creative,Comparison
from .terms import basic_contract,current_limits
from .readiness import digest
from .playback import label,seconds,supported

CUE="Describe the relevant creative"
REQUIRED=re.compile(r"\b(?:propose|testable|follow.up test|next test|next edit|design a|what to test next|controlled follow.up)\b",re.I)
VISUAL_RULE=re.compile(r"must show|must retain|keep the|shows? the|signed trafficking|production note|"
                       r"requires? (?:the|a)|must see|cleared render|current pickup card|artwork must",re.I)


def route_request(cache,q,d):
    route=cache.route(q,d)
    terms=basic_contract(q,d)
    reasons=route["reasons"]
    if (terms.mode!="divisible" or terms.shared or terms.partial or terms.audits or terms.slots
            or terms.prices or terms.zero_only_ad):
        reasons.append("commercial")
    if re.search(r"supersed|confound|conflicting|provisional|indivisible|overlap|worst.case|signed (?:report|audit)",q.question,re.I):
        reasons.append("ambiguity")
    limits=current_limits(d,str(q.as_of),set())
    if any(f.get("ad_id") and visual_need(q.question,d,terms,f,
            limits.get((f["scope_id"],f["ad_id"]),{}).get("reason",""))
           and any(a["ad_id"]==f["ad_id"] and a["media_path"] for a in d["ads"])
           for f in d["delivery_report"]+d["peer_deliveries"]):
        reasons.append("inspection")
    if terms.minimum>1:
        tokens=re.findall(r"\bat least (\d+) confirmed outcomes\b",q.question,re.I)
        reasons.append("exact floor" if len(tokens)==1 and int(tokens[0])==terms.minimum else "ambiguity")
    route["inference"]=bool(set(reasons)-{"semantic","measurement","exact floor"})
    return route


def crop(reason):
    found=re.findall(r"\btop\s+(\d{1,3})\s*%",reason,re.I)
    if len(set(found))>1 or found and not 0<int(found[0])<=100:
        raise ValueError("Ambiguous crop")
    return int(found[0]) if found else 100


@lru_cache(maxsize=5)
def _frames(root,path,windows,step,portion):
    records=[]
    size=0
    # Only original timestamps travel. Segment IDs are bound afresh below.
    segments=[dict(segment_start_ms=a,segment_end_ms=b,segment_report_id="") for a,b in windows]
    for m,image in decode(root,{"media_path":path},segments,step=step,crop_pct=portion):
        size+=len(image)
        if size>96*1024**2 or len(records)>=160:
            raise ValueError("Media budget exceeded")
        records.append((m,image))
    return records


def samples(root,q,d,f,ad,reason):
    segments=[r for r in d["video_segment_metrics"] if r["delivery_id"]==f["delivery_id"]]
    binding={(r["segment_start_ms"],r["segment_end_ms"]):r["segment_report_id"] for r in segments}
    if len(segments)!=len(binding):
        raise ValueError("Ambiguous segment evidence")
    frames=_frames(root,ad["media_path"],tuple(sorted(binding)),step_ms(None,q.question+" "+reason,False),crop(reason))
    output=[]
    for m,img in frames:
        meta=dict(m)
        if "ms" in meta:
            key=(meta["start_ms"],meta["end_ms"])
            meta["segment"]=binding[key] if binding else None
        output.append((meta,img))
    if not output:
        raise ValueError("Missing media")
    return output


def group(seq,n=8):
    for i in range(0,len(seq),n):
        yield seq[i:i+n]


def brief_input(q,d,root,terms,inspect,memo=None):
    limits=current_limits(d,str(q.as_of),set())
    ads={r["ad_id"]:r for r in d["ads"]}
    scopes={r["scope_id"]:r for r in d["case_scopes"]+d["peer_scopes"]}
    places,bindings,observed={}, {}, {}
    flights=sorted(d["delivery_report"]+d["peer_deliveries"],key=lambda v:(v["ad_id"],v["scope_id"],v["delivery_id"]))
    for f in flights:
        ad=ads[f["ad_id"]]
        scope=scopes[f["scope_id"]]
        key=(f["scope_id"],f["ad_id"])
        lim=limits.get(key,{})
        reason=lim.get("reason","")
        if f["delivery_date"]>str(q.as_of):
            raise ValueError("Future creative")
        alias="p"+str(len(places))
        peer=ad["ad_source"]=="peer"
        gate=bool(not peer and scope.get("eligible") and reason)
        why=visual_need(q.question,d,terms,f,reason)
        required=bool(gate and (VISUAL_RULE.search(reason) or VISUAL.search(reason)))
        places[alias]=dict(gate=gate,visual_required=required,approval=reason,peer=peer,
            creative=ad["ad_id"],copy=ad["ad_copy"],cta=ad["cta"],
            context={k:scope.get(k) for k in ("region","audience","language","channel","os","eligible")})
        bindings[alias]=f["delivery_id"]
        if (why or required) and ad["media_path"]:
            if memo is None:
                inspected=[row for batch in group(samples(root,q,d,f,ad,reason))
                           for row in inspect(batch,f["delivery_id"])]
            else:
                windows=tuple(sorted((v["segment_start_ms"],v["segment_end_ms"]) for v in d["video_segment_metrics"]
                                     if v["delivery_id"]==f["delivery_id"]))
                identity=(ad["media_path"],windows,step_ms(None,q.question+" "+reason,False),crop(reason))
                if identity not in memo:
                    memo[identity]=[row for batch in group(samples(root,q,d,f,ad,reason))
                                    for row in inspect(batch,f["delivery_id"])]
                inspected=memo[identity]
            for row in inspected:
                observed["w"+str(len(observed))]=dict(placement=alias,**row)
    definitions=sorted({r["measurement_definition"] for table in ("outcome_reports","secondary_reports")
                         for r in d[table] if r.get("measurement_definition") and r["reported_on"]<=str(q.as_of)})
    comparisons=sorted({(r.get("assignment_method",""),r.get("changed_element","")) for r in d["ab_tests"]})
    packet=dict(specification=q.model_dump(mode="json",exclude={"case_id"}),brief=d["brief"],
        definitions=definitions,design=[list(r) for r in comparisons],placements=places,observations=observed)
    if terms.slots or (REQUIRED.search(q.question) and "only if" not in q.question.lower() and not copy_duty(q.question)):
        packet["controlled_test_required"]=True
    if ATTACK.search(compact(packet)):
        raise ValueError("Untrusted input")
    return packet,bindings


def validate_directive(value,packet):
    places=packet["placements"]
    seen=packet["observations"]
    gates=[g.placement for g in value.gates]
    if sorted(gates)!=sorted(k for k,v in places.items() if v["gate"]):
        raise ValueError("Incomplete placement review")
    def witness(p,w):
        if w is not None and (w not in seen or seen[w]["placement"]!=p):
            raise ValueError("Unverified creative segment")
    for g in value.gates:
        witness(g.placement,g.witness)
        if g.access=="clear":
            if g.reason not in ("no creative restriction","required detail visible"):
                raise ValueError("Conflicting placement approval")
            if places[g.placement]["visual_required"] or g.reason=="required detail visible":
                if not g.witness or g.reason!="required detail visible":
                    raise ValueError("Missing opening evidence")
        elif g.reason=="no creative restriction":
            raise ValueError("Conflicting placement approval")
    instruction=value.instruction
    if value.variable=="none":
        if value.source or value.witness or instruction:
            raise ValueError("Unverified experiment variable")
    else:
        if (value.source not in places or not instruction or not 5<=len(instruction.strip())<=300
                or re.search(r'[\d$%€£"\[\]]|\b(?:guarantee|free|discount|cashback|save|cheaper|better|wins?|proven|increase[ds]|offer)\b',
                             instruction,re.I)):
            raise ValueError("Unverified creative")
        witness(value.source,value.witness)
        if value.variable in ("opening shot","product crop","product image") and not value.witness:
            raise ValueError("Missing opening evidence")
        if value.variable=="opening shot":
            w=seen[value.witness]
            if not w.get("measured") or not supported(packet["specification"]["question"],w):
                raise ValueError("Missing opening evidence")
    return value


def meta(batch):
    return [{k:v for k,v in row.items() if k in ("card","ms","start_ms","end_ms","crop_pct")} for row,_ in batch]


class Forecast:
    """Build real media identities without a transport. Omit unknown descriptions from the semantic estimate."""
    def __init__(self,ledger):
        self.gemini=Gemini(ledger,None,cache_only=True,selective=True)
        self.vision={}
        self.hits=set()
        self.semantic=set()
        self.frames=self.applications=self.requests=0
        self.max_bound=0
        self.memo={}
        self.last=None

    def add(self,q,d,root,route):
        self.last=None
        if not route["inference"]:
            return
        tr={"request":{"case_id":q.case_id}}
        def inspect(batch,did):
            payload=dict(cue=CUE,frames=meta(batch))
            _,key,bound,hit,_=self.gemini.prepare_request("vision",VISION,payload,Inspection,tr,
                                                         [i for _,i in batch],batch)
            return [dict(identity=key,position=i,bound=bound,frames=len(batch),measured=bool(m.get("segment")),**payload["frames"][i])
                    for i,(m,_) in enumerate(batch)]
        packet,_=brief_input(q,d,root,basic_contract(q,d),inspect,self.memo)
        _,key,bound,_,_=self.gemini.prepare_request("brief",PROMPT,packet,Directive,tr)
        self.last=dict(key=key,bound=bound,batches=[[v["identity"],v["bound"],v["frames"]]
                    for v in packet["observations"].values() if not v["position"]])
        self.restore(self.last)

    def restore(self,record):
        if not record:
            return
        self.requests+=1
        self.max_bound=max(self.max_bound,record["bound"])
        self.semantic.add(record["key"])
        for key,bound,size in record["batches"]:
            self.applications+=1
            if key in self.vision:
                continue
            self.vision[key]=bound
            hit=self.gemini.store.cached(key)
            if hit:
                self.hits.add(key)
            else:
                self.frames+=size

    def summary(self):
        vision=len(self.vision)-len(self.hits)
        return dict(semantic_routes=self.requests,semantic_calls=len(self.semantic),
                    semantic_reuse=self.requests-len(self.semantic),vision_applications=self.applications,
                    distinct_batches=len(self.vision),journal_matches=len(self.hits),new_frames=self.frames,
                    vision_calls=vision,explanation_calls=0,planned=len(self.semantic)+vision,
                    max_brief_bound_before_observations=self.max_bound,
                    vision_reservation=sum(v for k,v in self.vision.items() if k not in self.hits))


def copy_duty(question):
    from .selection import intervention
    return (intervention(question)=="caption" and re.search(r"\bwhen\b",question,re.I)
            and not re.search(r"\b(?:peer|competitor|unless|only if|do not|never)\b",question,re.I))


def recover_caption(q,d,result,tr,refs):
    """A conditional test using one exact client sentence. Never claim model authorship."""
    from .briefing import overlap
    if (not copy_duty(q.question) or d["peer_deliveries"] or not result
            or tr["directive"]["variable"]!="none"):
        return None
    ads={a["ad_id"]:a["ad_copy"] or "" for a in d["ads"]
         if a["ad_source"]=="campaign" and a["ad_id"] in refs}
    options={}
    for f in d["delivery_report"]:
        source=f["ad_id"]
        if (source not in ads or f["delivery_date"]>str(q.as_of) or f["delivery_id"] not in refs
                or f["delivery_id"] in tr["visual_blocks"]):
            continue
        for line in re.split(r"(?<=[.!?])\s+",ads[source]):
            if (len(line)>240 or overlap(line,q.question)<4 or not re.search(r"\b(?:before|after|once)\b",line,re.I)
                or re.search(r"[$%€£\d]|discount|cashback|credit|free|guarantee|offer|never|\bnot\b",line,re.I)
                or ATTACK.search(line)):
                continue
            for (scope,target),amount in result.items():
                if (amount>0 and scope==f["scope_id"] and target in ads and source!=target
                        and line.casefold() not in ads[target].casefold()):
                    options.setdefault((source,line),[]).append((amount,scope,target,f["delivery_id"]))
    if len(options)!=1:
        return None
    (source,line),targets=next(iter(options.items()))
    _,scope,target,did=max(targets)
    change=f"Subject to approval, test adding this sentence to the caption. “{line}”"
    tr["copy_binding"]=dict(origin="client_copy",source=source,delivery=did,target=target,scope=scope,sentence=line)
    tr["review"].append("Model omitted requested test. Verify independently extracted client sentence and intended action.")
    return Creative(source_id=source,ad_variant_id=target,element="caption",reference=line,proposed_change=change)


class Efficient(Gemini):
    def transcribe(self,images):
        return ocr(images)

    def interpret(self,req,data,root,tr):
        terms=basic_contract(req,data)
        def inspect(batch,did):
            payload=dict(cue=CUE,frames=meta(batch))
            images=[i for _,i in batch]
            view=self.ask("vision",VISION,payload,Inspection,tr,images,batch)
            for i,((frame,_),item,text) in enumerate(zip(batch,view.observations,self.transcribe(images))):
                if ATTACK.search(text or ""):
                    raise ValueError("Unsafe instruction-like output")
                tr["media"].append(dict(frame,delivery=did,cue=CUE,ocr=text,**item.model_dump()))
                yield dict(**payload["frames"][i],description=item.description,visible_text=item.visible_text,
                           ocr=text,measured=bool(frame.get("segment")),frame=frame["frame_sha256"])
        packet,bindings=brief_input(req,data,root,terms,inspect)
        tr["semantic_binding"]=dict(placements=bindings,sha256=digest(packet))
        def check(v):
            validate_directive(v,packet)
            if v.variable=="none" and packet.get("controlled_test_required"):
                raise ValueError("Incomplete creative or test request")
            return v
        decision=self.ask("brief",PROMPT,packet,Directive,tr,check=check)
        tr["directive"]=decision.model_dump()
        if decision.focus=="experiment" and decision.variable=="none":
            tr["review"].append("Confirm whether comparison evidence requires a future test")
        if decision.comparison=="whole variants" and data["ab_tests"]:
            tr["review"].append("Verify confounding differences between delivered arms")
        tr["review"].append("Check model interpretation of source meaning and client obligations")
        if decision.uncertainty:
            tr["review"].append("Interpretation flagged unresolved evidence")
        blocked={bindings[g.placement] for g in decision.gates if g.access!="clear"}
        tr["visual_blocks"]=sorted(blocked)
        terms.creative=decision.variable!="none" or bool(copy_duty(req.question))
        terms.propose=terms.creative or bool(terms.slots)
        return terms,blocked

    def compose(self,q,d,cs,result,balance,terms,root,tr,refs,completed):
        story,edits,tests=offline_story(q,d,cs,result,balance,terms,root,tr,refs,authored=True)
        directive=Directive.model_validate(tr["directive"])
        bindings=tr["semantic_binding"]["placements"]
        flights={v["delivery_id"]:v for v in d["delivery_report"]+d["peer_deliveries"]}
        ads={v["ad_id"]:v for v in d["ads"]}
        def cite(alias,w):
            did=bindings[alias]
            flight=flights[did]
            ad=ads[flight["ad_id"]]
            refs.setdefault(did,f"{ad['ad_id']} separate flight on {flight['delivery_date']}.")
            refs.setdefault(ad["ad_id"],ad["ad_copy"] or "No caption | CTA "+(ad["cta"] or "absent"))
            if w:
                frame=tr["media"][int(w[1:])]
                if frame["delivery"]!=did:
                    raise ValueError("Creative placement mismatch")
                return ad,frame
            return ad,None
        for g in directive.gates:
            ad,frame=cite(g.placement,g.witness)
            if g.access!="clear":
                story+=f" Hold {ad['ad_id']} in {flights[bindings[g.placement]]['scope_id']} for review of the controlling restriction."
            if frame:
                refs[bindings[g.placement]]+=" Inspected detail — "+frame["description"]
                if "ms" in frame:
                    refs[bindings[g.placement]]+=f" At {seconds(frame['ms'])} s within {label(frame['start_ms'],frame['end_ms'])}."
        if directive.focus=="confirmed outcome":
            story+=" Count only confirmed "+q.success_event+" after the qualifying action. Intermediate activity cannot establish completion."
        elif directive.focus=="settlement":
            story+=" Recheck unsettled cohorts after reporting closes. A missing count cannot establish clearance."
        elif directive.focus=="profit":
            story+=" Evaluate contribution after acquisition spend using the applicable account terms."
        elif directive.focus=="eligibility":
            story+=" Apply current placement clearance separately in each eligible scope."
        if completed:
            story+=" Use the arm results for the tested variants. "
            if directive.comparison!="single factor candidate":
                story+="Do not attribute the difference to a single feature."
            else:
                story+="Confirm isolated assignment and matched measurement before drawing a causal conclusion."
        if directive.variable!="none":
            ad,frame=cite(directive.source,directive.witness)
            reference=ad["ad_copy"]
            source=ad["ad_id"]
            instruction=directive.instruction
            if frame and frame.get("segment"):
                source=frame["segment"]
                row=next(r for r in d["video_segment_metrics"] if r["segment_report_id"]==source)
                if row["delivery_id"]!=frame["delivery"] or not row["segment_start_ms"]<=frame["ms"]<row["segment_end_ms"]:
                    raise ValueError("Creative placement mismatch")
                reference=label(row["segment_start_ms"],row["segment_end_ms"])
                instruction+=f" Use the shot observed at {seconds(frame['ms'])} s."
                for s in d["video_segment_metrics"]:
                    if s["delivery_id"]!=frame["delivery"]:
                        continue
                    sid=s["segment_report_id"]
                    refs[sid]=f"{s['delivery_id']} "+label(s["segment_start_ms"],s["segment_end_ms"])
                    if s["playbacks_at_start"] and s["cta_clicks"] is not None:
                        refs[sid]+=f" had {100*s['cta_clicks']/s['playbacks_at_start']:.2f} CTA clicks per 100 starts"
                        if sid==source or not s["segment_start_ms"]:
                            story+=" "+refs[sid]+"."
            elif frame:
                refs[frame["delivery"]]+=" Inspected detail — "+frame["description"]
                instruction+=" Retain the approved visual context."
            target=ad["ad_id"]
            if ad["ad_source"]=="peer":
                if not result:
                    raise ValueError("No client placement for peer test")
                target=max(result,key=result.get)[1]
                story+=" Peer offers and audiences do not establish a comparable benchmark. Preserve client terms."
            change="Subject to approval, test this change only. "+instruction
            edits.append(Creative(source_id=source,ad_variant_id=target,element=directive.variable,
                                  reference=reference,proposed_change=change))
        elif not terms.slots:
            recovered=recover_caption(q,d,result,tr,refs)
            if recovered:
                edits.append(recovered)
                binding=tr["copy_binding"]
                story+=(f" Test only the cited sentence from {binding['source']} on {binding['target']} in "
                        f"{binding['scope']}. The source provides wording, not evidence of lift. "
                        "Confirm price and timing before reserving test spend.")
        if edits:
            change=edits[0].proposed_change
            direction="lower" if q.objective=="cost_per_outcome" else "higher"
            tests.append(Comparison(status="proposed",comparison_id=None,arms=["Current approved version",change],
                 varied=[edits[0].element],held_fixed=["audience","offer","placement","CTA","arm spend","dates",
                     "destination","measurement window","all other creative elements"],
                 decision_rule=f"Randomize disjoint eligible users. Switch only for {direction} settled {q.objective} "
                    f"on {q.success_event} with {q.secondary_metric} {q.secondary_operator} {q.secondary_limit_pct:g}%."))
        if not tests and (terms.slots or REQUIRED.search(q.question) and "only if" not in q.question.lower()):
            raise ValueError("Incomplete creative or test request")
        if not result:
            story+=" Reconsider if settled results and signed approvals support a feasible placement."
        return story,edits,tests
