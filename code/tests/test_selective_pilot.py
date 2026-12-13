"""Offline unit tests. No Stage B execution, credentials, or network."""
from unittest import TestCase
from unittest.mock import Mock,patch
from pathlib import Path
from tempfile import TemporaryDirectory
import gemini_stage_b as stage
from campaign.gemini import Gemini
from campaign.decision_text import needs_author,local_explanation
from campaign.authoring import caption
from campaign.schema import Creative,Comparison,Request
from evaluation.claims import check_resolution
from evaluation.sample import RESERVED
from datetime import date


class Selective(TestCase):
    def setUp(self):
        self.req=Request(case_id="invented",campaign_id="checkout",as_of=date(2026,1,1),
            decision_deadline=date(2026,1,5),question="Show the combined cost across both markets and the percentage-point cushion.",
            budget_usd=70,objective="cost_per_outcome",secondary_metric="fault",secondary_operator="<=",
            secondary_limit_pct=8,success_event="delivered",outcome_value_usd=None,incentive_cost_usd=None)
        self.selected={("red","item"):4500,("blue","item"):2500}
        self.contract=dict(mode="divisible",propose=False,creative=False,slots=[],partial=[],shared=[])
        self.data=dict(case_scopes=[dict(scope_id=s,region=s.upper(),eligible=1,max_spend_usd=100) for s,_ in self.selected],
            ads=[dict(ad_id="item",ad_source="campaign",media_path="",ad_copy="Review the setup. Verify the invoice before submitting.")],
            ab_tests=[],ad_limits=[],secondary_reports=[],outcome_reports=[],video_segment_metrics=[],peer_deliveries=[])
        self.tr=dict(review=[],evidence=self.data,contract=self.contract,candidates=[],media=[])
        for sid,spend,count in (("red",60,20),("blue",40,5)):
            m=dict(delivery_ids=[sid+"-flight"],qualifying_outcomes=count,spend_usd=spend,
                primary=dict(name="cost_per_outcome",value=spend/count,unit="USD",status="confirmed"),
                secondary=dict(name="fault",status="confirmed",numerator=1,denominator=20,value=5.0,
                               meets_limit=True,window_days=5,limit=8))
            self.tr["candidates"].append(dict(key=[sid,"item"],reasons=[],room_cents=8000,selected=[],metric=m))
        self.refs={}
        self.test=Comparison(status="proposed",comparison_id=None,arms=["a","b"],varied=["caption"],
                             held_fixed=["offer"],decision_rule="TBD")
        self.item=Creative(source_id="item",ad_variant_id="item",element="caption",
            reference="Verify the invoice",proposed_change="unverified draft")

    def local(self):
        return local_explanation(self.req,self.tr,self.selected,0,self.refs)[0]

    def test_pool_uses_ratio_of_sums(self):
        self.assertIn("USD 4.00 each",self.local())
        self.assertNotIn("5.50 each",self.local())

    def test_independent_detects_mutated_aggregate(self):
        self.local()
        self.tr["fact_slots"]["pool_item"]="USD 5.50 each"
        errors=[]
        check_resolution(self.tr,dict(evidence_refs_json=[],creative_recommendations_json=[],comparisons_json=[]),
            self.req.model_dump(mode="json"),self.data,{}, {r["scope_id"]:r for r in self.data["case_scopes"]},
            {tuple(c["key"]):c["metric"] for c in self.tr["candidates"]},self.selected,errors,[])
        self.assertEqual(errors,["wrong pooled cost"])

    def test_no_new_explanation_or_fake_model_answer(self):
        g=Gemini(Mock(cfg={}),None,selective=True)
        g.ask=Mock(side_effect=AssertionError("unexpected call"))
        text,creative,tests=g.explain(self.req,self.tr,self.selected,0,[],self.refs)
        self.assertIn("3.00 percentage points",text)
        self.assertNotIn("model_answer",self.tr)
        self.assertFalse(creative or tests)
        g.ask.assert_not_called()

    def test_net_contribution_rank_uses_rates(self):
        self.req.objective="net_value"
        for c,n in zip(self.tr["candidates"],[30,25]):
            c["metric"]["primary"].update(value=n,name="net_value")
        text=self.local()
        self.assertIn("0.6250",text)
        self.assertIn("item in blue, then item in red",text)

    def test_confirmed_volume_rank(self):
        self.req.objective="max_confirmed_outcomes"
        for c in self.tr["candidates"]:
            c["metric"]["primary"].update(name=self.req.objective,value=c["metric"]["qualifying_outcomes"],unit="count")
        self.assertIn("item in red, then item in blue",self.local())

    def test_per_hundred_and_funnel(self):
        self.req.question="Report orders per $100 and share of funnel starts."
        self.data["outcome_reports"].append(dict(stage="funnel",delivery_id="blue-flight",event="starts",
             count=20,reported_on="2025-12-31",settles_on=None,report_id="source"))
        text=self.local()
        self.assertIn("25.00%",text)
        self.assertIn("12.50",text)
        self.assertIn("source",self.refs)
        self.data["outcome_reports"][0]["reported_on"]="2026-01-02"
        self.assertNotIn("25.00%",self.local())

    def test_shared_and_fixed(self):
        self.contract.update(shared=[dict(source_id="cap",quote="Signed shared limit")],mode="fixed")
        text=self.local()
        self.assertIn("whole reservations",text)
        self.assertIn("shared limit",text)
        self.assertNotIn("Reserve in this order",text)

    def test_package_distinct_from_observed(self):
        self.contract.update(mode="packages",packages=[dict(source_id="signed",quote="authorized option")])
        self.tr["candidates"][0]["metric"]["projected_outcomes"]=24
        self.assertIn("projected_outcomes 24",self.local())
        self.assertIn("signed",self.refs)

    def test_model_or_request_can_require_author(self):
        for text in ("Write a different caption","Inspect peer benefits","Select a timestamp","Propose a test"):
            self.assertTrue(needs_author(text,{}))
        for key in ("propose","creative","slots"):
            self.assertTrue(needs_author("Plan a renewal",{key:True}))
        self.assertFalse(needs_author("Choose the best creative by cost",{}))

    def test_caption_uses_source_and_switch_rule(self):
        edit,test,_=caption(self.req,self.tr,self.item,self.test,self.selected,{"item":"cited"})
        self.assertIn("before submitting",edit.proposed_change)
        self.assertNotIn("unverified draft",edit.proposed_change)
        self.assertIn("lower settled cost_per_outcome",test.decision_rule)
        self.assertIn("fault <= 8%",test.decision_rule)

    def test_caption_rejects_fabricated_phrase(self):
        self.item.reference="Free worldwide shipping"
        with self.assertRaises(ValueError):caption(self.req,self.tr,self.item,self.test,self.selected,{"item":"cited"})

    def test_peer_requires_visual_evidence_and_preserves_offer(self):
        self.item.source_id="peer"
        self.item.reference="Free shipping"
        self.data["ads"][0]["ad_copy"]="Check delivery at checkout."
        self.data["ads"].append(dict(ad_id="peer",ad_source="peer",ad_copy="Free shipping and coupons."))
        self.data["peer_deliveries"]=[dict(delivery_id="other",ad_id="peer")]
        with self.assertRaises(ValueError):caption(self.req,self.tr,self.item,self.test,self.selected,{"peer":"cited"})
        self.tr["media"]=[dict(delivery="other",description="Product grid")]
        edit,test,why=caption(self.req,self.tr,self.item,self.test,self.selected,{"peer":"cited"})
        self.assertNotIn("Free shipping",edit.proposed_change)
        self.assertIn("offer",test.held_fixed)
        self.assertIn("benchmark",why)

    def test_manifest_is_frozen_and_isolated(self):
        ids=stage.manifest()
        self.assertEqual(len(ids),9)
        self.assertFalse(set(ids)&RESERVED)
        self.assertNotIn(stage.a.CID,ids)

    def test_later_cases_do_not_inflate_stage_a(self):
        store=Mock(cfg=stage.a.read(stage.a.CONFIG))
        store.stats.return_value={"reset_epoch":0}
        store.events.return_value=[dict(case_id=cid,attempt=1,task="contract",state="complete",total_tokens=50)
                                   for cid in ("first","second")]
        self.assertEqual(stage.a.usage(store,"first")["total_tokens"],50)
        self.assertEqual(stage.a.usage(store)["total_tokens"],100)

    def test_gate_requires_fresh_human_review(self):
        with TemporaryDirectory() as d,patch.object(stage.a,"directory",return_value=Path(d)),patch.object(stage.a,"review",return_value=False):
            (Path(d)/"review.json").write_text("{}")
            with self.assertRaises(ValueError):stage.gate({},Mock())

    def test_gate_rejects_uncertain_history(self):
        with TemporaryDirectory() as d,patch.object(stage.a,"directory",return_value=Path(d)),patch.object(stage.a,"review",return_value=True):
            (Path(d)/"review.json").write_text("{}")
            ledger=Mock()
            ledger.stats.return_value=dict(validation_attempts=8,shared=dict(remaining_daily=400),
                                            attempts_by_state={"uncertain":1})
            with self.assertRaises(ValueError):stage.gate(dict(validation_calls=40),ledger)

    def test_local_provenance_cannot_claim_model_output(self):
        ledger=Mock()
        ledger.events.return_value=[]
        with self.assertRaises(ValueError):
            stage.verify(dict(request={"case_id":stage.manifest()[0]},execution_mode="gemini-free-stage-b",usage=[],
                model_answer={},explanation_resolution={"mode":"deterministic"}),ledger)
