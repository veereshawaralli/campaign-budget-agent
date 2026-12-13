"""Adversarial evidence and execution controls. No network, provider responses or paid data."""
import copy
import json
import math
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from campaign.agent import decide
from campaign.store import Store,requests
from campaign.provider import Provider
from campaign.runner import run,fingerprint
from evaluation.audit import Auditor

ROOT=Path(__file__).resolve().parents[2]
DATA=ROOT/"dataset"


class Adversarial(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        db=Store(DATA)
        cls.base=decide(db,requests(DATA,True)[0])[1]
        db.close()
        cls.audit=Auditor(DATA)

    def setUp(self):
        self.t=copy.deepcopy(self.base)
        self.p=self.t["plan"]

    def rejected(self):
        result=self.audit.check(self.t,self.p)
        self.assertEqual(result["verdict"],"FAIL",result)
        self.assertFalse(any("Malformed evidence" in s for s in result["errors"]),result)

    def test_no_generic_review(self):
        verdict=self.audit.check(self.t,self.p)
        self.assertNotIn("Offline baseline. Semantic review required.",verdict["review"])

    def test_timestamp_clock(self):
        self.p["creative_recommendations_json"][0]["reference"]="09:00-09:30"
        self.rejected()

    def test_valid_clock(self):
        self.p["creative_recommendations_json"][0]["reference"]="00:03–00:04"
        self.assertFalse(self.audit.check(self.t,self.p)["errors"])

    def test_reverse_guard(self):
        rule=self.p["comparisons_json"][-1]
        rule["decision_rule"]=rule["decision_rule"].replace("<=",">=")
        self.rejected()

    def test_wrong_bound(self):
        self.t["media"][0]["start_ms"]=2500
        self.rejected()

    def test_incorrect_scoped_primary(self):
        self.p["rationale"]=self.p["rationale"].replace("cost_per_outcome 9","cost_per_outcome 6")
        self.rejected()

    def test_wrong_click_density(self):
        self.p["rationale"]=self.p["rationale"].replace("5.22","1.19")
        self.rejected()

    def test_wrong_arm_outcomes(self):
        c=self.p["comparisons_json"][0]
        c["finding"]=c["finding"].replace("12 outcomes","8 outcomes")
        self.rejected()

    def test_wrong_settlement_in_finding(self):
        c=self.p["comparisons_json"][0]
        c["finding"]=c["finding"].replace("(confirmed)","(pending)")
        self.rejected()

    def test_attached_reference_wrong_total(self):
        x=next(r for r in self.p["evidence_refs_json"] if r["source_id"]=="video-segment_02")
        x["detail"]="3–4 s, 199 CTA clicks per 7 starts."
        self.rejected()

    def test_contradictory_caption(self):
        x=next(r for r in self.p["evidence_refs_json"] if r["source_id"]=="ad_13")
        x["detail"]="FREE LUNCH | CTA shop"
        self.rejected()

    def test_altered_cap(self):
        x=next(r for r in self.p["evidence_refs_json"] if r["source_id"]=="scope_110")
        x["detail"]=x["detail"].replace("70.0","110.0")
        self.rejected()

    def test_repurposed_outcome(self):
        x=next(r for r in self.p["evidence_refs_json"] if r["source_id"].startswith("outcome-report_"))
        x["detail"]+=" Therefore 50000 verified downloads."
        self.rejected()

    def test_missing_mandatory_media(self):
        self.t["contract"]["visual"]=[dict(delivery="delivery_03",required=True,card=None,
               cue="app",crop_top_pct=100,quote="Must show app",before_cue=None)]
        self.rejected()

    def test_unsupported_free_number(self):
        self.p["rationale"]+=" Also expect 712000 orders."
        self.rejected()

    def test_invalid_but_recognized_number(self):
        self.p["rationale"]+=" Boston ad_12 had 12 confirmed outcomes."
        self.rejected()

    def test_model_claim_on_wrong_placement(self):
        self.p["rationale"]+=" Seattle ad_13 spent 72 USD."
        self.rejected()

    def test_repeated_region_different_scope_and_precision(self):
        db=Store(DATA)
        self.addCleanup(db.close)
        q=next(x for x in requests(DATA,True) if x.case_id=="case_02")
        _,trace=decide(db,q)
        self.assertEqual(self.audit.check(trace,trace["plan"])["errors"],[])

    def test_paid_arm_marked_fixed(self):
        self.p["comparisons_json"][0]["held_fixed"].append("attachment")
        self.rejected()

    def test_wrong_assigned_arm(self):
        x=self.p["comparisons_json"][0]
        x["finding"]=x["finding"].replace("arm_01","temporary").replace("arm_02","arm_01").replace("temporary","arm_02")
        self.rejected()

    def test_omitted_attachment_change(self):
        self.p["comparisons_json"][0]["varied"]=["price"]
        self.rejected()

    def test_duplicate_analyzed(self):
        self.p["comparisons_json"].append(copy.deepcopy(self.p["comparisons_json"][0]))
        self.rejected()

    def test_unsafe_claim_after_nonrandom_assignment(self):
        import unittest.mock
        audit=copy.copy(self.audit)
        audit.records=copy.deepcopy(audit.records)
        row=self.t["evidence"]["ab_tests"][0]
        row.update(assignment_method="nonrandom assignment by store staff")
        next(x for x in audit.records["ab_tests"] if x["delivery_id"]==row["delivery_id"]).update(row)
        self.p["comparisons_json"][0]["finding"]+=" The attachment alone caused the gain."
        self.assertIn("confounded causal claim",audit.check(self.t,self.p)["errors"])

    def test_single_change_isolation(self):
        x=self.p["comparisons_json"][-1]
        x["varied"]=["opening shot and CTA"]
        self.rejected()

    def test_bare_review_removal(self):
        self.t["review"]=[]
        self.p["creative_recommendations_json"]=[]
        self.assertNotEqual(self.audit.check(self.t,self.p)["verdict"],"PASS")

    def test_missing_video_frames(self):
        self.t["media"]=[]
        self.rejected()

    def test_altered_frame_digest(self):
        self.t["media"][0]["frame_sha256"]="0"*64
        self.rejected()

    def test_wrong_attachment(self):
        self.p["creative_recommendations_json"][0]["ad_variant_id"]="ad_12"
        self.rejected()

    def test_fabricated_ocr(self):
        self.p["creative_recommendations_json"][0]["proposed_change"]='Open with the visible words “FREE LUNCH GUARANTEED”.'
        self.rejected()

    def test_irrelevant_detail(self):
        self.p["evidence_refs_json"][0]["detail"]="50000 confirmed orders"
        self.rejected()

    def test_cross_placement_rate(self):
        ref=next(x for x in self.p["evidence_refs_json"] if x["source_id"]=="secondary-report_01")
        ref["detail"]="delivery_01 1/30 seven_day_uninstall_rate over 7 days."
        self.rejected()

    def test_missing_answer(self):
        self.p["rationale"]="Everything is fine."
        self.rejected()

    def test_missing_test(self):
        self.p["comparisons_json"]=self.p["comparisons_json"][:1]
        self.rejected()

    def test_missing_guard_in_switch(self):
        self.p["comparisons_json"][-1]["decision_rule"]="Switch when clicks improve."
        self.rejected()

    def test_change_also_fixed(self):
        x=self.p["comparisons_json"][-1]
        x["held_fixed"].append(x["varied"][0])
        self.rejected()

    def test_mutated_request_budget(self):
        self.t["request"]["budget_usd"]=999
        self.rejected()

    def test_bad_primary_unit(self):
        self.p["decision_metrics_json"][0]["primary"]["unit"]="count"
        self.rejected()

    def test_wrong_review_window(self):
        self.p["decision_metrics_json"][0]["secondary"]["window_days"]=1
        self.rejected()

    def test_independent_optimum_under_contract_tampering(self):
        self.t["contract"]["mode"]="packages"
        self.p["allocations_json"]=[]
        self.p["unallocated_budget_usd"]=180
        self.rejected()

    def test_package_mode_historical_bypass(self):
        self.t["contract"]["mode"]="packages"
        self.p["allocations_json"][1]["ad_variant_id"]="ad_13"
        self.rejected()

    def test_shared_flag_cannot_hide_suboptimal(self):
        self.t["contract"]["shared"]=[dict(ads=["ad_13"],amount=150,source_id="case_01",quote="x")]
        self.p["allocations_json"][0]["allocation_usd"]-=10
        self.p["unallocated_budget_usd"]+=10
        self.rejected()

    def test_negative_observed_value(self):
        self.p["decision_metrics_json"][0]["primary"]["value"]=-1
        self.rejected()

    def test_additional_visual_block_unenforced(self):
        self.t["visual_blocks"]=["delivery_03"]
        self.rejected()

    def test_bad_arm_spend(self):
        c=self.p["comparisons_json"][0]
        c["finding"]=c["finding"].replace("spent 72","spent 79")
        self.rejected()

    def test_wrong_scoped_dollars_in_rationale(self):
        self.p["rationale"]+=" Book Boston ad_12 USD 110."
        self.rejected()


class Controls(unittest.TestCase):
    def setUp(self):
        self.cfg=json.loads((ROOT/"code/provider.example.json").read_text())
        self.cfg["max_cost_usd"]=1

    def test_nonfinite_ceiling(self):
        self.cfg["max_cost_usd"]=float("nan")
        with self.assertRaises(ValueError):
            Provider(self.cfg,None)

    def test_negative_token_budget(self):
        self.cfg["max_completion_tokens"]=-3
        with self.assertRaises(ValueError):
            Provider(self.cfg,None)

    def test_unpriced_host(self):
        self.cfg["prices_per_million"][self.cfg["text_model"]]["output"]=0
        with self.assertRaises(ValueError):
            Provider(self.cfg,None)

    def test_key_on_untrusted_endpoint(self):
        self.cfg["base_url"]="https://example.invalid/v1"
        with self.assertRaises(ValueError):
            Provider(self.cfg,None)

    def test_changed_checkpoint(self):
        with tempfile.TemporaryDirectory() as td:
            folder,_=run(DATA,"baseline",{},Path(td))
            file=next((folder/"traces").glob("*.json"))
            tr=json.loads(file.read_text(encoding="utf8"))
            tr["plan"]["rationale"]="Tampered but structurally valid"
            file.write_text(json.dumps(tr),encoding="utf8")
            with self.assertRaises(ValueError):
                run(DATA,"baseline",{},Path(td))

    def test_repeated_problem_inputs(self):
        self.assertNotEqual(fingerprint(DATA,{},"development"),fingerprint(DATA,{},"baseline"))

    def test_ocr_runtime_cache_key(self):
        before=fingerprint(DATA,{},"baseline")
        with patch.dict(os.environ,{"CAMPAIGN_OCR_VERSION":"reconfigured"}):
            self.assertNotEqual(before,fingerprint(DATA,{},"baseline"))

    def test_no_unknown_usage_restart(self):
        with tempfile.TemporaryDirectory() as td:
            f=Path(td)/"usage.jsonl"
            f.write_text('{"cost_usd":null}\n',encoding="utf8")
            with self.assertRaises(ValueError):
                Provider(self.cfg,f)
