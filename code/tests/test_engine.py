import copy
import random
import unittest
from datetime import date
from fractions import Fraction as F
from itertools import product
from pydantic import ValidationError
from campaign.schema import Request, Guard, Allocation
from campaign.evidence import check, snapshot, candidates, bounds
from campaign.optimize import solve
from campaign.terms import Contract, Cap, Slot, Price, Part, Package, Partial, Audit
from campaign.comparisons import feasibility, analyzed
from campaign.provider import cue_passes, Observation, validate_terms, ordered, unsupported_numbers
from campaign.store import TABLES

DAY = "2026-05-10"


def fixture():
    req = Request(case_id="fiction",campaign_id="buyer",question="Repeat the best supported buy",
                  as_of=date.fromisoformat(DAY),decision_deadline=date(2026,5,11),budget_usd=90,
                  objective="cost_per_outcome",success_event="kept",outcome_value_usd=None,
                  incentive_cost_usd=None,secondary_metric="returns",secondary_operator="<=",secondary_limit_pct=10)
    data = {k:[] for k in TABLES}
    data.update(brief="Count kept items",peer_scopes=[],peer_deliveries=[])
    data["case_scopes"].append(dict(scope_id="s",eligible=1,max_spend_usd=75,region="X",
        language="en",channel="feed",platform="P",audience="new",age_band="25",os="ios",device="mobile"))
    for i,spend,n,d,cap in (("a",40,3,25,75),("b",50,2,20,45),("c",60,1,20,60)):
        data["ads"].append(dict(ad_id=i,ad_copy="hello",cta="shop",media_path=""))
        data["delivery_report"].append(dict(ad_id=i,delivery_id=i,scope_id="s",delivery_date=DAY,spend_usd=spend))
        data["outcome_reports"].append(dict(delivery_id=i,report_id="out"+i,stage="outcome",
            event="kept",count=10,reported_on=DAY,measurement_definition=None,settles_on=None))
        data["secondary_reports"].append(dict(delivery_id=i,report_id="rate"+i,numerator=n,
            denominator=d,metric="returns",reported_on=DAY,window_days=7,settles_on=None))
        data["ad_limits"].append(dict(limit_id="lim"+i,scope_id="s",ad_id=i,max_spend_usd=cap,
            remaining_capacity=None,effective_on=DAY,reported_on=DAY,reason="signed"))
    return req,data


def plan(req, data, terms=None, blocked=()):
    contract = terms or Contract()
    cs = candidates(req,data,contract,set(blocked),{})
    return solve(req,data,contract,cs,[]),cs


class Finance(unittest.TestCase):
    def setUp(self):
        self.req,self.data = fixture()

    def test_shared_and_caps(self):
        self.assertEqual(plan(self.req,self.data)[0],{("s","b"):4500,("s","c"):3000})

    def test_identical_request_different_evidence(self):
        first = plan(self.req,self.data)[0]
        self.data["ad_limits"][1]["max_spend_usd"] = 0
        second = plan(self.req,self.data)[0]
        self.assertNotEqual(first,second)
        self.assertEqual(second,{("s","c"):6000})

    def test_future_rows_inert(self):
        expected = plan(self.req,self.data)[0]
        self.data["secondary_reports"].append(dict(self.data["secondary_reports"][0],
            reported_on="2026-05-11",numerator=0))
        self.data["ad_limits"].append(dict(self.data["ad_limits"][1],
            effective_on="2026-05-11",max_spend_usd=0))
        self.assertEqual(expected,plan(self.req,self.data)[0])

    def test_supersession_and_definition(self):
        old = {"measurement_definition":"Signed seven-day audit","reported_on":"2026-05-01","report_id":"old"}
        new = dict(old,reported_on="2026-05-08",report_id="new")
        dashboard = dict(old,reported_on=DAY,report_id="dashboard",measurement_definition="Operational dashboard export")
        wrong = dict(old,reported_on="2026-05-09",report_id="wrong",measurement_definition="Draft sessions")
        self.assertEqual(snapshot([old,old,wrong,dashboard,new],DAY,set(),True),new)

    def test_wrong_event_and_pending_zero(self):
        out = self.data["outcome_reports"]
        out[0]["count"] = 0
        out[1].update(count=None,settles_on="2026-05-11")
        out[2]["event"] = "click"
        _,cs = plan(self.req,self.data)
        self.assertEqual([c.metric.qualifying_outcomes for c in cs],[0,None,None])
        self.assertEqual([c.metric.primary.status for c in cs],["unavailable","pending","unavailable"])

    def test_capacity(self):
        self.data["ad_limits"][1]["remaining_capacity"] = 2
        self.assertEqual(plan(self.req,self.data)[0][("s","b")],1000)

    def test_rate_boundary(self):
        self.assertTrue(check(1,10,"<=",10))
        self.assertTrue(check(47,50,">=",94))
        self.assertFalse(check(10001,100000,"<=",10))
        self.assertIsNone(check(0,0,"<=",1))

    def test_partial_bounds(self):
        self.assertEqual(bounds(0,2,100,2),(0,2,2))
        self.assertEqual(bounds(1,2,100,2),(1,3,1))
        self.req.secondary_limit_pct = 2
        self.data["secondary_reports"][1].update(numerator=None,denominator=100,settles_on="2026-05-12")
        for f in [0,1]:
            rule = Partial(delivery="b",failures=f,unresolved=2,total=100,source_id="fiction",quote="audit")
            chosen,cs = plan(self.req,self.data,Contract(partial=[rule]))
            self.assertEqual(("s","b") in chosen,f==0)
            self.assertEqual(cs[1].metric.secondary.status,"partial_window")

    def test_separate_audit(self):
        audit = Audit(source_id="fiction",quote="audit",metric="other",operator=">=",limit=85)
        self.assertFalse(plan(self.req,self.data,Contract(audits=[audit]))[0])

    def test_indivisible_volume(self):
        self.req.objective = "max_confirmed_outcomes"
        chosen,_ = plan(self.req,self.data,Contract(mode="fixed"))
        self.assertEqual(chosen,{("s","c"):6000})
        self.req.budget_usd = 44
        self.assertFalse(plan(self.req,self.data,Contract(mode="fixed"))[0])

    def test_contribution_credit(self):
        self.req.objective = "net_value"
        self.req.incentive_cost_usd = 1
        self.req.outcome_value_usd = 4
        self.assertFalse(plan(self.req,self.data)[0])
        price = Price(ad="b",source_id="fiction",quote="terms",contribution=6,includes_credit=True)
        result,cs = plan(self.req,self.data,Contract(mode="fixed",prices=[price]))
        self.assertEqual(result,{("s","b"):4500})
        self.assertEqual(cs[1].metric.projected_net_usd,9)
        price.includes_credit = False
        self.assertFalse(plan(self.req,self.data,Contract(mode="fixed",prices=[price]))[0])

    def test_packages(self):
        self.data["case_scopes"].append(dict(self.data["case_scopes"][0],scope_id="t"))
        self.data["delivery_report"][1]["scope_id"]="t"
        self.req.objective="max_confirmed_outcomes"
        parts = [Part(scope=s,ad=a,cost=30,outcomes=n,numerator=f,denominator=20)
                 for s,a,n,f in [("s","a",12,3),("t","b",8,1)]]
        pack = [Package(name=str(i),parts=[v],source_id="fiction",quote="offer",excludes=["combined"])
                for i,v in enumerate(parts)]
        pack.append(Package(name="combined",parts=[parts[0].model_copy(update={"outcomes":7,"numerator":1}),
                           parts[1]],source_id="fiction",quote="offer",excludes=["0","1"]))
        for cap,total in [(None,20),(12,15)]:
            _,cs=plan(self.req,self.data,Contract(mode="packages",packages=pack,local_ceiling=cap))
            self.assertEqual(sum(v.metric.projected_outcomes or 0 for v in cs),total)

    def test_cross_caps_exhaustive(self):
        # Compare every assignment of tiny cent amounts against exact brute force.
        for seed in range(15):
            rnd=random.Random(seed)
            self.req.budget_usd = rnd.randint(4,10)/100
            self.data["secondary_reports"][0]["numerator"]=0
            caps = [Cap(ads=list(g),amount=rnd.randint(1,6)/100,source_id="fiction",quote="cap")
                    for g in ("ab","bc")]
            result,_=plan(self.req,self.data,Contract(shared=caps))
            def utility(xs):
                return sum(F(x,r) for x,r in zip(xs,[4,5,6]))
            brute = max(utility(v) for v in product(range(11),repeat=3)
                        if sum(v)<=round(self.req.budget_usd*100) and v[0]+v[1]<=round(caps[0].amount*100)
                        and v[1]+v[2]<=round(caps[1].amount*100))
            self.assertEqual(utility([result.get(("s",i),0) for i in "abc"]),brute)

    def test_shuffle_and_opaque_ids(self):
        for k in TABLES:
            self.data[k].reverse()
            for row in self.data[k]:
                if "ad_id" in row:
                    row["ad_id"]="opaque-"+row["ad_id"]
        self.assertEqual(plan(self.req,self.data)[0],{("s","opaque-b"):4500,("s","opaque-c"):3000})

    def test_quote_verification(self):
        cap = Cap(ads=["b"],amount=15,source_id="fiction",quote="Repeat")
        with self.assertRaises(ValueError):
            validate_terms(self.req,self.data,Contract(shared=[cap]))

    def test_fees_deadline_and_inventory(self):
        slot = Slot(name="trial",source_id="fiction",quote="terms",per_arm=27,setup=6,
             required=17,daily=9,available=18,start=date(2026,1,28),result_by=date(2026,2,1),review_days=2)
        self.assertTrue(feasibility(slot,6000,9000)["feasible"])
        slot.setup=7
        result=feasibility(slot,6000,9000)
        self.assertFalse(result["fits_budget"])
        self.assertEqual(result["available_for_test_usd"],60)
        slot.review_days=3
        self.assertFalse(feasibility(slot,9000,9000)["fits_deadline"])
        slot.available=16
        self.assertFalse(feasibility(slot,9000,9000)["feasible"])

    def test_visual_conflicts(self):
        observations=[Observation(frame_index=0,description="synthetic cue",visible_text="",present=True)]
        self.assertTrue(cue_passes(observations,True))
        self.assertFalse(cue_passes(observations,False))
        self.assertNotIn(("s","b"),plan(self.req,self.data,blocked=["b"])[0])

    def test_temporal_cue_order(self):
        from types import SimpleNamespace
        def seq(*v):
            return [SimpleNamespace(present=x) for x in v]
        self.assertTrue(ordered(seq(True,False),seq(False,True)))
        self.assertFalse(ordered(seq(False,True),seq(True,False)))
        self.assertFalse(ordered(seq(True,False),seq(None,True)))

    def test_numbers_require_grounding(self):
        facts={"spend":50,"rate":4.1257,"media":[{"ms":3500}]}
        self.assertFalse(unsupported_numbers("USD 50, 4.13% near 3.5 s",facts))
        self.assertTrue(unsupported_numbers("USD 501",facts))

    def test_compatible_arm_pool(self):
        data = self.data
        for table in ("delivery_report","outcome_reports","secondary_reports"):
            r = dict(data[table][1],delivery_id="extra")
            if "report_id" in r:
                r["report_id"] += "-2"
            if table=="secondary_reports":
                r.update(numerator=0,denominator=80)
            data[table].append(r)
        _,cs=plan(self.req,data)
        m=cs[1].metric
        self.assertEqual((m.qualifying_outcomes,m.spend_usd,m.secondary.value),(20,100,2))

    def test_incompatible_arm_pool(self):
        self.data["delivery_report"].append(dict(self.data["delivery_report"][1],delivery_id="extra"))
        self.data["ab_tests"].append(dict(assignment_method="unresolved overlap",delivery_id="extra"))
        chosen,cs=plan(self.req,self.data)
        self.assertNotIn(("s","b"),chosen)
        self.assertIn("incompatible cohorts",cs[1].reasons)

    def test_confounded_comparison(self):
        self.data["ads"][1].update(ad_copy="different",cta="buy")
        self.data["ab_tests"] = [dict(arm_id=i,delivery_id=i,comparison_id="compare",assignment_method="random")
                                 for i in "ab"]
        _,cs=plan(self.req,self.data)
        c=list(analyzed(self.data,cs,Contract()))[0]
        self.assertEqual(set(c.varied),{"copy","CTA","arm spend"})
        self.data["delivery_report"][1]["spend_usd"]=40
        _,cs=plan(self.req,self.data)
        c=list(analyzed(self.data,cs,Contract()))[0]
        self.assertEqual(set(c.varied),{"copy","CTA"})
        self.assertIn("Do not attribute",c.finding)

    def test_strict_validation(self):
        with self.assertRaises(ValidationError):
            Allocation(scope={"scope_id":"s"},ad_variant_id="a",allocation_usd=1.001)
        with self.assertRaises(ValidationError):
            Guard(name="returns",operator="<=",limit=1,meets_limit=True,window_days=1,
                  numerator=None,denominator=20,status="pending",value=0)
