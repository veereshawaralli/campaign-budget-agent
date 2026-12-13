"""Audit evidence bindings. Unknown prose requires human adjudication."""
import re
import hashlib
import base64
import io
from decimal import Decimal as D
from collections import defaultdict
from PIL import Image,ImageOps


def timestamps(text):
    parts=re.findall(r"(?<!\w)(?:\d+:)?\d+(?:\.\d+)?",text or "")
    return [1000*sum(D(n)*60**i for i,n in enumerate(reversed(p.split(":")))) for p in parts]


def verify_frames(root,frames,fail):
    # Independent sequential decode. Do not trust seek positions, OCR or hashes in the trace.
    batches=defaultdict(list)
    for r in frames:
        batches[r["path"]].append(r)
    for rel,items in batches.items():
        path=(root/rel).resolve()
        if not path.is_relative_to((root/"media").resolve()):
            fail.append("untrusted media path")
            continue
        def check(img,rows):
            for r in rows:
                crop=r["crop_pct"]
                if not 0<crop<=100:
                    fail.append("invalid crop")
                    continue
                im=img.crop((0,0,img.width,int(img.height*crop/100))) if crop<100 else img
                buf=io.BytesIO()
                im.save(buf,format="PNG")
                if hashlib.sha256(base64.b64encode(buf.getvalue())).hexdigest()!=r["frame_sha256"]:
                    fail.append("frame digest")
        if path.suffix.lower()!=".mp4":
            with Image.open(path) as src:
                check(ImageOps.exif_transpose(src).convert("RGB"),items)
            continue
        import av
        by_time=defaultdict(list)
        for r in items:
            by_time[r["ms"]].append(r)
        with av.open(str(path)) as video:
            stream=video.streams.video[0]
            for frame in video.decode(stream):
                if frame.pts is None:
                    continue
                ms=int((frame.pts-(stream.start_time or 0))*stream.time_base*1000)
                if ms in by_time:
                    check(frame.to_image(),by_time.pop(ms))
                if not by_time:
                    break
        if by_time:
            fail.append("nonexistent presentation timestamp")


def check_resolution(t,p,req,expected,flights,scopes,met,alloc,fail,review):
    """Audit the replacement template against independently retrieved records and submitted metrics."""
    resolution=t["explanation_resolution"]
    slots=t["fact_slots"]
    template=resolution["template"]
    keys=set(re.findall(r"\[\[([\w./-]+)\]\]",template))
    remainder=re.sub(r"\[\[[\w./-]+\]\]","",template)
    if keys!=set(slots) or re.search(r"\d|\[\[|\]\]",remainder):
        fail.append("invalid deterministic bindings")
    if not {"balance","policy"}<=keys or any(f"{s}/{a}/allocation" not in keys for s,a in alloc):
        fail.append("missing decision bindings")
    policy=slots.get("policy","")
    if (req["as_of"] not in policy or
            f"{req['secondary_metric']} {req['secondary_operator']} {float(req['secondary_limit_pct']):g}%" not in policy):
        fail.append("wrong policy slot")
    cited={r["source_id"] for r in p["evidence_refs_json"]}
    segment={v["segment_report_id"]:v for v in expected["video_segment_metrics"]}
    local=resolution.get("mode")=="deterministic"
    if local and ("model_answer" in t or p["creative_recommendations_json"] or
                  any(c["status"]=="proposed" for c in p["comparisons_json"])):
        fail.append("invalid local authoring provenance")
    for key,frag in slots.items():
        if key in ("balance","policy") or "/" in key:
            continue
        if key in segment:
            s=segment[key]
            if (key not in cited or not s["playbacks_at_start"] or s["cta_clicks"] is None or
                frag!=f"{s['delivery_id']} {s['segment_start_ms']/1000:g}–{s['segment_end_ms']/1000:g} s had "
                      f"{100*s['cta_clicks']/s['playbacks_at_start']:.2f} CTA clicks per 100 starts"):
                fail.append("wrong segment binding")
        elif key=="priority":
            def rate(pair):
                m=met[pair]
                gain=m["primary"]["value"] if req["objective"]=="net_value" else m["qualifying_outcomes"]
                return -D(str(gain))/D(str(m["spend_usd"])),pair
            expected_order=", then ".join(a+" in "+s for s,a in sorted(alloc,key=rate))
            if frag!="Reserve in this order by observed return per dollar, respecting each limit — "+expected_order+".":
                fail.append("wrong reservation order")
        elif key.startswith("pool_"):
            ad=key[5:]
            group=[met[k] for k in alloc if k[1]==ad]
            count=sum(m["qualifying_outcomes"] for m in group)
            spend=sum(D(str(m["spend_usd"])) for m in group)
            if len(group)<2 or not count or any(m["primary"]["status"]!="confirmed" for m in group) or (
                    frag!=f"Combined {ad} delivered {count} qualifying outcomes on USD {spend:.2f}, USD {spend/count:.2f} each."):
                fail.append("wrong pooled cost")
        elif key.startswith("funnel_"):
            rid=key[7:]
            matches=[r for r in expected["outcome_reports"] if r["report_id"]==rid and r["stage"]=="funnel"
                     and not r["settles_on"] and r["count"] is not None and rid in cited]
            if len(matches)!=1 or frag!=f"{matches[0]['delivery_id']} recorded {matches[0]['count']} {matches[0]['event']}.":
                fail.append("wrong funnel evidence")
        elif key=="combined_guard":
            measures=[met[k] for k in alloc]
            n=sum(m["secondary"]["numerator"] for m in measures)
            d=sum(m["secondary"]["denominator"] for m in measures)
            count=sum(m["qualifying_outcomes"] for m in measures)
            if (not d or len({m["secondary"]["window_days"] for m in measures})!=1 or
                any(m["secondary"]["status"]!="confirmed" for m in measures) or
                frag!=f"Funded cohorts had {count} qualifying outcomes and {n}/{d} for {req['secondary_metric']} ({D(n)*100/d:.2f}%)."):
                fail.append("wrong combined secondary")
        elif key.startswith("conversion_"):
            rid=key[11:]
            rows=[r for r in expected["outcome_reports"] if r["report_id"]==rid and rid in cited
                  and r["stage"]=="funnel" and r["count"] and not r["settles_on"]]
            if len(rows)!=1 or not any(met[k]["delivery_ids"]==[r["delivery_id"]] and
                    frag==f"{r['delivery_id']} qualifying share of {r['event']} was {D(met[k]['qualifying_outcomes'])*100/r['count']:.2f}%."
                    for r in rows for k in alloc):
                fail.append("wrong funnel conversion")
        elif key.startswith("archive_"):
            if not any(not s["eligible"] and f["scope_id"]==sid and sid in cited and f["delivery_id"] in cited
                    and r["delivery_id"]==f["delivery_id"] and r["report_id"] in cited and r["stage"]=="outcome"
                    and r["event"]==req["success_event"] and r["count"] is not None
                    and frag==f"{s['region']} {f['ad_id']} in {sid} had {r['count']} outcomes in an ineligible audience."
                    for sid,s in scopes.items() for f in flights.values() for r in expected["outcome_reports"]):
                fail.append("wrong archive evidence")
        elif not re.fullmatch(r"place_\d+(?:_pending|_cap)?",key):
            fail.append("unverified explanation slot")
    for (sid,ad),m in met.items():
        prefix=f"{sid}/{ad}/"
        marker="[["+prefix+"volume]]"
        if marker not in template:
            fail.append("missing placement evidence")
            continue
        location=re.search(r"\[\[(place_\d+)\]\] — $",template.split(marker)[0])
        if not location or not slots[location[1]].startswith(scopes[sid]["region"]+" "):
            fail.append("wrong placement region")
            continue
        label=location[1]
        part=re.split(r"\[\[place_\d+\]\]",template.split(marker)[1],maxsplit=1)[0]
        if "[["+prefix+"guard]]" not in part or any(not tok.startswith(prefix)
                for tok in re.findall(r"\[\[([^]]+/[^]]+)\]\]",part)):
            fail.append("missing placement guard")
        if (sid,ad) in alloc and "[["+prefix+"allocation]]" not in part:
            fail.append("misplaced booking")
        if m["primary"]["value"] is not None and "[["+prefix+"primary]]" not in part:
            fail.append("missing primary binding")
        for field in ("primary","guard"):
            metric=m["primary" if field=="primary" else "secondary"]
            summary=slots.get(prefix+field,"")
            if not summary and field=="primary" and metric["value"] is None:
                continue
            expected_terms=[metric["name"]]
            if field=="guard":
                expected_terms.append(metric["status"])
                if metric["value"] is not None:
                    expected_terms.append(f"{metric['numerator']}/{metric['denominator']}")
            if any(term not in summary for term in expected_terms):
                fail.append("wrong placement summary")
            if metric["value"] is not None and not re.search(r"(?<![\d.-])"+re.escape(str(metric["value"]))+r"(?![\d.])",summary):
                fail.append("incorrect metric value binding")
        if m["secondary"]["status"]=="pending":
            days=[r["settles_on"] for r in expected["secondary_reports"] if r["delivery_id"] in m["delivery_ids"]
                  and r["metric"]==req["secondary_metric"] and r["settles_on"] and r["report_id"] in cited]
            pending=slots.get(label+"_pending","")
            if (not days or max(days) not in pending or req["decision_deadline"] not in pending
                    or ("after the" in pending)!=(max(days)>req["decision_deadline"])):
                fail.append("wrong pending report binding")
        if label+"_cap" in slots and not any(
                r["scope_id"]==sid and r["ad_id"]==ad and r["limit_id"] in cited and
                r["limit_id"] in slots[label+"_cap"] and r["max_spend_usd"] is not None
                and alloc.get((sid,ad))==D(str(r["max_spend_usd"])) for r in expected["ad_limits"]):
            fail.append("wrong cap binding")
    for item in p["creative_recommendations_json"]:
        sid=item["source_id"]
        if item["element"]=="caption":
            if (not any(x["source_id"]==sid and x["reference"]==item["reference"] and
                        x["ad_variant_id"]==item["ad_variant_id"] for x in t["model_answer"]["recommendations"])
                    or not any(a==item["ad_variant_id"] for s,a in alloc)
                    or not any(a["ad_id"]==sid and item["reference"] and item["reference"] in (a["ad_copy"] or "")
                               for a in t["evidence"]["ads"])):
                fail.append("unsupported caption evidence")
            review.append("Check caption meaning and peer incentive isolation")
            continue
        if sid not in segment or not any(x["ad_variant_id"]==item["ad_variant_id"] and
                (x["source_id"]==sid or (x["reference"]==sid and x["source_id"]==segment[sid]["delivery_id"]))
                for x in t["model_answer"]["recommendations"]):
            fail.append("unsupported original segment selection")
    for v in p["comparisons_json"]:
        if v["status"]!="proposed":
            continue
        if not t["contract"]["slots"] and any(v.get(k) is not None for k in (
                "estimated_cost_usd","available_for_test_usd","fits_budget","fits_deadline","timing","feasible")):
            fail.append("unpriced experiment has financial claims")
        if len(v["varied"])!=1 or len(v["arms"])!=2 or not {"CTA","offer","placement","arm spend"}<=set(v["held_fixed"]):
            fail.append("incomplete controlled experiment")
        target="lower" if req["objective"]=="cost_per_outcome" else "higher"
        if f"{target} settled {req['objective']}" not in v["decision_rule"]:
            fail.append("wrong primary switch direction")
    if not local and any(r["source_id"] not in cited for r in t["model_answer"]["references"]):
        fail.append("unknown original citation")
    review.append("Check deterministic text against the client request" if local else
                  "Check original Gemini claims against the deterministic replacement")
    return template


def check_claims(root,t,p,req,expected,ads,flights,scopes,met,alloc,fail,review):
    text=p["rationale"]
    q=req["question"]
    if "model_answer" in t or "explanation_resolution" in t:
        slots=t.get("fact_slots",{})
        rendered=t.get("model_answer",{}).get("rationale","")
        if "explanation_resolution" in t:
            rendered=check_resolution(t,p,req,expected,flights,scopes,met,alloc,fail,review)
        for token,fragment in slots.items():
            rendered=rendered.replace("[["+token+"]]",fragment)
            if token=="balance":
                if fragment!=f"USD {p['unallocated_budget_usd']:g} unallocated":
                    fail.append("incorrect balance slot")
            elif "/" in token:
                sid,ad,role=token.split("/")
                row=met.get((sid,ad))
                if row is None:
                    review.append("Confirm archive reference "+token)
                    continue
                values={"allocation":[alloc.get((sid,ad))],"volume":[row["spend_usd"],row["qualifying_outcomes"]],
                    "primary":[row["primary"]["value"]],"guard":[row["secondary"].get(n) for n in ("numerator","denominator","value")],
                    "bounds":[row["secondary"].get(n) for n in ("best_pct","worst_pct","tolerable_additional")],
                    "projected_outcomes":[row.get("projected_outcomes")],"projected_net_usd":[row.get("projected_net_usd")]}
                if role=="margin" and row["secondary"]["value"] is not None:
                    g=row["secondary"]
                    gap=abs(D(str(req["secondary_limit_pct"]))-D(100)*g["numerator"]/g["denominator"])
                    verb="clears" if g["meets_limit"] else "misses"
                    if fragment!=f"{ad} in {sid} {verb} the limit by {gap:.2f} percentage points.":
                        fail.append("wrong guard margin")
                elif role=="yield" and (sid,ad) in alloc and row["spend_usd"]:
                    rate=D(row["qualifying_outcomes"])*100/D(str(row["spend_usd"]))
                    if fragment!=f"{ad} in {sid} qualifying outcomes per USD 100 spent {rate:.2f}.":
                        fail.append("wrong yield")
                elif role=="attendance" and (sid,ad) in alloc and "no_show" in req["secondary_metric"]:
                    g=row["secondary"]
                    rate=100-D(100)*g["numerator"]/g["denominator"]
                    if fragment!=f"{ad} in {sid} attendance rate {rate:.2f}%.":
                        fail.append("wrong attendance")
                elif role=="return" and req["objective"]=="net_value" and (sid,ad) in alloc and row["spend_usd"]:
                    ratio=D(str(row["primary"]["value"]))/D(str(row["spend_usd"]))
                    if fragment!=f"{ad} in {sid} net contribution per dollar spent {ratio:.4f}.":
                        fail.append("wrong net rate")
                elif role not in values or ad+" in "+sid not in fragment:
                    fail.append("unbound placement slot "+token)
                elif any(D(n) not in [D(str(v)) for v in values[role] if v is not None]
                         for n in re.findall(r"(?<![\w.])-?\d+(?:\.\d+)?",fragment)):
                    fail.append("wrong slot value "+token)
        if rendered!=text or "[[" in rendered:
            fail.append("mismatched model rationale")
    if len(text.split())<5 or not re.search(r"\b(?:hold|book|allocate|spend|fund|leave|reserve|commit|USD)\b|\$",text,re.I):
        fail.append("missing booking explanation")
    if not re.search(r"\b(?:if|unless|would|revisit|until|change|once|pending|awaits)\b",text,re.I):
        review.append("Missing reversal condition")
    if len(alloc)<len(met) and not re.search("fails|awaits|exclud|cap|weaker|closed|costlier|insufficient|limit|rejected",text,re.I):
        review.append("Explain unfunded alternatives")
    for k,m in met.items():
        region=scopes[k[0]]["region"] or ""
        ad=re.escape(k[1])
        label=r"(?:"+re.escape(region)+"|"+re.escape(k[0])+r" \([^)]*\)) "+ad
        for phrase,field in ((r" spent ([\d.]+) USD","spend_usd"),(r" had (\d+) (?:confirmed )?outcomes","qualifying_outcomes")):
            for n in re.findall(r"(?<!\w)"+label+phrase,text):
                if m[field] is None or D(n)!=D(str(m[field])):
                    fail.append("placement quantity "+str(k))
        for amount in re.findall(r"(?<!\w)"+label+r" (?:USD |\$)(\d+(?:\.\d+)?)",text):
            if D(amount)!=alloc.get(k,0):
                fail.append("wrong booking for "+str(k))
        for sentence in text.split(". "):
            if not re.search(r"\b"+ad+" in (?:"+re.escape(region)+"|"+re.escape(k[0])+r")(?= |$)",sentence):
                continue
            for metric in (m["primary"],m["secondary"]):
                found=re.search(re.escape(metric["name"])+r"\s*[=:]?\s*(-?\d+(?:\.\d+)?)",sentence)
                if found and (metric["value"] is None or abs(float(found[1])-metric["value"])>.005):
                    fail.append("wrong placement metric "+str(k))
            failed=re.search(r"fails at ([\d.]+)%",sentence)
            if failed and (m["secondary"]["meets_limit"] is not False or float(failed[1])!=m["secondary"]["value"]):
                fail.append("wrong rejection "+str(k))
    for amount in re.findall(r"Leave USD ([\d.]+) unallocated",text):
        if D(amount)!=D(str(p["unallocated_budget_usd"])):
            fail.append("wrong balance in rationale")
    segments={x["segment_report_id"]:x for x in expected["video_segment_metrics"]}
    for lo,hi,n in re.findall(r"(\d+(?:\.\d+)?)\D(\d+(?:\.\d+)?) s had ([\d.]+) CTA clicks per 100 starts",text):
        if not any(x["segment_start_ms"]==D(lo)*1000 and x["segment_end_ms"]==D(hi)*1000 and
                   x["playbacks_at_start"] and x["cta_clicks"] is not None and
                   round(100*x["cta_clicks"]/x["playbacks_at_start"],2)==float(n) for x in segments.values()):
            fail.append("unsupported CTA density")
    reports={x["report_id"]:x for table in ("outcome_reports","secondary_reports") for x in expected[table]}
    def numbers(s):
        return {D(v) for v in re.findall(r"(?<![\w.])\d+(?:\.\d+)?",s)}
    import json
    known=numbers(json.dumps([req,expected,ads,flights,scopes,p["decision_metrics_json"],p["allocations_json"],
                              p["unallocated_budget_usd"],t["evidence"]["brief"]],ensure_ascii=False))
    known.update((D(100),D(1),D(0)))
    for segment in segments.values():
        known.update(D(segment[k])/1000 for k in ("segment_start_ms","segment_end_ms"))
        if segment["playbacks_at_start"] and segment["cta_clicks"] is not None:
            known.add(D(str(round(100*segment["cta_clicks"]/segment["playbacks_at_start"],2))))
    booked=[met[k] for k in alloc if k in met]
    volume=sum(x["qualifying_outcomes"] or 0 for x in booked)
    paid=sum(x["spend_usd"] for x in booked)
    known.update((D(volume),D(str(paid))))
    # Only admit derived quantities after their independent, source-specific checks above.
    if "explanation_resolution" in t:
        for k,fragment in t["fact_slots"].items():
            if k.endswith(("/margin","/attendance","/yield","/return")) or k=="combined_guard" or k.startswith("conversion_"):
                known.update(numbers(fragment))
    if volume:
        known.add(D(str(round(paid/volume,2))))
    for x in booked:
        if req["objective"]=="net_value" and x["spend_usd"] and x["primary"]["value"] is not None:
            known.add(abs(round(D(str(x["primary"]["value"]))/D(str(x["spend_usd"])),4)))
        s=x["secondary"]
        if x["spend_usd"] and x["qualifying_outcomes"]:
            known.add(D(str(round(100*x["qualifying_outcomes"]/x["spend_usd"],2))))
        if s["value"] is not None:
            known.add(D(str(round(abs(s["limit"]-s["value"]),2))))
            known.add(round(abs(D(str(s["limit"]))-D(str(s["value"]))),2))
            known.add(D(str(round(100*(s["numerator"]+1)/s["denominator"],2))))
    for ad in {m["ad_variant_id"] for m in booked}:
        group=[m for m in booked if m["ad_variant_id"]==ad]
        if len(group)>1 and "pool_"+ad in t.get("fact_slots",{}):
            amount=sum(D(str(m["spend_usd"])) for m in group)
            count=sum(m["qualifying_outcomes"] or 0 for m in group)
            if count:
                known.update((amount,D(count),round(amount/count,2)))
    if numbers(text)-known:
        fail.append("unverified rationale quantities "+str(sorted(numbers(text)-known)))
    for ad,sid,count in re.findall(r"\b(ad_\w+) in (scope_\w+) had (\d+) outcomes in an ineligible audience",text):
        matching=[i for i,f in flights.items() if (f["scope_id"],f["ad_id"])==(sid,ad)]
        if scopes.get(sid,{}).get("eligible")!=0 or not any(
            r["delivery_id"] in matching and r["event"]==req["success_event"] and r["stage"]=="outcome"
            and r["count"]==int(count) and r["report_id"] in {ref["source_id"] for ref in p["evidence_refs_json"]}
            for r in expected["outcome_reports"]):
            fail.append("archive quantity or audience mismatch")
    approvals={x["limit_id"]:x for x in expected["ad_limits"]}
    for ref in p["evidence_refs_json"]:
        rid,detail=ref["source_id"],ref["detail"]
        if rid==req["case_id"] and (req["objective"] not in detail or req["secondary_metric"] not in detail
                or f"{float(req['budget_usd']):g} USD" not in detail or req["as_of"] not in detail
                or f"{req['secondary_operator']} {float(req['secondary_limit_pct']):g}%" not in detail):
            fail.append("request citation mismatch")
        if rid in ads:
            ad=ads[rid]
            if detail not in (ad["ad_copy"],(ad["ad_copy"] or "No caption")+" | CTA "+(ad["cta"] or "absent")):
                fail.append("ad citation mismatch "+rid)
        if rid in scopes and scopes[rid]["eligible"]:
            scope=scopes[rid]
            if any(str(scope[k]) not in detail for k in ("region","audience","channel","max_spend_usd")):
                fail.append("scope citation mismatch "+rid)
        if rid in approvals:
            lim=approvals[rid]
            if any(str(lim[k]) not in detail for k in ("scope_id","ad_id","max_spend_usd","reason")):
                fail.append("limit citation mismatch "+rid)
        if rid in segments:
            seg=segments[rid]
            n,d=seg["cta_clicks"],seg["playbacks_at_start"]
            if not (f"{n}/{d} CTA clicks" in detail or f"{n} CTA clicks per {d} starts" in detail):
                fail.append("segment citation mismatch "+rid)
        if rid in reports:
            row=reports[rid]
            if numbers(detail)-numbers(json.dumps(row)):
                fail.append("extraneous numbers in report citation "+rid)
            if row["settles_on"]:
                required=["pending",row["settles_on"]]
            elif "metric" in row:
                required=[row["metric"],f"{row['numerator']}/{row['denominator']}",f"{row['window_days']} days"]
            else:
                required=[row["event"],str(row["count"])]
            if row.get("stage")!="funnel":
                required.append(row["delivery_id"])
            if any(not re.search(r"(?<!\w)"+re.escape(x)+r"(?!\w)",detail) for x in required):
                fail.append("report citation mismatch "+rid)
        if rid in flights and " spent " in detail:
            row=flights[rid]
            if not all(str(row[k]) in detail for k in ("spend_usd","delivery_date","scope_id","ad_id")):
                fail.append("flight citation mismatch "+rid)
    verify_frames(root,t["media"],fail)
    for frame in t["media"]:
        if frame.get("segment") in segments:
            source=segments[frame["segment"]]
            if frame.get("delivery")!=source["delivery_id"] or not source["segment_start_ms"]<=frame["ms"]<source["segment_end_ms"]:
                fail.append("frame outside cited delivery")
            if (frame["start_ms"],frame["end_ms"])!=(source["segment_start_ms"],source["segment_end_ms"]):
                fail.append("wrong delivered bounds")
    if t.get("scene_selection"):
        proof=t.get("scene_binding",{})
        originals=t.get("model_answer",{}).get("recommendations",[])
        sid=proof.get("segment")
        cited=segments.get(sid)
        support=[x for x in t["media"] if x.get("segment")==sid and x.get("ms")==proof.get("frame_ms")
                 and x.get("delivery")==proof.get("delivery")]
        if (len(originals)!=1 or not cited or not support or proof["delivery"]!=cited["delivery_id"] or
            originals[0]["source_id"]!=sid or originals[0]["reference"]!=sid or
            originals[0]["proposed_change"]!=proof.get("selection") or
              len(p["creative_recommendations_json"])!=1 or
              p["creative_recommendations_json"][0]["source_id"]!=sid or
              originals[0]["ad_variant_id"]!=p["creative_recommendations_json"][0]["ad_variant_id"] or
            (proof.get("start_ms"),proof.get("end_ms"))!=(cited["segment_start_ms"],cited["segment_end_ms"])):
            fail.append("unbound scene selection")
        elif not any(hashlib.sha256(repr((sid,proof["delivery"],x["ms"],x.get("cue"),x.get("description"),
                       x.get("visible_text"))).encode()).hexdigest()[:16]==proof.get("selection") for x in support):
            fail.append("scene witness mismatch")
        else:
            change=p["creative_recommendations_json"][0]["proposed_change"]
            anchors=re.findall(r" as seen at (\d+(?:\.\d{1,3})?) s\.",change)
            if len(anchors)!=1 or D(anchors[0])*1000!=proof["frame_ms"]:
                fail.append("wrong witnessed playback instant")
        review.append("Confirm requested scene and cue in original footage at the cited frame")
    for item in p["creative_recommendations_json"]:
        sid=item["source_id"]
        if sid in segments:
            row=segments[sid]
            if timestamps(item["reference"])!=[row["segment_start_ms"],row["segment_end_ms"]]:
                fail.append("timestamp mismatch")
            if flights[row["delivery_id"]]["ad_id"]!=item["ad_variant_id"]:
                fail.append("wrong creative attachment")
            support=[v for v in t["media"] if v.get("segment")==sid and v["delivery"]==row["delivery_id"]]
            if not support:
                fail.append("missing video frames")
            for quote in re.findall(r'["“]([^"”]+)["”]',item["proposed_change"]):
                if not any(quote.lower() in (v.get("ocr") or v.get("visible_text") or "").lower() for v in support):
                    fail.append("unsupported visual quotation")
            review.append("Verify OCR, intended shot and mandatory content against original video")
        elif sid in ads and item["reference"] and item["reference"] not in (ads[sid]["ad_copy"] or ""):
            review.append("Check creative reference against asset "+sid)
    for rule in t["contract"]["visual"]:
        i=rule["delivery"]
        matching=[r for r in t["media"] if r["delivery"]==i and r.get("cue")==rule["cue"] and
                  r["crop_pct"]==rule["crop_top_pct"] and (not rule["card"] or r["card"]==rule["card"])]
        if "first second" in rule["quote"].lower():
            matching=[r for r in matching if r.get("ms",1000)<1000]
        passed=any(r.get("present") is True for r in matching) if rule["required"] else (
            bool(matching) and all(r.get("present") is False for r in matching))
        if rule["before_cue"]:
            after=[r for r in t["media"] if r["delivery"]==i and r.get("cue")==rule["before_cue"] and r.get("present")]
            def pos(r):
                return r["card"],r.get("ms",0)
            passed=passed and bool(after) and min(pos(r) for r in matching if r.get("present"))<min(map(pos,after))
        if not passed and any(i in met[k]["delivery_ids"] for k in alloc):
            fail.append("unsupported placement cue "+i)
        review.append("Manually confirm mandatory cue and edit preservation "+i)
    proposals=[v for v in p["comparisons_json"] if v["status"]=="proposed"]
    if re.search(r"\b(?:propose|testable|future test)\b",q,re.I) and not proposals and "only if" not in q.lower():
        fail.append("missing requested experiment")
    for c in proposals:
        fixed={v.lower() for v in c["held_fixed"]}
        if any(v.lower() in fixed for v in c["varied"]):
            fail.append("treatment also held fixed")
        rule=c.get("decision_rule") or ""
        if (req["objective"] not in rule or req["secondary_metric"] not in rule
                or not re.search(re.escape(req["secondary_operator"])+r"\s*"+re.escape(f"{float(req['secondary_limit_pct']):g}")+"%",rule)):
            fail.append("switch rule lacks objective or exact guard")
        if "random" not in rule.lower() or "settled" not in rule.lower():
            review.append("Check randomization and settlement before switching")
    for c in p["comparisons_json"]:
        if c["status"]!="analyzed":
            continue
        for m in met.values():
            ids=m["delivery_ids"]
            if not all(i in c["finding"] for i in ids):
                continue
            for clause in c["finding"].split(". "):
                if not all(i in clause for i in ids) or " spent " not in clause:
                    continue
                arm=re.search(r"spent ([\d.]+) USD for (\d+|None) outcomes",clause)
                if not arm or float(arm[1])!=m["spend_usd"] or arm[2]!=str(m["qualifying_outcomes"]):
                    fail.append("arm accounting "+str(ids))
                x,y=m["primary"],m["secondary"]
                if (f"{x['name']}={x['value']} ({x['status']})" not in clause or
                    f"{y['numerator']}/{y['denominator']} = {y['value']}% ({y['status']}, passes={y['meets_limit']})" not in clause):
                    fail.append("arm settlement or metric "+str(ids))
    if re.search(r"\b(?:audio|sound|voiceover|spoken|audible)\b",q,re.I):
        review.append("No independent audio transcription or synchronization check")
