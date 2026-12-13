"""Synthetic observations are deliberately misclassified, never live model output."""
import unittest
from datetime import date
from types import SimpleNamespace
from unittest.mock import Mock,patch
from pathlib import Path
from tempfile import TemporaryDirectory
from campaign.provider import validate_terms
from campaign.schema import Request
from campaign.gemini_quota import QuotaStop, Ledger
from campaign.terms import Contract, Price, Audit, Partial, Cap, Citation, VisualRule
from campaign.gemini import Gemini
import gemini_pilot as pilot


class Recovery(unittest.TestCase):
    def setUp(self):
        self.req=Request(case_id="request",campaign_id="client",question="Propose a single video test with a timestamp.",
            decision_deadline=date(2026,7,4),budget_usd=85,success_event="registration",incentive_cost_usd=None,outcome_value_usd=None,
            as_of=date(2026,7,1),objective="cost_per_outcome",secondary_metric="bounce",
            secondary_operator="<=",secondary_limit_pct=8)
        self.data=dict(brief="Acquisition.",ads=[dict(ad_id="north"),dict(ad_id="east")],
            ad_limits=[],case_scopes=[],peer_scopes=[],peer_deliveries=[],outcome_reports=[],
            delivery_report=[dict(delivery_id=d,scope_id="city",ad_id=a,spend_usd=31.0)
                             for d,a in [("alpha","north"),("beta","east")]],
            ab_tests=[dict(comparison_id="pair",delivery_id=d,held_fixed="Both arms shared placement and equal spend.")
                      for d in ("alpha","beta")],
            secondary_reports=[dict(report_id="due",delivery_id="alpha",metric="bounce",numerator=None,
                    denominator=42,settles_on="2026-07-08"),
                dict(report_id="known",delivery_id="beta",metric="bounce",numerator=2,denominator=51,settles_on=None)],
            video_segment_metrics=[dict(segment_report_id="interval",delivery_id="alpha",
                                         segment_start_ms=500,segment_end_ms=1500)])
        self.raw=Contract(
            prices=[Price(source_id="alpha",quote="spend_usd: 31.0",ad="north",scope="city",contribution=4,includes_credit=False)],
            shared=[Cap(source_id="pair",quote="Both arms shared placement and equal spend.",ads=["north","east"],amount=62)],
            audits=[Audit(source_id="known",quote="numerator: 2, denominator: 51",metric="bounce",operator="<=",limit=8)],
            partial=[Partial(source_id="due",quote="denominator: 42, settles_on: 2026-07-08",delivery="alpha",
                             failures=0,unresolved=2,total=42)],
            visual=[VisualRule(source_id="interval",quote="segment_start_ms: 500, segment_end_ms: 1500",
                               delivery="alpha",cue="green banner",required=True)],
            reject=[Citation(source_id="due",quote="settles_on: 2026-07-08")],
            inspect=["alpha"],requested_analysis=[self.req.question])
        self.trace={"review":[]}
        self.model=Gemini(SimpleNamespace(cfg={}),None)

    def prepare(self):
        t=self.model.prepare_contract(self.req,self.data,self.raw,self.trace)
        validate_terms(self.req,self.data,t)
        return t

    def test_legacy_authority_failure_reproduced(self):
        with self.assertRaisesRegex(ValueError,"Wrong source type"):
            validate_terms(self.req,self.data,self.raw)

    def test_observations_have_no_rule_authority(self):
        original=self.raw.model_dump_json()
        t=self.prepare()
        for group in ("prices","shared","audits","partial","visual","reject"):
            self.assertEqual(getattr(t,group),[])
        self.assertEqual(t.inspect,["alpha"])
        self.assertTrue(t.propose and t.creative)
        self.assertEqual(self.raw.model_dump_json(),original)
        self.assertEqual(len(self.trace["contract_resolution"]["quarantined"]),6)
        self.assertTrue(self.trace["review"])

    def test_wrong_delivery_remains_fatal(self):
        self.raw.visual[0].delivery="beta"
        with self.assertRaises(ValueError): self.prepare()

    def test_wrong_value_remains_fatal(self):
        self.raw.prices[0].quote="spend_usd: 310"
        with self.assertRaises(ValueError): self.prepare()

    def test_unknown_source_remains_fatal(self):
        self.raw.shared[0].source_id="absent"
        with self.assertRaises(ValueError): self.prepare()

    def test_extra_guard_cannot_be_discarded(self):
        self.raw.audits[0].metric="other"
        with self.assertRaises(ValueError): self.prepare()

    def test_settled_cannot_be_treated_as_pending(self):
        self.data["secondary_reports"][0]["numerator"]=0
        with self.assertRaises(ValueError): self.prepare()

    def test_possible_real_limit_needs_review(self):
        self.req.question+=" A shared cap is binding."
        with self.assertRaises(ValueError): self.prepare()

    def test_genuine_signed_terms_preserved(self):
        self.data["ad_limits"]=[dict(limit_id="approved",scope_id="city",ad_id="north",
            reported_on="2026-06-01",effective_on="2026-06-01",reason="Signed contribution is $4 per sale.")]
        self.raw=Contract(prices=[Price(source_id="approved",quote="contribution is $4",ad="north",scope="city",
                                  contribution=4,includes_credit=False)])
        self.assertEqual(self.prepare().prices,self.raw.prices)
        self.raw.prices[0].contribution=3
        with self.assertRaises(ValueError): self.prepare()

    def test_negative_request_does_not_invent_test(self):
        self.req.question="Do not propose a video test."
        self.raw=Contract()
        t=self.prepare()
        self.assertFalse(t.propose or t.creative)

    def test_local_diagnostics_do_not_echo_data(self):
        try:
            raise ValueError("PRIVATE_PAYLOAD")
        except ValueError as exc:
            summary=pilot.local_diagnostic(exc)
        self.assertNotIn("PRIVATE_PAYLOAD",summary)
        self.assertIn("ValueError",summary)

    def test_authority_diagnostic_location(self):
        try:
            validate_terms(self.req,self.data,self.raw)
        except ValueError as exc:
            summary=pilot.local_diagnostic(exc)
        self.assertIn("authority.py",summary)
        self.assertIn("check_authority",summary)
        self.assertIn("Wrong source type",summary)
        self.assertNotIn("north",summary)

    def test_no_new_reservation_on_cache_miss(self):
        ledger=Mock(cfg=pilot.read(pilot.CONFIG))
        ledger.cached.return_value=None
        with self.assertRaisesRegex(QuotaStop,"Matching contract"):
            pilot.checked_contract(ledger)
        ledger.reserve.assert_not_called()

    def test_forged_resolution_is_rejected(self):
        from copy import deepcopy
        t=self.prepare()
        self.trace.update(request=self.req.model_dump(mode="json"),contract=t.model_dump(mode="json"),
                          cache_hits=[dict(origin="call")])
        with patch.object(pilot,"checked_contract",return_value=self.trace):
            pilot.verify_contract(self.trace,None,dict(call_id="call"))
            for key in ("contract_resolution","contract","review"):
                modified=deepcopy(self.trace)
                modified[key]=[] if key=="review" else {}
                with self.assertRaises(ValueError):
                    pilot.verify_contract(modified,None,dict(call_id="call"))
            with self.assertRaises(ValueError):
                pilot.verify_contract(self.trace,None,dict(call_id="other"))

    def test_read_only_preflight_preserves_journal(self):
        cfg=pilot.read(pilot.CONFIG)
        with TemporaryDirectory() as d:
            path=Path(d)/"journal.db"
            ledger=Ledger(path,cfg)
            ledger.close()
            before=path.read_bytes()
            check=Ledger.read_only(path,cfg)
            try:
                with self.assertRaises(QuotaStop):
                    pilot.checked_contract(check)
            finally:
                check.close()
            self.assertEqual(before,path.read_bytes())
