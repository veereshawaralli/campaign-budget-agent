"""Auditor mutations touch only in-memory copies. No prediction inputs are patched."""
from pathlib import Path
import copy
import json
import sqlite3
import tempfile
import unittest
from campaign.agent import decide
from campaign.store import Store,requests
from campaign.media import decode,ocr
from campaign.provider import Provider
from campaign.runner import run,usage_report
from campaign.schema import Plan
from evaluation.audit import Auditor
from evaluation.sample import RESERVED

ROOT=Path(__file__).resolve().parents[2]/"dataset"


class Evidence(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.store=Store(ROOT)
        cls.sample=requests(ROOT,True)[0]
        _,cls.clean=decide(cls.store,cls.sample)
        cls.judge=Auditor(ROOT)

    @classmethod
    def tearDownClass(cls):
        cls.store.close()

    def verify_bad(self,trace,why):
        result=self.judge.check(trace,trace["plan"])
        self.assertEqual(result["verdict"],"FAIL")
        self.assertTrue(any(why in x for x in result["errors"]),result)

    def test_baseline_clean(self):
        tr=self.clean
        Plan.model_validate(tr["plan"]).validate_budget(self.sample)
        self.assertEqual(self.judge.check(tr,tr["plan"])["errors"],[])
        self.assertTrue(all(3000<=x["ms"]<4000 for x in tr["media"]))
        self.assertEqual(len(RESERVED),9)
        self.assertNotIn(self.sample.case_id,RESERVED)

    def test_read_only(self):
        with self.assertRaises(sqlite3.OperationalError):
            self.store.db.execute("CREATE TABLE db_ads.attempt (x)")
        self.assertTrue(all(row["reported_on"]<=str(self.sample.as_of) for table in
            ("ad_limits","outcome_reports","secondary_reports","ab_tests","video_segment_metrics")
            for row in self.clean["evidence"][table]))

    def test_wrong_scope_citation(self):
        tr=copy.deepcopy(self.clean)
        foreign=next(v for v in self.judge.records["case_scopes"] if v["case_id"]!=self.sample.case_id)
        tr["plan"]["evidence_refs_json"].append(dict(source_id=foreign["scope_id"],detail="wrong market"))
        self.verify_bad(tr,"citation")

    def test_future_report(self):
        tr=copy.deepcopy(self.clean)
        rows=tr["evidence"]["outcome_reports"]
        rows.append(dict(rows[0],reported_on="2099-12-01"))
        self.verify_bad(tr,"retrieval mismatch")

    def test_duplicated_snapshot(self):
        tr=copy.deepcopy(self.clean)
        tr["evidence"]["secondary_reports"] *= 2
        self.verify_bad(tr,"retrieval mismatch")

    def test_incorrect_limit_pass(self):
        tr=copy.deepcopy(self.clean)
        tr["plan"]["decision_metrics_json"][0]["secondary"]["meets_limit"]=True
        self.verify_bad(tr,"secondary arithmetic")

    def test_overdrawn_shared_scope(self):
        tr=copy.deepcopy(self.clean)
        tr["plan"]["allocations_json"][0]["allocation_usd"]+=1
        tr["plan"]["unallocated_budget_usd"]-=1
        self.verify_bad(tr,"scope cap")

    def test_fabricated_timestamp(self):
        tr=copy.deepcopy(self.clean)
        tr["plan"]["creative_recommendations_json"][0]["reference"]="800–850 s"
        self.verify_bad(tr,"timestamp mismatch")

    def test_test_charged_to_rollout(self):
        tr=copy.deepcopy(self.clean)
        tr["plan"]["comparisons_json"][-1].update(estimated_cost_usd=10,
                     available_for_test_usd=15,fits_budget=True)
        tr["plan"]["unallocated_budget_usd"]-=10
        self.verify_bad(tr,"budget conservation")

    def test_false_causal_claim(self):
        tr=copy.deepcopy(self.clean)
        # A separate in-memory counterfactual catalog, preserving source consistency.
        auditor=copy.copy(self.judge)
        auditor.records=copy.deepcopy(auditor.records)
        changed=tr["evidence"]["ads"][0]
        changed["cta"]="different action"
        next(r for r in auditor.records["ads"] if r["ad_id"]==changed["ad_id"]).update(changed)
        tr["plan"]["comparisons_json"][0]["finding"]+=" The image alone caused the lift."
        self.assertIn("confounded causal claim",auditor.check(tr,tr["plan"])["errors"])

    def test_dominated_hold(self):
        tr=copy.deepcopy(self.clean)
        tr["plan"]["allocations_json"][0]["allocation_usd"]-=1
        tr["plan"]["unallocated_budget_usd"]+=1
        self.verify_bad(tr,"dominated plan")

    def test_real_playback_window_swap(self):
        # Test the extractor only. No scored campaign decision is generated.
        req=next(x for x in requests(ROOT,False) if x.case_id=="case_126")
        d=self.store.load(req)
        ids=sorted({r["delivery_id"] for r in d["video_segment_metrics"]})
        ads={a["ad_id"]:a for a in d["ads"]}
        media=[ads[next(f["ad_id"] for f in d["delivery_report"] if f["delivery_id"]==i)] for i in ids]
        self.assertEqual(media[0]["media_path"],media[1]["media_path"])
        windows=[[r for r in d["video_segment_metrics"] if r["delivery_id"]==i] for i in ids]
        def get(ad,segs):
            shots=list(decode(ROOT,ad,segs,step=650))
            self.assertTrue(all(v["start_ms"]<=v["ms"]<v["end_ms"] for v,_ in shots))
            return shots
        original=[get(a,w) for a,w in zip(media,windows)]
        swapped=[get(a,w) for a,w in zip(media,reversed(windows))]
        digests=lambda batch:[r["frame_sha256"] for r,_ in batch]
        self.assertNotEqual(digests(original[0]),digests(original[1]))
        self.assertEqual(list(map(digests,original)),list(map(digests,reversed(swapped))))

    def test_ordered_gallery(self):
        ad = self.store.db.execute("select * from ads where media_path like '%'||char(10)||'%' order by length(media_path) desc limit 1").fetchone()
        cards = list(decode(ROOT,ad,[]))
        self.assertEqual([v["path"] for v,_ in cards],ad["media_path"].splitlines())
        self.assertEqual([v["card"] for v,_ in cards],list(range(1,len(cards)+1)))

    def test_actual_media_ocr_and_cropping(self):
        ad = self.store.db.execute("select * from ads where ad_id='ad_71'").fetchone()
        shots = [next(decode(ROOT,ad,[],crop_pct=n))[1] for n in (100,76)]
        full,cropped = ocr(shots)
        if full is None:
            self.skipTest("No local OCR engine")
        self.assertIn("MAHAVEER",full.upper())
        self.assertNotIn("MAHAVEER",cropped.upper())

    def test_real_cutoff_invariance(self):
        from campaign.evidence import snapshot
        # Retrieval and reconciliation only, no recommendations or scored predictions.
        chosen = []
        for r in requests(ROOT,False):
            if r.case_id in ("case_164","case_323"):
                evidence = self.store.load(r)
                rows = [v for v in evidence["outcome_reports"] if v["delivery_id"] in
                        ("delivery_923","delivery_1061") and v["stage"]=="outcome"]
                self.assertTrue(all(v["reported_on"]<=str(r.as_of) for v in rows))
                chosen.append(snapshot(rows,str(r.as_of),set(),True)["count"])
        self.assertEqual(sorted(chosen),[13,23])

    def test_local_ocr_when_available(self):
        texts=[r["ocr"] for r in self.clean["media"]]
        if not any(x is not None for x in texts):
            self.skipTest("No installed OCR engine")
        self.assertTrue(any("order ahead" in x.lower() for x in texts))

    def test_provider_network_disabled(self):
        with self.assertRaises(ValueError):
            Provider(dict(base_url="https://example.org/v1",max_cost_usd=0),None)
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ValueError):
                run(ROOT,"scored",{},Path(tmp))

    def test_empty_usage(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)
            usage=usage_report(p/"report.md",p/"absent",{},1)
            self.assertEqual(usage["calls"],0)
            self.assertEqual(usage["cost"],0)
