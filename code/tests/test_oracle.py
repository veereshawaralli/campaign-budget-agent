import copy
import unittest
from pathlib import Path
from test_engine import fixture,DAY
from campaign.agent import decide
from campaign.terms import Contract,Audit
from evaluation.audit import Auditor


class Synthetic(unittest.TestCase):
    def setUp(self):
        self.q,self.d=fixture()
        self.root=Path(__file__).resolve().parents[2]/"dataset"
        self.d["brief"]=next((self.root/"campaign_briefs").glob("*.md")).read_text(encoding="utf8")
        import re
        self.q.campaign_id=re.search(r"campaign_\w+",self.d["brief"])[0]
        self.d["case_scopes"][0]["case_id"]=self.q.case_id
        for a in self.d["ads"]:
            a.update(campaign_id=self.q.campaign_id,ad_source="campaign")

    def load(self,req):
        return self.d

    def audit(self,alter=None):
        tr=decide(self,self.q)[1]
        judge=Auditor.__new__(Auditor)
        judge.root=self.root
        judge.rows={"fiction":{k:str(v) if v is not None else "" for k,v in tr["request"].items()}}
        judge.records=copy.deepcopy(self.d)
        if alter:
            alter(tr)
        return judge.check(tr,tr["plan"])

    def forbid(self,alter=None):
        result=self.audit(alter)
        self.assertTrue(result["errors"],result)
        self.assertFalse(any("Malformed" in r for r in result["errors"]),result)

    def test_forged_visual_exclusion(self):
        def forged(t):
            self.hold(t)
            t["visual_blocks"]=["b","c"]
        self.forbid(forged)

    def test_forged_nonpoolable_exclusion(self):
        def forged(t):
            self.hold(t)
            t["contract"]["nonpoolable"]=[dict(source_id="b",quote="fake")]
        self.forbid(forged)

    def test_forged_secondary_controls(self):
        def forged(t):
            t["contract"]["audits"]=[dict(source_id="fiction",quote="invented",metric="profit",operator=">=",limit=10)]
        self.forbid(forged)

    def test_net_zero_hold(self):
        self.q.objective="net_value"
        self.q.outcome_value_usd=4
        self.assertFalse(self.audit()["errors"])

    def test_net_forged_price_bypass(self):
        self.q.objective="net_value"
        self.q.outcome_value_usd=8
        def sabotage(t):
            t["contract"]["prices"]=[dict(ad="b",contribution=20,includes_credit=True,source_id="limb",quote="signed")]
            t["plan"].update(allocations_json=[],unallocated_budget_usd=90)
        self.forbid(sabotage)

    def test_minimum_evidence(self):
        self.q.question="Require at least 11 confirmed outcomes"
        self.assertFalse(self.audit()["errors"])

    def test_two_guards(self):
        self.d["case_scopes"][0]["max_spend_usd"]=45
        self.q.question="Require zero live-mode misroutes in a separate audit."
        for r in self.d["secondary_reports"][:]:
            self.d["secondary_reports"].append(dict(r,report_id="extra"+r["delivery_id"],
                                              metric="live_mode_misrouting_rate",numerator=int(r["delivery_id"]=="b")))
        def bad(t):
            t["contract"]["audits"]=[]
            t["plan"]["allocations_json"]=[dict(scope=dict(scope_id="s"),ad_variant_id="b",allocation_usd=45)]
            t["plan"]["unallocated_budget_usd"]=45
            t["plan"]["rationale"]="Book X b USD 45. Leave USD 45 unallocated."
        self.forbid(bad)

    def test_pending_cannot_revert(self):
        latest=self.d["secondary_reports"][1]
        self.d["secondary_reports"].append(dict(latest,reported_on="2026-04-10",report_id="old"))
        latest.update(numerator=None,settles_on="2026-05-20")
        self.assertNotIn("b",[r["ad_variant_id"] for r in decide(self,self.q)[1]["plan"]["allocations_json"]])

    def test_exclusive_underallocation(self):
        self.q.question="Book at most one."
        self.forbid(self.hold)

    def test_fixed_wrong_winner(self):
        self.q.objective="max_confirmed_outcomes"
        self.q.question="No partial blocks."
        self.forbid(self.hold)

    def test_divisible_rounding(self):
        self.d["ad_limits"][1]["remaining_capacity"]=1
        self.d["delivery_report"][1]["spend_usd"]=51.19
        self.assertFalse(self.audit()["errors"])

    def test_matching_tie(self):
        self.d["delivery_report"][2]["spend_usd"]=50
        def tie(t):
            x=t["plan"]["allocations_json"]
            x[0]["allocation_usd"],x[1]["allocation_usd"]=35,40
            t["plan"]["rationale"]=t["plan"]["rationale"].replace("USD 45","USD 35").replace("USD 30","USD 40")
        self.assertFalse(self.audit(tie)["errors"])

    def test_changed_guard_cannot_hide(self):
        self.forbid(lambda t:t["request"].update(secondary_operator=">="))

    @staticmethod
    def hold(t):
        t["plan"].update(allocations_json=[],unallocated_budget_usd=90)
        t["plan"]["rationale"]="Hold the rollout. Leave USD 90 unallocated."

    def test_multi_flight_dominated_hold(self):
        for tab in ["delivery_report","secondary_reports","outcome_reports"]:
            for r in self.d[tab][1:]:
                extra=dict(r,delivery_id="repeat"+r["delivery_id"])
                if "report_id" in r:
                    extra["report_id"]="new"+r["report_id"]
                self.d[tab].append(extra)
        self.forbid(self.hold)

    def test_one_cent_short(self):
        def lose(t):
            t["plan"]["allocations_json"][0]["allocation_usd"]-=.01
            t["plan"]["unallocated_budget_usd"]+=.01
        self.forbid(lose)

    def test_reject_resurrection(self):
        self.d["outcome_reports"].append(dict(self.d["outcome_reports"][1],reported_on="2026-04-10",report_id="old"))
        from test_engine import plan
        from campaign.terms import Citation
        with self.assertRaises(ValueError):
            plan(self.q,self.d,Contract(reject=[Citation(source_id="outb",quote="kept")]))

    def test_scope_price_collision(self):
        from campaign.provider import validate_terms
        from campaign.terms import Price
        self.d["case_scopes"].append(dict(self.d["case_scopes"][0],scope_id="other"))
        self.d["delivery_report"].append(dict(self.d["delivery_report"][1],delivery_id="other",scope_id="other"))
        self.d["ad_limits"][1]["reason"]="Signed contribution is $9 per unit."
        with self.assertRaises(ValueError):
            validate_terms(self.q,self.d,Contract(prices=[Price(ad="b",contribution=9,includes_credit=False,
                       source_id="limb",quote=self.d["ad_limits"][1]["reason"])]))

    def test_wrong_signed_window(self):
        self.q.question="Use the latest signed seven-day reconciliation."
        self.d["outcome_reports"][1].update(measurement_definition="Signed 14-day total")
        self.assertFalse(decide(self,self.q)[1]["plan"]["allocations_json"])
