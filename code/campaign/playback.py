"""Canonical original-media milliseconds. An observation can travel, a citation cannot."""
import hashlib
import re
from decimal import Decimal
from .reference_domains import rows

STAMP=r"(?:\d{1,6}:)?\d{1,10}(?:\.\d{1,9})?"
UNIT=r"(?:milliseconds?|ms|seconds?|secs?|s)"
RANGE=re.compile(rf"(?<![\w.:\-])({STAMP})\s*({UNIT})?\s*(?:[-–—]|\bto\b)\s*({STAMP})\s*({UNIT})?(?!\w|\.\d|:)",re.I)


class TimeError(ValueError):
    def __init__(self,field):
        super().__init__("Creative timestamp mismatch")
        self.field=field


def interval(text,field="reference",*,prose=False):
    m=RANGE.search(text or "")
    if not m:
        raise TimeError(field)
    rest=(text[:m.start()]+text[m.end():]).strip()
    if (rest and not prose) or re.search(r"\d|relative|offset|timecode",rest,re.I):
        raise TimeError(field)
    def ms(token,unit):
        if ":" in token:
            minute,second=token.split(":")
            if len(second.split(".")[0])!=2 or Decimal(second)>=60 or unit.startswith("m"):
                raise TimeError(field)
            value=(Decimal(minute)*60+Decimal(second))*1000
        else:
            value=Decimal(token)*(1 if unit.startswith("m") else 1000)
        if int(value)!=value:
            raise TimeError(field)
        return int(value)
    a,b=(m[2] or m[4] or "s").lower(),(m[4] or m[2] or "s").lower()
    if a.startswith("m")!=b.startswith("m"):
        raise TimeError(field)
    lo,hi=ms(m[1],a),ms(m[3],b)
    if hi<=lo:
        raise TimeError(field)
    return lo,hi


def bounds(row):
    lo,hi=row["segment_start_ms"],row["segment_end_ms"]
    if type(lo)!=int or type(hi)!=int or not 0<=lo<hi:
        raise ValueError("Invalid window")
    return lo,hi


def seconds(ms):
    return f"{ms//1000}.{ms%1000:03d}".rstrip("0").rstrip(".")


def label(lo,hi):
    return f"{seconds(lo)}–{seconds(hi)} s"


def target(q):
    m=re.search(r"\b(?:later|subsequent|showing the|open with the)\s+([^.,;?!]{2,65}?)"
                r"(?=[.,;?!]|$)",q,re.I)
    if m and not re.fullmatch(r"(?:test|experiment|campaign|booking|review|readout|trial)s?",m[1].strip(),re.I):
        return m[1].strip()
    return None


def words(s):
    return {re.sub(r"^select(?:or|ion|ing)?$","select",w.rstrip("s"))
            for w in re.findall(r"\w+",s.lower().replace("pick-up","pickup"))
            if len(w)>2 and w not in {"the","with","shot","scene","segment","opening","clip","showing","and"}}


def supported(q,frame):
    requested=target(q)
    text=" ".join(frame.get(x) or "" for x in ("description","visible_text"))
    if not text.strip():
        return False
    # A generic description has no named binary predicate. A negative observation
    # can never attest to a requested cue or override a specific inspection rule.
    if frame.get("present") is False:
        return (not requested and frame.get("cue")=="Describe the relevant creative" and
                bool((frame.get("description") or "").strip() and (frame.get("visible_text") or "").strip()))
    if not requested:
        return True
    if re.search(r"\b(?:not|no|without|absent|missing|unclear|cannot|isn't)\b",text,re.I):
        return False
    return bool(words(requested)) and words(requested)<=words(text)


def witnesses(question,data,media,verified,as_of):
    flights={r["delivery_id"]:r for r in rows(data,"delivery_report")}
    seen=set()
    result={}
    for row in rows(data,"video_segment_metrics"):
        sid,did=row["segment_report_id"],row["delivery_id"]
        if sid in seen:
            raise ValueError("Ambiguous segment evidence")
        seen.add(sid)
        if sid not in verified or did not in flights or (row.get("reported_on") or "")>str(as_of):
            continue
        flight=flights[did]
        if (flight.get("delivery_date") or "")>str(as_of):
            continue
        lo,hi=bounds(row)
        for f in media:
            if f.get("segment")!=sid:
                continue
            if (f.get("delivery")!=did or (f.get("start_ms"),f.get("end_ms"))!=(lo,hi)
                or type(f.get("ms"))!=int or not lo<=f["ms"]<hi):
                raise ValueError("Creative placement mismatch")
            if supported(question,f):
                token=hashlib.sha256(repr((sid,did,f["ms"],f.get("cue"),f.get("description"),
                                           f.get("visible_text"))).encode()).hexdigest()[:16]
                result[token]=(sid,flight["ad_id"],f["ms"])
    return result


def constrain(schema,payload):
    req=payload["request"]
    proof=witnesses(req["question"],payload["context"],rows(payload,"media"),payload["verified"],req["as_of"])
    if not proof:
        raise ValueError("Missing opening evidence")
    props=schema["properties"]["recommendations"]["items"]["properties"]
    ids=sorted({s for s,a,t in proof.values()})
    props["source_id"]={"type":"string","enum":ids}
    props["reference"]={"type":"string","enum":ids}
    props["ad_variant_id"]={"type":"string","enum":sorted({a for s,a,t in proof.values()})}
    props["proposed_change"]={"type":"string","enum":sorted(proof)}
    return {k:dict(segment=s,ad=a,frame_ms=t) for k,(s,a,t) in proof.items()}


INSTRUCTION="""
For the opening recommendation use ONLY the supplied scene_choices. Select a frame showing the
requested intervention. Set proposed_change to its opaque key, source_id AND reference to the same
segment ID, and ad_variant_id to its ad. Do not write timestamps or a description in those fields.
This supersedes free-text timing instructions. The renderer supplies times and numbers from records.
"""
