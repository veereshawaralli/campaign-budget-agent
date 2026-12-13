import unittest
import tempfile
from pathlib import Path
from campaign.directive import Directive,Placement
from campaign.efficient import validate_directive,crop,route_request,brief_input
from campaign.readiness import IntentCache
from campaign.terms import basic_contract
from campaign.gemini_quota import Ledger,QuotaStop,PRIMARY
from campaign.gemini_validation import ValidationStop
from evaluation.coverage import groups,obligations
from pilot import inputs
import production as p


class Routing(unittest.TestCase):
    def setUp(self):
        self.q,self.data=inputs("synthetic_margin")
        self.pick=Directive(gates=[Placement(placement="p0",access="clear",reason="required detail visible",witness="w0")],
           focus="visual",comparison="unrelated",variable="none",source=None,witness=None,instruction=None,uncertainty=False)
        self.packet=dict(placements={"p0":dict(gate=True,visual_required=True)},observations={"w0":{"placement":"p0"}})

    def test_gate(self):
        self.assertEqual(validate_directive(self.pick,self.packet),self.pick)

    def test_missing(self):
        self.pick.gates=[]
        with self.assertRaises(ValueError):validate_directive(self.pick,self.packet)

    def test_wrong_owner(self):
        self.packet["observations"]["w0"]["placement"]="other"
        with self.assertRaises(ValueError):validate_directive(self.pick,self.packet)

    def test_unwitnessed(self):
        self.pick.gates[0].witness=None
        with self.assertRaises(ValueError):validate_directive(self.pick,self.packet)

    def test_copy_promise(self):
        self.pick.variable="caption"
        self.pick.source="p0"
        self.pick.instruction="Give a free gift"
        with self.assertRaises(ValueError):validate_directive(self.pick,self.packet)

    def test_fake_number(self):
        self.pick.variable="headline"
        self.pick.source="p0"
        self.pick.instruction="Save 20 percent"
        with self.assertRaises(ValueError):validate_directive(self.pick,self.packet)

    def test_no_spend_in_packet(self):
        packet,_=brief_input(self.q,self.data,p.ROOT,basic_contract(self.q,self.data),lambda *a:[])
        self.assertNotIn("case_id",packet["specification"])
        self.assertNotIn("delivery_report",packet)
        self.assertNotIn("outcome_reports",packet)

    def test_crop(self):
        self.assertEqual(crop("Only top 76%"),76)
        with self.assertRaises(ValueError):crop("top 130%")

    def test_route(self):
        self.assertTrue(route_request(IntentCache(),self.q,self.data)["inference"])

    def test_isolated_invalid(self):
        self.assertFalse(p.global_stop(ValidationStop({"reason":"Creative timestamp mismatch"},Directive)))
        self.assertTrue(p.global_stop(QuotaStop("Daily limit")))

    def test_group_unique(self):
        self.assertEqual(groups([dict(case_id="a",review=["creative","creative"])])["counts"],{"creative":1})

    def test_floor(self):
        failed=[]
        obligations(dict(request={"question":"Require at least 5 confirmed outcomes"},contract={"minimum":1},media=[]),
            dict(allocations_json=[],decision_metrics_json=[],comparisons_json=[]),{"ab_tests":[]},failed,[])
        self.assertTrue(failed)

    def test_cumulative(self):
        with tempfile.TemporaryDirectory() as temp:
            cfg=p.pilot.read(p.pilot.CONFIG)
            for n in range(2):
                l=Ledger(Path(temp)/"test.db",cfg)
                try:
                    l.scored_ids={"s"}
                    l.production_ceiling=1
                    l.session_left=2
                    if n:
                        with self.assertRaisesRegex(QuotaStop,"Cumulative production"):
                            l.reserve(PRIMARY,"brief","s","second",10)
                    else:
                        l.finish(l.reserve(PRIMARY,"brief","s","first",10),"transient")
                finally:l.close()
