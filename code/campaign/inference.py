"""Cost-conscious context and visual routing. No credential or transport access."""
from hashlib import sha256
import json
import re

VISUAL=re.compile(r"\b(?:visual\w*|on[- ]screen|silent|sound|footage|subtitle\w*|overlay\w*|"
                  r"openings?|shot\w*|playback\w*|timestamp\w*|artwork|gallery|carousel|actual art|clips?|framing|"
                  r"images?|appears?|visible|depict\w*|crop\w*|graphics?|read the actual peer creative|"
                  r"first second|first frame|video\w*|photograph\w*|trafficking|asset\w*|pickup card)\b",re.I)


def visual_need(question,data,terms,flight,reason):
    delivery=flight["delivery_id"]
    if delivery in terms.inspect or any(r.delivery==delivery for r in terms.visual):
        return "model or mandatory cue"
    if any(a["delivery_id"]==delivery for a in data["ab_tests"]):
        return "completed comparison"
    if VISUAL.search(reason) or re.search(r"must show|must retain|shows? the|packaging|keep the|production note",reason,re.I):
        return "placement evidence"
    if VISUAL.search(question) or (terms.creative and not terms.inspect):
        return "client creative question"
    return None


def wire_schema(cls):
    """Drop generated display titles only. Keep validation constraints and defaults."""
    def visit(x):
        if isinstance(x,list):
            return [visit(v) for v in x]
        if isinstance(x,dict):
            return {k:visit(v) for k,v in x.items() if k!="title"}
        return x
    return visit(cls.model_json_schema())


def compress_text(value):
    """Factor repeated long strings, leaving the first occurrence and all IDs intact."""
    first={}
    def visit(v,path):
        if isinstance(v,dict):
            return {k:visit(x,path+[k]) for k,x in v.items()}
        if isinstance(v,list):
            return [visit(x,path+[i]) for i,x in enumerate(v)]
        if isinstance(v,str) and len(v)>110:
            if v in first:
                return {"same_text_at":first[v]}
            first[v]=path
        return v
    return visit(value,[])


def frame_identity(batch):
    return [{k:v for k,v in row.items() if k in (
        "sha256","frame_sha256","card","crop_pct","ms","start_ms","end_ms")} for row,_ in batch]


def vision_proof(frame,cue,observation):
    identity=frame_identity([(frame,None)])[0]
    return sha256(json.dumps([identity,cue,observation],sort_keys=True,
                             separators=(",",":"),allow_nan=False).encode()).hexdigest()


def observation_key(body,batch,endpoint):
    # The request already binds image bytes, model, cue, prompt and schema.
    meta=json.dumps([endpoint,frame_identity(batch)],sort_keys=True,separators=(",",":")).encode()
    return sha256(meta+b"\0"+body).hexdigest()


def step_ms(rule,question,assigned):
    if rule or re.search(r"first second|split.second|transition|before .*appears",question,re.I):
        return 350
    return 800


def vision_tokens(images):
    """Reported separately from provider telemetry. Upper estimate for GPT-5.4 mini high detail."""
    import base64
    import struct
    import math
    total=0
    for image in images:
        w,h=struct.unpack(">II",base64.b64decode(image[:32])[16:24])
        total+=math.ceil(1.2*min(2500,math.ceil(w/32)*math.ceil(h/32)))
    return total
