"""Additional deterministic evidence for the author, extracted without case labels."""
import re


def words(text):
    return re.findall(r"\w+",(text or "").lower())


def overlap(a,b):
    return len({w for w in words(a) if len(w)>3}&set(words(b)))


def extra_context(req, data, cs, result, refs):
    lines = []
    question = req.question.lower()
    regions = {s["scope_id"]:s["region"] or s["country"] for s in data["case_scopes"]}
    if re.search(r"archive|audience|overseas|historic|ineligible",question):
        archive = [c for c in cs if "ineligible scope" in c.reasons and c.metric.qualifying_outcomes]
        if archive:
            c = max(archive,key=lambda c:(regions[c.key[0]].lower() in question,c.metric.qualifying_outcomes))
            f = next(v for v in data["delivery_report"] if v["delivery_id"] in c.metric.delivery_ids)
            line = f"{regions[c.key[0]]} {c.key[1]} in {c.key[0]} had {c.metric.qualifying_outcomes} outcomes in an ineligible audience."
            refs[f["delivery_id"]] = line
            refs[c.key[0]] = "Ineligible scope for the requested rollout."
            for r in data["outcome_reports"]:
                if r["report_id"] in c.selected:
                    refs[r["report_id"]] = f"{f['delivery_id']} recorded {r['count']} {r['event']}."
            lines.append(line)
    booked = [c for c in cs if c.key in result]
    if booked and re.search(r"combined|across|together",question):
        n = sum(c.metric.qualifying_outcomes or 0 for c in booked)
        spend = sum(c.metric.spend_usd for c in booked)
        if n:
            lines.append(f"Combined {n} outcomes on USD {spend:g}, USD {spend/n:.2f} each.")
    for c in booked:
        m,s = c.metric,c.metric.secondary
        tag = f"{regions[c.key[0]]} {c.key[1]}"
        if re.search("per .100|per hundred",question):
            lines.append(f"{tag} had {100*m.qualifying_outcomes/m.spend_usd:.2f} per USD 100.")
        if re.search(r"cushion|percentage.point|how close",question) and s.value is not None:
            lines.append(f"{tag} clears by {abs(s.limit-s.value):.2f} percentage points.")
        if re.search("additional return|second substitution",question) and s.denominator:
            lines.append(f"{tag} with one more failure would reach {100*(s.numerator+1)/s.denominator:.2f}%.")
        if re.search("order starts|form.submission|install chart",question):
            for row in data["outcome_reports"]:
                if row["stage"]=="funnel" and row["delivery_id"] in m.delivery_ids and row["count"]:
                    refs[row["report_id"]] = f"{row['event']} count {row['count']}."
                    lines.append(f"{tag} has {m.qualifying_outcomes} outcomes against {row['count']} {row['event']}.")
    return lines


def copy_experiment(req, data, result, refs):
    """Mine a relevant line from actual copy. Never promise an unapproved peer benefit."""
    if not result:
        return None
    peer = "peer" in req.question.lower()
    choices = [v for v in data["ads"] if v["ad_copy"] and v["ad_source"]==("peer" if peer else "campaign")]
    if not choices:
        return None
    ad = max(choices, key=lambda v:overlap(req.question,v["ad_copy"]))
    sentences = re.split(r"(?<=[.!?])\s+",ad["ad_copy"])
    def relevance(text):
        w = words(text)
        common = sum(" ".join(pair) in req.question.lower() for pair in zip(w,w[1:]))
        return common,overlap(req.question,text)
    sentence = max(sentences,key=relevance)
    if overlap(req.question,sentence)<2:
        return None
    refs[ad["ad_id"]] = ad["ad_copy"]
    if peer:
        for f in data["peer_deliveries"]:
            if f["ad_id"]==ad["ad_id"]:
                refs[f["delivery_id"]] = f"Separate flight on {f['delivery_date']} for {ad['brand']}."
        proposal = "Clarify the existing delivery terms without adding any discount or changing the offer."
        reason = f"The peer combines incentives in “{ad['ad_copy']}”. The different offer and flight preclude a direct benchmark."
    else:
        proposal = "Test this instruction in the existing caption: "+sentence
        reason = "Use the qualifying action in the test caption."
    return next(iter(result))[1],ad["ad_id"],sentence,proposal,reason
