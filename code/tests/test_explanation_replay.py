"""Synthetic evidence, and no dependency on participant checkpoints."""
import unittest
from unittest.mock import Mock
from pathlib import Path
from campaign.agent import decide
from campaign.facts import facts,render
from campaign.gemini import Gemini,Contract,Answer
from campaign.gemini_quota import QuotaStop
from campaign.provider import Creative,Comparison
import gemini_pilot as pilot
from pilot import Lab,inputs


class Authoring(unittest.TestCase):
    def setUp(self):
        self.req,self.data=inputs("synthetic_margin")
        self.plan,self.trace=decide(Lab(Path("dataset")),self.req)
        self.selected={(r.scope.scope_id,r.ad_variant_id):round(r.allocation_usd*100) for r in self.plan.allocations_json}
        self.balance=round(self.plan.unallocated_budget_usd*100)
        self.refs={x.source_id:x.detail for x in self.plan.evidence_refs_json}
        self.answer=Answer(rationale="Spend $999 [[town/south/allocation]] and 90% of budget",
                           references=[],recommendations=[],proposals=[],unresolved=[])
    def resolve(self):
        from campaign.authoring import grounded
        slots=facts(self.trace,self.selected,self.balance)
        answer=grounded(self.req,self.trace,self.selected,self.balance,self.refs,self.answer,slots)
        self.bound=slots
        return answer,render(answer.rationale,slots)

    def test_original_failure(self):
        with self.assertRaisesRegex(ValueError,"Unbound numerical claim"):
            render(self.answer.rationale,facts(self.trace,self.selected,self.balance))

    def test_no_literal_or_unfunded_leak(self):
        answer,text=self.resolve()
        self.assertNotIn("999",text)
        self.assertNotIn("90%",text)
        self.assertIn("net_value",text)
        self.assertIn("USD 10 unallocated",text)
        self.assertIn("town/south/allocation",self.trace["explanation_resolution"]["invalid_slots"])
        self.assertIn("999",self.answer.rationale)

    def test_missing_and_malformed_slots(self):
        for template in ["[[other/unit/primary]]","[[balance]","all good", "Use [[town/north/volume]] as profit"]:
            self.answer.rationale=template
            _,text=self.resolve()
            self.assertNotIn("[[",text)
            self.assertIn("north",text)
            self.assertNotIn("as profit",text)

    def test_unknown_citation_stops(self):
        from campaign.schema import Ref
        self.answer.references=[Ref(source_id="absent",detail="invalid")]
        with self.assertRaises(ValueError): self.resolve()

    def test_generated_reference_details_quarantined(self):
        from campaign.schema import Ref
        self.answer.references=[Ref(source_id=self.req.case_id,detail="Sales 999")]
        answer,_=self.resolve()
        self.assertEqual(answer.references[0].detail,self.refs[self.req.case_id])

    def test_other_objective_and_bounds(self):
        self.req,self.data=inputs("synthetic_routing")
        self.plan,self.trace=decide(Lab(Path("dataset")),self.req)
        self.selected={(r.scope.scope_id,r.ad_variant_id):round(r.allocation_usd*100) for r in self.plan.allocations_json}
        self.balance=round(self.plan.unallocated_budget_usd*100)
        self.refs={x.source_id:x.detail for x in self.plan.evidence_refs_json}
        _,text=self.resolve()
        self.assertIn("tolerating",text)

    def video(self):
        data=self.trace["evidence"]
        row=dict(segment_report_id="clip",delivery_id="flight0",segment_start_ms=2500,segment_end_ms=3500,
                 cta_clicks=2,playbacks_at_start=60)
        data["video_segment_metrics"]=[row]
        self.trace["media"]=[dict(delivery="flight0",segment="clip",ms=2600,start_ms=2500,end_ms=3500,
             ocr="Try the app",visible_text="Try the app",description="A phone")]
        self.refs["clip"]="2 CTA clicks per 60 starts"
        self.answer.recommendations=[Creative(source_id="flight0",reference="clip",ad_variant_id="north",
            element="opening-shot",proposed_change="Start at 2.5 to 3.5 seconds with 'Try the app'")]
        self.answer.proposals=[Comparison(status="proposed",comparison_id=None,arms=["A","B"],varied=["opening-shot"],
            held_fixed=["audience","offer"],decision_rule="net_value <= 88%",estimated_cost_usd=999,
            available_for_test_usd=777,fits_budget=True,fits_deadline=True,feasible=True)]

    def test_segment_mapping_and_unquoted_finance(self):
        self.video()
        a,text=self.resolve()
        edit=a.recommendations[0]
        self.assertEqual(edit.source_id,"clip")
        self.assertEqual(edit.reference,"2.5–3.5 s")
        self.assertIn("Try the app",edit.proposed_change)
        self.assertIn("3.33 CTA clicks",text)
        test=a.proposals[0]
        self.assertTrue(all(getattr(test,k) is None for k in ("estimated_cost_usd","available_for_test_usd",
            "fits_budget","fits_deadline","feasible","timing")))
        self.assertNotIn("88%",test.decision_rule)
        self.assertIn("routing_error_rate <= 3%",test.decision_rule)

    def test_reject_wrong_segment_or_quote(self):
        for key,value in [("source_id","other"),("ad_variant_id","south"),("reference","other"),
                          ("proposed_change","Show 'invented'"),("proposed_change","Open at 1 to 9 seconds")]:
            self.video()
            setattr(self.answer.recommendations[0],key,value)
            with self.subTest(key=key),self.assertRaises(ValueError): self.resolve()

    def test_no_end_boundary_frame(self):
        self.video()
        self.trace["media"][0]["ms"]=3500
        with self.assertRaises(ValueError): self.resolve()

    def test_no_second_treatment(self):
        self.video()
        self.answer.proposals[0].varied.append("offer")
        with self.assertRaises(ValueError): self.resolve()

    def test_raw_diagnostic(self):
        self.assertIn("Unbound numerical claim",pilot.local_diagnostic(ValueError("Unbound numerical claim in rationale")))

    def independent(self,mutate):
        from evaluation.claims import check_resolution
        import re
        self.video()
        self.data["video_segment_metrics"]=[dict(segment_report_id="clip",delivery_id="flight0",
            segment_start_ms=2500,segment_end_ms=3500,cta_clicks=2,playbacks_at_start=60)]
        a,text=self.resolve()
        t=self.trace
        t["model_answer"]=self.answer.model_dump()
        keys=set(re.findall(r"\[\[(.*?)\]\]",a.rationale))
        t["fact_slots"]={k:v for k,v in self.bound.items() if k in keys}
        p=self.plan.model_dump(mode="json")
        p.update(rationale=text,creative_recommendations_json=[a.recommendations[0].model_dump()],
                 comparisons_json=[a.proposals[0].model_dump()])
        p["evidence_refs_json"].append({"source_id":"clip","detail":self.refs["clip"]})
        mutate(t,p)
        errors=[]
        check_resolution(t,p,self.req.model_dump(mode="json"),self.data,
             {v["delivery_id"]:v for v in self.data["delivery_report"]},
             {v["scope_id"]:v for v in self.data["case_scopes"]},
             {(m["scope"]["scope_id"],m["ad_variant_id"]):m for m in p["decision_metrics_json"]},
             {k:v/100 for k,v in self.selected.items()},errors,[])
        return errors

    def test_clean_resolution_independent(self):
        self.assertFalse(self.independent(lambda t,p:None))

    def test_mutated_segment_density(self):
        self.assertIn("wrong segment binding",self.independent(lambda t,p:t["fact_slots"].update(clip="made up")))

    def test_mutated_scope(self):
        self.assertIn("wrong placement region",self.independent(lambda t,p:t["fact_slots"].update(place_1="elsewhere")))

    def test_mutated_finance(self):
        self.assertIn("unpriced experiment has financial claims",
                      self.independent(lambda t,p:p["comparisons_json"][0].update(feasible=True)))

    def test_mutated_switch(self):
        self.assertIn("wrong primary switch direction",
                      self.independent(lambda t,p:p["comparisons_json"][0].update(decision_rule="lower settled net_value")))

    def test_missing_original_choice(self):
        self.assertIn("unsupported original segment selection",
                      self.independent(lambda t,p:t["model_answer"].update(recommendations=[])))

    def test_no_budget_drift(self):
        self.balance+=1
        with self.assertRaisesRegex(ValueError,"budget"): self.resolve()

    def test_cache_only_miss_never_reserves(self):
        ledger=Mock(cfg=pilot.read(pilot.CONFIG))
        ledger.cached.return_value=None
        provider=Gemini(ledger,None,cache_only=True)
        with self.assertRaises(QuotaStop):
            provider.ask("explanation","p",{},Answer,dict(request={"case_id":"synthetic"},usage=[]))
        ledger.reserve.assert_not_called()
