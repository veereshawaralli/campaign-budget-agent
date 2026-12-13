"""Independent read-only reconstruction. No calls into the planner or its database layer."""
import csv
import json
import re
import sqlite3
from collections import Counter, defaultdict
from decimal import Decimal as D
from fractions import Fraction as F
from pathlib import Path
from .special import verify_proposal
from .oracle import verify
from .claims import check_claims

TABLES = ("case_scopes","delivery_report","outcome_reports","secondary_reports",
          "ads","ad_limits","ab_tests","video_segment_metrics")
KEYS = ("scope_id","delivery_id","report_id","report_id","ad_id","limit_id","comparison_id","segment_report_id")


def key(v):
    return v["scope"]["scope_id"],v["ad_variant_id"]


def same(x,y,tol="0.0001"):
    if x is None or y is None:
        return x is y
    return abs(D(str(x))-D(str(y)))<=D(tol)


class Auditor:
    def __init__(self, root):
        root = Path(root)
        self.root = root
        self.briefs={path.read_text(encoding="utf8") for path in (root/"campaign_briefs").glob("*.md")}
        self.rows = {}
        for name in ("marketing_requests","sample_marketing_requests"):
            with (root/(name+".csv")).open(encoding="utf-8-sig",newline="") as f:
                self.rows.update((x["case_id"],x) for x in csv.DictReader(f))
        self.records = {}
        self.index={}
        self.index_source=self.records
        for table in TABLES:
            db = sqlite3.connect((root/(table+".sqlite")).resolve().as_uri()+"?mode=ro&immutable=1",uri=True)
            db.row_factory = sqlite3.Row
            self.records[table] = [dict(x) for x in db.execute("SELECT * FROM "+table)]
            db.close()
            if table in ("outcome_reports","secondary_reports","ab_tests","video_segment_metrics","ad_limits"):
                index=defaultdict(list)
                for r in self.records[table]:
                    index[r["scope_id" if table=="ad_limits" else "delivery_id"]].append(r)
                self.index[table]=index

    def check(self, trace, plan):
        failed, pending = [], []
        try:
            self.inspect(trace,plan,failed,pending)
        except (KeyError,ValueError,TypeError,IndexError,ArithmeticError,AttributeError,OSError,StopIteration) as err:
            failed.append("Malformed evidence or plan: "+str(err))
        return dict(case_id=plan.get("case_id"),verdict="FAIL" if failed else "REVIEW" if pending else "PASS",
                    errors=sorted(set(failed)), review=sorted(set(pending)),
                    steps=["retrieval","cutoff","metrics","caps","comparisons","citations","decision"])

    def inspect(self,t,p,fail,review):
        cid = p["case_id"]
        raw = self.rows[cid]
        cutoff = raw["as_of"]
        budget = D(raw["budget_usd"])
        limit = F(raw["secondary_limit_pct"])
        op = raw["secondary_operator"]
        review.extend(t["review"])
        if not t.get("model_answer") and not t["review"]:
            review.append("No independent semantic evidence of request coverage")
        if re.search("timestamp|opening edit",raw["question"],re.I) and not p["creative_recommendations_json"]:
            fail.append("missing requested creative")
        for name,value in raw.items():
            seen_value=t["request"].get(name)
            if name in ("budget_usd","outcome_value_usd","incentive_cost_usd","secondary_limit_pct") and value!="":
                if seen_value is None or D(str(seen_value))!=D(value):
                    fail.append("request mismatch "+name)
            elif ("" if seen_value is None else str(seen_value))!=value:
                fail.append("request mismatch "+name)
        if t["plan"]!=p:
            fail.append("trace/output mismatch")
        if t["request"]["case_id"]!=cid or str(t["request"]["as_of"])!=cutoff:
            fail.append("request boundary")
        if not p["rationale"].strip():
            fail.append("missing explanation")
        scopes = {v["scope_id"]:v for v in self.records["case_scopes"] if v["case_id"]==cid}
        ads = {v["ad_id"]:v for v in self.records["ads"] if v["campaign_id"]==raw["campaign_id"]}
        flights = {v["delivery_id"]:v for v in self.records["delivery_report"]
                   if v["scope_id"] in scopes and v["delivery_date"]<=cutoff}
        named = set(re.findall(r"\bdelivery_\w+",raw["question"]))
        if not named and re.search(r"\bpeer\b",raw["question"],re.I):
            targets = {s["region"] for s in scopes.values() if s["eligible"]}
            other = {s["scope_id"] for s in self.records["case_scopes"]
                     if s["case_id"] is None and s["region"] in targets}
            named.update(f["delivery_id"] for f in self.records["delivery_report"] if f["scope_id"] in other)
        peers = {v["delivery_id"]:v for v in self.records["delivery_report"]
                 if v["delivery_id"] in named and v["delivery_date"]<=cutoff
                 and ads.get(v["ad_id"],{}).get("ad_source")=="peer"}
        dd = flights|peers
        valid = {cid,raw["campaign_id"],*scopes,*dd}
        valid.update(v["ad_id"] for v in dd.values())
        valid.update(i for i,v in ads.items() if v["ad_source"]=="peer")
        eligible = {sid for sid,s in scopes.items() if s["eligible"]==1}
        seen = t["evidence"]
        if not hasattr(self,"briefs"):
            self.briefs={path.read_text(encoding="utf8") for path in (self.root/"campaign_briefs").glob("*.md")}
        if seen["brief"] not in self.briefs or raw["campaign_id"] not in seen["brief"]:
            fail.append("wrong brief")
        def bag(rows):
            return Counter(json.dumps(x,sort_keys=True) for x in rows)
        expected = {}
        for table,pk in zip(TABLES,KEYS):
            if table=="case_scopes":
                rows = list(scopes.values())
            elif table=="delivery_report":
                rows = list(flights.values())
            elif table=="ads":
                rows = [v for v in ads.values() if v["ad_id"] in {f["ad_id"] for f in dd.values()}]
                if bag(rows)-bag(seen[table]):
                    fail.append("missing ad")
                if any(ads.get(v["ad_id"])!=v for v in seen[table]):
                    fail.append("foreign ad")
                continue
            else:
                members=scopes if table=="ad_limits" else dd
                field="scope_id" if table=="ad_limits" else "delivery_id"
                if getattr(self,"index_source",None) is self.records:
                    source=(r for member in members for r in self.index[table].get(member,[]))
                else:
                    source=self.records[table]
                rows=[v for v in source if v["reported_on"]<=cutoff and v[field] in members]
            expected[table] = rows
            if bag(rows)!=bag(seen[table]):
                fail.append("retrieval mismatch "+table)
            valid.update(v[pk] for v in rows)
        if bag(seen["peer_deliveries"])!=bag(peers.values()):
            fail.append("reference mismatch")
        citations = {v["source_id"] for v in p["evidence_refs_json"]}
        if not citations<=valid or cid not in citations or any(not r["detail"].strip() for r in p["evidence_refs_json"]):
            fail.append("foreign, future or missing citation")
        for row in expected["ad_limits"]:
            if row["effective_on"]>cutoff and row["limit_id"] in citations:
                fail.append("deferred clearance")
        groups = defaultdict(list)
        for i,f in flights.items():
            if f["scope_id"] in eligible:
                groups[f["scope_id"],f["ad_id"]].append(i)
        met = {key(m):m for m in p["decision_metrics_json"]}
        alloc = {key(a):D(str(a["allocation_usd"])) for a in p["allocations_json"]}
        rest = D(str(p["unallocated_budget_usd"]))
        if set(groups)!=set(met) or len(met)!=len(p["decision_metrics_json"]):
            fail.append("metric coverage")
        if len(alloc)!=len(p["allocations_json"]) or not alloc.keys()<=groups.keys():
            fail.append("duplicate or ineligible booking")
        if rest<0 or sum(alloc.values())+rest!=budget or any(
                v<=0 or v*100!=int(v*100) for v in alloc.values()):
            fail.append("budget conservation")
        caps = {i:D(str(scopes[i]["max_spend_usd"])) if scopes[i]["max_spend_usd"] is not None
                else budget for i in eligible}
        for sid in caps:
            if sum(v for (s,_),v in alloc.items() if s==sid)>caps[sid]:
                fail.append("scope cap "+sid)
        verify(raw,expected,scopes,flights,groups,met,alloc,t,citations,fail,review)
        verify_proposal(raw,expected,seen["brief"],[c for c in p["comparisons_json"]
                        if c["status"]=="proposed"],rest,fail,review)
        self.comparisons(p,expected,ads,flights,rest,fail,review)
        for v in t["media"]:
            import hashlib
            paths = ads[dd[v["delivery"]]["ad_id"]]["media_path"].splitlines()
            if v["path"] not in paths or paths[v["card"]-1]!=v["path"]:
                fail.append("media attribution")
            elif hashlib.sha256((self.root/v["path"]).read_bytes()).hexdigest()!=v["sha256"]:
                fail.append("media hash")
            if v.get("segment"):
                row = next((x for x in expected["video_segment_metrics"] if x["segment_report_id"]==v["segment"]),None)
                if not row or row["delivery_id"]!=v["delivery"] or not row["segment_start_ms"]<=v["ms"]<row["segment_end_ms"]:
                    fail.append("outside playback")
        for item in p["creative_recommendations_json"]:
            if item["source_id"] not in citations:
                fail.append("unsupported creative")
            review.append("Verify creative meaning independently")
        check_claims(self.root,t,p,raw,expected,ads,dd,scopes,met,alloc,fail,review)
        if t.get("route") or "directive" in t:
            from .coverage import verify_directive,obligations
            verify_directive(t,p,expected,dd,alloc,fail,review)
            obligations(t,p,expected,fail,review)
        if "model_answer" in t:
            review.append("Semantic claims require adjudication")

    def comparisons(self,p,raw,ads,flights,rest,fail,review):
        tests = defaultdict(list)
        for x in raw["ab_tests"]:
            tests[x["comparison_id"]].append(x)
        done = {x["comparison_id"]:x for x in p["comparisons_json"] if x["status"]=="analyzed"}
        if len(done)!=sum(x["status"]=="analyzed" for x in p["comparisons_json"]) or done.keys()!=tests.keys():
            fail.append("completed comparison coverage")
        for test,rows in tests.items():
            c = done[test]
            if set(c["arms"])!={r["arm_id"] for r in rows} or any(
                    r["delivery_id"] not in c["finding"] for r in rows):
                fail.append("arm evidence")
            units = [ads[flights[r["delivery_id"]]["ad_id"]] for r in rows]
            differences = [k for k in ("ad_copy","cta","media_path") if len({a[k] for a in units})>1]
            suspect=False
            arm_totals=defaultdict(D)
            dims=defaultdict(set)
            for row in rows:
                i=row["delivery_id"]
                method=row["assignment_method"].lower()
                suspect |= (not re.search(r"\brandom(?:ly|ized|ised|ization)?\b",method) or
                            bool(re.search(r"\bnot\b|(?<!no )\boverlap|opt.in|repeat shoppers|exposed twice",method)))
                flight=flights[i]
                arm_totals[row["arm_id"]]+=D(str(flight["spend_usd"]))
                scope=next(s for s in raw["case_scopes"] if s["scope_id"]==flight["scope_id"])
                for field in ("audience","region","language","platform","device","channel","age_band","os"):
                    dims[field].add(scope.get(field))
                dims["date"].add(flight["delivery_date"])
                found=next((m for m in p["decision_metrics_json"] if i in m["delivery_ids"]),None)
                if found:
                    dims["measurement window"].add(found["secondary"]["window_days"])
                    suspect |= any(found[field]["status"]!="confirmed" for field in ("primary","secondary"))
                if not any(segment.startswith(row["arm_id"]+" [") and repr(i) in segment
                           for segment in c["finding"].split(". ")):
                    fail.append("arm assignment mismatch "+i)
            dims["arm spend"].update(arm_totals.values())
            labels={"ad_copy":"copy","cta":"CTA","media_path":"attachment"}
            actual={labels[x] for x in differences}|{k for k,v in dims.items() if len(v)>1}
            declared=set(c["varied"])
            if "media attached versus text only" in declared:
                declared.add("attachment")
            if actual-declared or actual.intersection(c["held_fixed"]):
                fail.append("missing or misclassified comparison dimension")
            if len(rows)==2:
                for row in rows:
                    i = row["delivery_id"]
                    m = next((m for m in p["decision_metrics_json"] if m["delivery_ids"]==[i]),None)
                    if m and m["secondary"]["status"]=="confirmed":
                        ng = m["secondary"]
                        if f"{ng['numerator']}/{ng['denominator']}" not in c["finding"]:
                            fail.append("arm rate support")
                for dim,label in (("cta","CTA"),("ad_copy","copy"),("media_path","attachment")):
                    if dim in differences and label in c["held_fixed"]:
                        fail.append("falsely held fixed "+label)
            if (suspect or len(actual)!=1 or len(rows)>2) and re.search(r"\b(caused|isolated|solely|proved)\b",c["finding"]+" "+p["rationale"],re.I):
                fail.append("confounded causal claim")
            if suspect or len(rows)>2 or len(actual)!=1:
                review.append("Comparison design requires review "+test)
        for c in p["comparisons_json"]:
            if c["status"]!="proposed":
                continue
            if any(re.search(r"\s(?:and|plus)\s|[+&]",v,re.I) for v in c["varied"]):
                fail.append("multiple intervention dimensions")
            if not c["held_fixed"] or len(c["varied"])!=1 or not c.get("decision_rule"):
                fail.append("uncontrolled proposal")
            if c.get("estimated_cost_usd") is not None:
                cost = D(str(c["estimated_cost_usd"]))
                if D(str(c["available_for_test_usd"]))!=rest or (cost>rest and c["fits_budget"]):
                    fail.append("test finance")
                review.append("Review priced quote and date")
