import unittest
from pathlib import Path
from campaign.agent import decide
from campaign.terms import basic_contract
from pilot import Lab,inputs,DEVELOPMENT,SYNTHETIC
from evaluation.sample import RESERVED


class Pilot(unittest.TestCase):
    def setUp(self):
        self.lab=Lab(Path("dataset"))
        self.q,self.d=inputs("synthetic_routing")

    def test_holdout_excluded(self):
        self.assertEqual(len(set(DEVELOPMENT+SYNTHETIC)),10)
        self.assertFalse(RESERVED.intersection(DEVELOPMENT))

    def test_fixed_net(self):
        p,t=decide(self.lab,inputs("synthetic_margin")[0])
        self.assertEqual(p.allocations_json[0].allocation_usd,60)
        self.assertEqual(p.decision_metrics_json[0].projected_net_usd,36)
        self.assertEqual(t["usage"],[])

    def test_worst_case(self):
        p,t=decide(self.lab,self.q)
        self.assertEqual(p.decision_metrics_json[1].secondary.worst_pct,3)
        self.assertEqual(p.decision_metrics_json[1].secondary.tolerable_additional,2)

    def test_reduced_confidence(self):
        self.q.secondary_limit_pct=2.99
        p,_=decide(self.lab,self.q)
        self.assertFalse(p.decision_metrics_json[1].secondary.meets_limit)

    def test_cohorts(self):
        p,_=decide(self.lab,self.q)
        comparison=p.comparisons_json[0]
        self.assertIn("CTA",comparison.varied)
        self.assertIn("arm spend",comparison.varied)
        self.assertIn("Do not attribute",comparison.finding)
        self.assertEqual(p.decision_metrics_json[0].qualifying_outcomes,17)

    def test_ambiguous_partial(self):
        self.d["secondary_reports"][0]["numerator"]=None
        self.assertEqual(basic_contract(self.q,self.d).partial,[])
