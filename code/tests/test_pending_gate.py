import unittest
from evaluation.pending import assess_notes


class PendingEvidence(unittest.TestCase):
    def setUp(self):
        self.note="Pending 14-day refund rate for flight_X in Metro until 2026-03-10."
        self.metric="fourteen_day_refund_rate"
        self.row=dict(report_id="report",delivery_id="flight_X",metric=self.metric,reported_on="2026-03-02",
                      settles_on="2026-03-10",numerator=None,denominator=33,window_days=14)
        self.guard=dict(name=self.metric,status="pending",numerator=None,denominator=33,window_days=14,
                        value=None,meets_limit=None)
        self.plan=dict(allocations_json=[],evidence_refs_json=[dict(source_id="report",
            detail="flight_X pending until 2026-03-10.")],
            decision_metrics_json=[dict(ad_variant_id="item",scope=dict(scope_id="area"),
                                          delivery_ids=["flight_X"],secondary=self.guard)],
            rationale="item in area fourteen_day_refund_rate pending. The pending rate settles on 2026-03-10, "
                      "after the 2026-03-06 booking deadline. Exclude it now and reassess only if the settled rate passes and the placement improves the objective.")
        self.tr=dict(request=dict(case_id="client",secondary_metric=self.metric,as_of="2026-03-04",
                                         decision_deadline="2026-03-06"),
            evidence=dict(case_scopes=[dict(scope_id="area",region="Metro",eligible=1,case_id="client")],
                delivery_report=[dict(scope_id="area",delivery_id="flight_X",ad_id="item",delivery_date="2026-02-25")],
                secondary_reports=[self.row]),plan=self.plan,contract=dict(reject=[],partial=[]),
            candidates=[dict(key=["area","item"],selected=["report"],reasons=["secondary pending"])],
            model_answer=dict(unresolved=[self.note]))
    def ok(self):
        return assess_notes(self.tr)["clear"]

    def test_acknowledged_later_settlement(self):
        self.assertTrue(self.ok())
        self.assertEqual(self.tr["model_answer"]["unresolved"],[self.note])

    def test_unknowns_remain_blockers(self):
        for s in ("Missing the price","Awaiting signed limits","Likely profitable","",self.note+" Use zero."):
            self.tr["model_answer"]["unresolved"]=[self.note,s]
            self.assertFalse(self.ok())

    def test_guard_mismatch(self):
        for field,value in (("value",0),("meets_limit",True),("numerator",0),("status","confirmed"),
                            ("denominator",4),("name","churn"),("window_days",7)):
            original=self.guard[field]
            self.guard[field]=value
            self.assertFalse(self.ok())
            self.guard[field]=original

    def test_wrong_claim_never_clears(self):
        for term in ("flight_X","Metro","refund","14-day","2026-03-10"):
            self.tr["model_answer"]["unresolved"]=[self.note.replace(term,"wrong")]
            self.assertFalse(self.ok())

    def test_pending_placement_must_be_unfunded(self):
        self.plan["allocations_json"]=[dict(ad_variant_id="item",scope={"scope_id":"area"},allocation_usd=10)]
        self.assertFalse(self.ok())

    def test_future_or_superseded_report(self):
        self.row["reported_on"]="2026-03-05"
        self.assertFalse(self.ok())
        self.row["reported_on"]="2026-03-02"
        self.tr["evidence"]["secondary_reports"].append(dict(self.row,report_id="later",reported_on="2026-03-03",numerator=0,settles_on=None))
        self.assertFalse(self.ok())

    def test_tied_report_blocked(self):
        self.tr["evidence"]["secondary_reports"].append(dict(self.row,report_id="other"))
        self.assertFalse(self.ok())

    def test_rejected_or_missing_citation(self):
        self.tr["contract"]["reject"]=[dict(source_id="report")]
        self.assertFalse(self.ok())
        self.tr["contract"]["reject"]=[]
        self.plan["evidence_refs_json"]=[]
        self.assertFalse(self.ok())

    def test_before_deadline_is_not_excused(self):
        self.tr["request"]["decision_deadline"]="2026-03-12"
        self.plan["rationale"]=self.plan["rationale"].replace("after the 2026-03-06","on or before the 2026-03-12")
        self.assertFalse(self.ok())

    def test_missing_explanation(self):
        self.plan["rationale"]="Pending, but safe."
        self.assertFalse(self.ok())

    def test_empty_notes_do_not_override_other_checks(self):
        self.tr["model_answer"]["unresolved"]=[]
        self.assertEqual(assess_notes(self.tr),{"clear":True,"items":[]})
