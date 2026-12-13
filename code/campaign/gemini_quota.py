"""Durable application request ledger. A shared cap applies in addition to each model cap."""
from datetime import datetime, timedelta, time as midnight
from zoneinfo import ZoneInfo
import hashlib
import json
import sqlite3
import time
import uuid

PACIFIC=ZoneInfo("America/Los_Angeles")
PRIMARY="gemini-3.5-flash-lite"
SECONDARY="gemini-3.1-flash-lite"
MODELS=(PRIMARY,SECONDARY)
MAXIMUM={"rpm":12,"tpm":200000,"rpd":450,"validation_calls":40,
         "max_attempts":3,"timeout_ms":90000,"max_output_tokens":8192}


def validate(cfg):
    fixed={"provider":"Gemini Developer API","primary":PRIMARY,"secondary":SECONDARY,
           "key_env":"GEMINI_API_KEY","tier":"free","max_cost_usd":0,"batch_size":1}
    if set(cfg)!=fixed.keys()|MAXIMUM.keys() or any(cfg.get(k)!=v or type(cfg[k])!=type(v) for k,v in fixed.items()):
        raise ValueError("Only the pinned free-tier profile is allowed")
    if any(type(cfg[k])!=int or not 0<cfg[k]<=n for k,n in MAXIMUM.items()):
        raise ValueError("Quota or execution bound outside free profile")


def day(ts):
    return datetime.fromtimestamp(ts,PACIFIC).date().isoformat()


def reset(ts):
    return datetime.combine(datetime.fromtimestamp(ts,PACIFIC).date()+timedelta(days=1),
                            midnight.min,PACIFIC).timestamp()


class QuotaStop(RuntimeError):
    pass


class Ledger:
    @classmethod
    def read_only(cls,path,cfg):
        """Inspect checkpoints without creating tables or permitting reservations."""
        validate(cfg)
        ledger=cls.__new__(cls)
        ledger.cfg=cfg.copy()
        ledger.now=time.time
        ledger.db=sqlite3.connect(path.resolve().as_uri()+"?mode=ro",uri=True)
        ledger.db.row_factory=sqlite3.Row
        return ledger

    def __init__(self,path,cfg,now=time.time,sleep=time.sleep):
        validate(cfg)
        self.cfg,self.now,self.sleep=cfg.copy(),now,sleep
        self.db=sqlite3.connect(path,timeout=10)
        self.db.row_factory=sqlite3.Row
        self.db.execute("PRAGMA synchronous=FULL")
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS calls(
          id TEXT PRIMARY KEY, model TEXT NOT NULL, task TEXT NOT NULL, cid TEXT NOT NULL,
          key TEXT NOT NULL, started REAL NOT NULL, day TEXT NOT NULL, reserve INTEGER NOT NULL,
          attempt INTEGER NOT NULL, state TEXT NOT NULL, cooldown REAL DEFAULT 0,
          event TEXT, answer TEXT);
        CREATE INDEX IF NOT EXISTS by_key ON calls(key,state);
        CREATE INDEX IF NOT EXISTS by_day ON calls(day,started);
        """)

    def close(self):
        self.db.close()

    def events(self):
        for row in self.db.execute("SELECT * FROM calls ORDER BY rowid"):
            if row["event"]:
                yield json.loads(row["event"])
            else:
                yield dict(call_id=row["id"],case_id=row["cid"],model=row["model"],task=row["task"],
                           attempt=row["attempt"],state="uncertain",cost_usd=None,started=row["started"])

    def stats(self):
        now=self.now()
        out={"pacific_day":day(now),"reset_epoch":reset(now),"limits":self.cfg,
             "validation_attempts":self.db.execute(
                 "SELECT count(*) FROM calls WHERE coalesce(json_extract(event,'$.purpose'),'validation')!='production'").fetchone()[0]}
        out["cooldown_until_epoch"]=max(0,self.db.execute(
            "SELECT coalesce(max(cooldown),0) FROM calls").fetchone()[0])
        out["attempts_by_state"]={r[0]:r[1] for r in self.db.execute(
            "SELECT state,count(*) FROM calls GROUP BY state")}
        for m in (None,*MODELS):
            args=(m,m)
            daily=self.db.execute("SELECT count(*) FROM calls WHERE (? IS NULL OR model=?) AND day=?",
                                  (*args,day(now))).fetchone()[0]
            rpm,tpm=self.db.execute("""SELECT count(*),coalesce(sum(reserve),0) FROM calls
                WHERE (? IS NULL OR model=?) AND started>?""",(*args,now-60)).fetchone()
            out[m or "shared"]=dict(rpd=daily,rpm=rpm,reserved_tpm=tpm,
                                     remaining_daily=max(0,self.cfg["rpd"]-daily))
        return out

    def cached(self,key):
        row=self.db.execute("SELECT answer,event FROM calls WHERE key=? AND state='complete' ORDER BY rowid DESC LIMIT 1",
                            (key,)).fetchone()
        if not row:
            return None
        event=json.loads(row["event"])
        if hashlib.sha256(row["answer"].encode()).hexdigest()!=event["answer_sha256"] or event["request_hash"]!=key:
            raise QuotaStop("Cached response integrity failure")
        return row["answer"],event

    def terminal(self,key):
        """Inspect before reserving. The transaction below remains the final duplicate guard."""
        row=self.db.execute("SELECT * FROM calls WHERE key=? ORDER BY rowid DESC LIMIT 1",(key,)).fetchone()
        if not row or row["state"] in ("transient","limited"):
            return None
        if row["state"]=="uncertain":
            raise QuotaStop("Unknown delivery status. Reconcile before further calls")
        event=json.loads(row["event"])
        if any(event.get(k)!=row[c] for k,c in (("call_id","id"),("request_hash","key"),
               ("case_id","cid"),("model","model"),("task","task"),("state","state"),("attempt","attempt"))):
            raise QuotaStop("Cached response integrity failure")
        return event

    def attempted(self,key):
        """Include transient and uncertain rows when choosing a request schema."""
        return self.db.execute("SELECT 1 FROM calls WHERE key=? LIMIT 1",(key,)).fetchone() is not None

    def reserve(self,model,task,cid,key,bound,*,parent=None):
        if model not in MODELS or not 0<bound<=self.cfg["tpm"]:
            raise QuotaStop("Unknown model or input exceeds local TPM limit")
        for _ in range(12):
            with self.db:
                self.db.execute("BEGIN IMMEDIATE")
                now=self.now()
                if self.db.execute("SELECT 1 FROM calls WHERE state='uncertain'").fetchone():
                    raise QuotaStop("Unknown delivery status. Reconcile before further calls")
                if self.db.execute("SELECT 1 FROM calls WHERE started>?",(now+1,)).fetchone():
                    raise QuotaStop("Clock moved backwards")
                history=self.db.execute("SELECT state FROM calls WHERE key=? ORDER BY rowid",(key,)).fetchall()
                for row in history:
                    if row[0]=="complete":
                        raise QuotaStop("Request already completed")
                    if row[0]=="invalid":
                        raise QuotaStop("Terminal invalid response")
                    if row[0] not in ("transient","limited"):
                        raise QuotaStop("Terminal rejected request")
                offset=0
                if parent is not None:
                    if (key==parent["request_hash"] or self.terminal(parent["request_hash"])!=parent
                        or parent["state"]!="invalid" or "correction_of" in parent or
                        (parent["model"],parent["task"],parent["case_id"])!=(model,task,cid)):
                        raise QuotaStop("Invalid correction origin")
                    offset=parent["attempt"]
                    prior=self.db.execute("SELECT key FROM calls WHERE json_extract(event,'$.correction_of')=?",
                                          (parent["call_id"],)).fetchall()
                    if any(r["key"]!=key for r in prior):
                        raise QuotaStop("Different correction already attempted")
                if offset+len(history)>=self.cfg["max_attempts"]:
                    raise QuotaStop("Request attempt limit reached")
                stats=self.stats()
                production=hasattr(self,"scored_ids")
                if production and hasattr(self,"production_ceiling"):
                    used=self.db.execute("SELECT count(*) FROM calls WHERE json_extract(event,'$.purpose')='production'").fetchone()[0]
                    if used>=self.production_ceiling:
                        raise QuotaStop("Cumulative production ceiling")
                if production and (cid not in self.scored_ids or self.session_left<=0):
                    raise QuotaStop("Outside authorized production session")
                if not production and stats["validation_attempts"]>=self.cfg["validation_calls"]:
                    raise QuotaStop("Cumulative validation attempt limit")
                until=self.db.execute("SELECT coalesce(max(cooldown),0) FROM calls").fetchone()[0]
                for label in ("shared",model):
                    quota=stats[label]
                    if not quota["remaining_daily"]:
                        raise QuotaStop("Daily limit. Wait for Pacific reset")
                    if quota["rpm"]>=self.cfg["rpm"] or quota["reserved_tpm"]+bound>self.cfg["tpm"]:
                        oldest=self.db.execute("SELECT min(started) FROM calls WHERE started>?",(now-60,)).fetchone()[0]
                        until=max(until,oldest+60.2)
                last=self.db.execute("SELECT max(started) FROM calls").fetchone()[0]
                if last is not None:
                    until=max(until,last+60/self.cfg["rpm"]+.1)
                if until<=now:
                    call_id=uuid.uuid4().hex
                    self.db.execute("""INSERT INTO calls(id,model,task,cid,key,started,day,reserve,attempt,state)
                             VALUES(?,?,?,?,?,?,?,?,?,'uncertain')""",
                        (call_id,model,task,cid,key,now,day(now),bound,len(history)+1))
                    event=dict(call_id=call_id,provider=self.cfg["provider"],case_id=cid,model=model,
                                task=task,request_hash=key,attempt=len(history)+1,started=now,
                                reserved_tokens=bound,cost_usd=0)
                    if production:
                        self.session_left-=1
                        event.update(purpose="production")
                    if parent:
                        event.update(correction_of=parent["call_id"],original_request_hash=parent["request_hash"])
                    return event
            if until-now>125:
                raise QuotaStop("Provider cooldown active. Check status before resuming")
            self.sleep(until-now)
        raise QuotaStop("Local pacing wait bound reached")

    def finish(self,event,state,answer=None,cooldown=0):
        if state=="complete" and not answer:
            raise ValueError("Missing completed response")
        event["state"]=state
        with self.db:
            n=self.db.execute("""UPDATE calls SET state=?,answer=?,event=?,cooldown=?,
                reserve=max(reserve,?) WHERE id=? AND state='uncertain'""",
                (state,answer,json.dumps(event,allow_nan=False),cooldown,event.get("total_tokens",0),
                 event["call_id"])).rowcount
            if n!=1:
                raise QuotaStop("Unexpected request settlement")
