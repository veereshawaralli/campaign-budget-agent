"""Typed evidence slots for authored numerical prose. Only the renderer prints quantities."""
import re


def facts(trace,selected,rest):
    slots={"balance":f"USD {rest/100:g} unallocated"}
    for c in trace["candidates"]:
        sid,ad=c["key"]
        m=c["metric"]
        s=m["secondary"]
        p=m["primary"]
        prefix=f"{sid}/{ad}/"
        tag=f"{ad} in {sid}"
        if (sid,ad) in selected:
            slots[prefix+"allocation"]=f"book {tag} for USD {selected[sid,ad]/100:g}"
        slots[prefix+"volume"]=f"{tag} spent USD {m['spend_usd']:g} for {m['qualifying_outcomes']} outcomes" if m["qualifying_outcomes"] is not None else f"{tag} outcomes {p['status']}"
        if p["value"] is not None:
            slots[prefix+"primary"]=f"{tag} {p['name']} {p['value']} {p['unit']}"
        slots[prefix+"guard"]=f"{tag} {s['name']} {s['status']}"
        if s["value"] is not None:
            slots[prefix+"guard"]+=f" {s['numerator']}/{s['denominator']} ({s['value']}%)"
        if s.get("worst_pct") is not None:
            slots[prefix+"bounds"]=f"{tag} {s['best_pct']}% to {s['worst_pct']}%, tolerating {s['tolerable_additional']} more"
        for k in ("projected_outcomes","projected_net_usd"):
            if m.get(k) is not None:
                slots[prefix+k]=f"{tag} {k} {m[k]}"
    for row in trace["evidence"]["video_segment_metrics"]:
        if row["playbacks_at_start"] and row["cta_clicks"] is not None:
            slots[row["segment_report_id"]]=(
                f"{row['delivery_id']} {row['segment_start_ms']/1000:g}–{row['segment_end_ms']/1000:g} s had "
                f"{100*row['cta_clicks']/row['playbacks_at_start']:.2f} CTA clicks per 100 starts")
    return slots


def render(template,slots):
    pattern=r"\[\[([a-zA-Z_0-9./-]+)\]\]"
    plain=re.sub(pattern,"",template)
    if "[[" in plain or "]]" in plain or re.search(r"(?<![\w.])\d",plain):
        raise ValueError("Unbound numerical claim in rationale")
    def replace(m):
        if m[1] not in slots:
            raise ValueError("Unsupported evidence slot")
        return slots[m[1]]
    return re.sub(pattern,replace,template)
