"""Single-writer, durable preflight and settlement journal."""
import json
import math
import os
from decimal import Decimal
from urllib.parse import urlparse


def check_config(cfg,ledger):
    u=urlparse(cfg["base_url"])
    local=u.hostname in ("127.0.0.1","localhost","::1")
    if (ledger is None or u.username or u.password or u.query or u.fragment or not u.hostname
            or u.scheme not in (("http","https") if local else ("https",))):
        raise ValueError("Trusted endpoint and persistent billing journal required")
    if not local and not cfg.get("key_env"):
        raise ValueError("Missing credential name")
    if cfg.get("key_env")=="OPENAI_API_KEY" and (u.hostname!="api.openai.com" or u.port not in (None,443)):
        raise ValueError("Refusing to forward OpenAI credential")
    for field,default,maximum in [("max_completion_tokens",0,32768),("max_calls",5000,10000),
                                  ("timeout_seconds",90,300),("image_reserve_tokens",8192,100000)]:
        n=cfg.get(field,default)
        if type(n)!=int or not 0<n<=maximum:
            raise ValueError("Invalid "+field)
    cap=cfg.get("max_cost_usd",0)
    if type(cap) not in (int,float) or not math.isfinite(cap) or cap<=0:
        raise ValueError("Invalid spending ceiling")
    for model in [cfg["text_model"],cfg["vision_model"]]:
        rates=cfg["prices_per_million"].get(model,{})
        if not {"input","output"}<=rates.keys() or any(
            type(v) not in (int,float) or not math.isfinite(v) or v<0 or
            (not local and v==0 and k!="cached") for k,v in rates.items()):
            raise ValueError("Invalid prices for "+model)
    return local


def entries(path):
    calls={}
    if path.exists():
        for i,line in enumerate(path.read_text(encoding="utf8").splitlines()):
            e=json.loads(line)
            key=e.get("call_id",str(i))
            if key in calls and (calls[key]["cost_usd"] is not None or
                    e.get("request_hash")!=calls[key].get("request_hash")):
                raise ValueError("Invalid billing sequence")
            calls[key]=e
    return list(calls.values())


def resume(path):
    events=entries(path)
    total=Decimal(0)
    for e in events:
        n=e["cost_usd"]
        if type(n) not in (int,float) or not math.isfinite(n) or n<0 or e.get("overrun"):
            raise ValueError("Unresolved billing. Reconcile before resuming.")
        total+=Decimal(str(n))
    return total,len(events)


def append(path,event):
    with path.open("a",encoding="utf8",newline="\n") as f:
        f.write(json.dumps(event,allow_nan=False)+"\n")
        f.flush()
        os.fsync(f.fileno())
    if event.get("stage") in ("A","B"):
        from hashlib import sha256
        from .runner import write_atomic
        write_atomic(path.with_suffix(".sha256"),sha256(path.read_bytes()).hexdigest())


def price(rates,inp,out,cached=0):
    if any(type(n)!=int or n<0 for n in (inp,out,cached)) or cached>inp:
        raise ValueError("Invalid usage")
    return ((inp-cached)*Decimal(str(rates["input"]))+
        cached*Decimal(str(rates.get("cached",rates["input"])))+
        out*Decimal(str(rates["output"])))/1000000
