"""No transport. Exercise a missing experiment and independent evidence checks."""
import unittest
from types import SimpleNamespace
from unittest.mock import patch
from campaign.efficient import Efficient
from campaign.terms import Contract
from evaluation.coverage import verify_directive


class MissingInstruction(unittest.TestCase):
    def setUp(self):
        self.q=SimpleNamespace(question="Write a testable sentence telling buyers when to confirm their delivery address before payment.",
             objective="cost_per_outcome",success_event="completed order",secondary_metric="refunds",
             secondary_operator="<=",secondary_limit_pct=5,as_of="2026-02-02")
        self.line="Confirm your delivery address before payment."
        self.data=dict(peer_deliveries=[],ads=[dict(ad_id="A",ad_source="campaign",ad_copy=self.line),
                     dict(ad_id="B",ad_source="campaign",ad_copy="Finish checkout.")],
                     delivery_report=[dict(delivery_id=k,scope_id="S",ad_id=k,delivery_date="2026-01-01") for k in "AB"])
        self.tr=dict(evidence=self.data,directive=dict(gates=[],focus="settlement",comparison="unrelated",variable="none",
                 instruction=None,source=None,witness=None,uncertainty=False),
                 semantic_binding=dict(placements={"p0":"A","p1":"B"}),media=[],review=[],visual_blocks=[],
                 request={"question":self.q.question,"as_of":self.q.as_of,"success_event":self.q.success_event,
                          "objective":self.q.objective,"secondary_metric":self.q.secondary_metric,
                          "secondary_operator":"<=","secondary_limit_pct":5})
        self.refs={"A":self.line,"B":"Finish checkout."}

    def compose(self):
        with patch("campaign.efficient.offline_story",return_value=("Book.",[],[])):
            return Efficient.compose(None,self.q,self.data,[],{("S","B"):80},0,Contract(),None,self.tr,self.refs,[])

    def test_verbatim(self):
        _,edits,tests=self.compose()
        self.assertEqual(edits[0].reference,self.line)
        self.assertEqual(edits[0].ad_variant_id,"B")
        self.assertEqual(self.tr["directive"]["variable"],"none")
        self.assertIn("completed order",tests[0].decision_rule)
        self.assertIn("<= 5%",tests[0].decision_rule)
        self.assertTrue(self.tr["review"])

    def test_peer(self):
        self.data["ads"][0]["ad_source"]="peer"
        with self.assertRaises(ValueError):self.compose()

    def test_future(self):
        self.data["delivery_report"][0]["delivery_date"]="2027-01-01"
        with self.assertRaises(ValueError):self.compose()

    def test_ambiguous(self):
        self.data["ads"][0]["ad_copy"]+=" Confirm the delivery address once payment clears."
        with self.assertRaises(ValueError):self.compose()

    def test_incentive(self):
        self.data["ads"][0]["ad_copy"]="Confirm your delivery address before payment for a free gift."
        with self.assertRaises(ValueError):self.compose()

    def test_no_source(self):
        self.refs.pop("A")
        with self.assertRaises(ValueError):self.compose()

    def test_no_visual_substitution(self):
        self.q.question="Propose an opening shot test."
        with self.assertRaises(ValueError):self.compose()

    def test_tamper(self):
        _,edits,tests=self.compose()
        plan=dict(creative_recommendations_json=[edits[0].model_dump()],comparisons_json=[tests[0].model_dump()],
                  evidence_refs_json=[dict(source_id=k,detail=v) for k,v in self.refs.items()])
        def check():
            fail=[]
            verify_directive(self.tr,plan,dict(self.data,ad_limits=[]),{x["delivery_id"]:x for x in self.data["delivery_report"]},
                             {("S","B"):80},fail,[])
            return fail
        self.assertEqual(check(),[])
        plan["creative_recommendations_json"][0]["proposed_change"]="Invented text"
        self.assertTrue(check())


class RecoveryQueue(unittest.TestCase):
    def test_isolated_bad_record_does_not_halt_following_case(self):
        import production as prod
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from contextlib import ExitStack
        import json
        from pilot import inputs,Lab
        from campaign.agent import decide
        q,d=inputs("synthetic_margin")
        qs=[q.model_copy(update={"case_id":f"case_{n}"}) for n in range(500)]
        visited=[]
        def run(source,req,provider):
            visited.append(req.case_id)
            if len(visited)==1:
                raise ValueError("Incomplete creative or test request")
            if len(visited)==3:
                raise prod.QuotaStop("Daily limit. Wait for Pacific reset")
            return decide(source,req)
        with TemporaryDirectory() as tmp, ExitStack() as stack:
            stack.enter_context(patch.object(prod,"WORK",Path(tmp)))
            stack.enter_context(patch.object(prod.runner,"fingerprint",return_value="synthetic"))
            stack.enter_context(patch.object(prod,"requests",return_value=qs))
            stack.enter_context(patch.object(prod,"Store",return_value=SimpleNamespace(load=lambda req:d,close=lambda:None)))
            stack.enter_context(patch.object(prod,"decide",side_effect=run))
            stack.enter_context(patch.object(prod,"Auditor",return_value=SimpleNamespace(
                check=lambda t,p:dict(case_id=p["case_id"],verdict="REVIEW",review=["test only"],errors=[],steps=[]))))
            with self.assertRaises(prod.QuotaStop):
                prod.execute()
            folder=Path(tmp)/"offline-feasibility"/"synthetic"
            self.assertEqual(len(visited),3)
            self.assertTrue((folder/"traces"/"case_1.json").exists())
            self.assertEqual(set(json.loads((folder/"recovery_queue.json").read_bytes())),{"case_0","case_2"})
            self.assertFalse((folder/"offline_only.csv").exists())

    def test_mandatory_wire(self):
        import production as prod
        from campaign.gemini import request_parts
        from campaign.gemini_quota import PRIMARY
        from campaign.directive import Directive,PROMPT
        packet=dict(placements={"p0":dict(gate=False)},observations={},controlled_test_required=True)
        request,*_=request_parts(prod.pilot.read(prod.pilot.CONFIG),PRIMARY,"brief",PROMPT,packet,Directive,[],[])
        fields=request["config"].response_json_schema["properties"]
        self.assertNotIn("none",fields["variable"]["enum"])
        self.assertEqual(fields["source"]["enum"],["p0"])
