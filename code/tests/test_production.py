"""Synthetic isolation and restart tests. No network, credentials, or real quota writes."""
from pathlib import Path
import tempfile
import unittest
from copy import deepcopy

import production as prod
from campaign import runner
from campaign.agent import decide
from campaign.gemini_pair import pack
from campaign.gemini_quota import Ledger,QuotaStop,PRIMARY
from campaign.readiness import IntentCache
from campaign.addendum import supplement
from pilot import inputs,Lab


class Isolation(unittest.TestCase):
    def setUp(self):
        self.q,self.d=inputs("synthetic_margin")
        self.router=IntentCache()
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name)
        self.csv=self.root/"test.csv"
        self.template=prod.ROOT/"output.csv"
        self.expected={self.q.case_id:self.q}
        _,self.t=decide(Lab(prod.ROOT),self.q)
        self.t.update(execution_mode="offline",fingerprint="stamp")
        self.row=self.t["plan"]

    def test_same_request_new_evidence(self):
        before=self.router.route(self.q,self.d)
        copy=self.q.model_copy(update={"case_id":"another"})
        self.d["peer_deliveries"]=[{"delivery_id":"other"}]
        after=self.router.route(copy,self.d)
        self.assertTrue(after["reused_intent"])
        self.assertNotIn("peer",before["reasons"])
        self.assertIn("peer",after["reasons"])

    def test_changed_brief(self):
        self.router.route(self.q,self.d)
        self.d["brief"]+=" New requirement."
        self.assertFalse(self.router.route(self.q,self.d)["reused_intent"])

    def test_changed_limit(self):
        self.router.route(self.q,self.d)
        alt=self.q.model_copy(update={"secondary_limit_pct":3.141})
        self.assertFalse(self.router.route(alt,self.d)["reused_intent"])

    def test_overlapping_namespaces(self):
        with self.assertRaisesRegex(ValueError,"Overlapping"):
            pack([(self.q,self.d),(self.q.model_copy(update={"case_id":"foreign"}),self.d)])

    def test_derived_no_invented_peer(self):
        source=deepcopy(self.t)
        self.assertEqual(supplement(self.t),source)
        self.assertEqual(self.t,source)

    def csv_check(self):
        return prod.verify_csv(self.csv,self.template,self.expected)

    def test_csv_roundtrip(self):
        runner.write_csv(self.csv,[self.row])
        self.assertEqual(self.csv_check()[self.q.case_id],self.row)

    def test_missing_row(self):
        runner.write_csv(self.csv,[])
        with self.assertRaisesRegex(ValueError,"Missing"):
            self.csv_check()

    def test_duplicate_row(self):
        runner.write_csv(self.csv,[self.row]*2)
        with self.assertRaisesRegex(ValueError,"Duplicate"):
            self.csv_check()

    def test_unbalanced(self):
        runner.write_csv(self.csv,[dict(self.row,unallocated_budget_usd=1000000)])
        with self.assertRaises(ValueError):
            self.csv_check()

    def test_bad_shape(self):
        runner.write_csv(self.csv,[dict(self.row,evidence_refs_json={})])
        with self.assertRaisesRegex(ValueError,"Noncanonical"):
            self.csv_check()

    def test_foreign_id(self):
        runner.write_csv(self.csv,[dict(self.row,case_id="unknown")])
        with self.assertRaisesRegex(ValueError,"foreign"):
            self.csv_check()

    def save_trace(self):
        p=self.root/"trace.json"
        prod.save(p,self.t)
        p.with_suffix(".sha256").write_text(prod.sha(p))
        return p

    def test_never_resume_offline_as_live(self):
        with self.assertRaisesRegex(ValueError,"Stale"):
            prod.checkpoint(self.save_trace(),self.q,"stamp","production-hybrid")

    def test_checkpoint(self):
        self.assertEqual(runner.compact(prod.checkpoint(self.save_trace(),self.q,"stamp","offline")),runner.compact(self.t))

    def test_modified_trace(self):
        p=self.save_trace()
        p.write_bytes(p.read_bytes()+b" ")
        with self.assertRaisesRegex(ValueError,"digest"):
            prod.checkpoint(p,self.q,"stamp","offline")

    def test_changed_code(self):
        with self.assertRaisesRegex(ValueError,"Stale"):
            prod.checkpoint(self.save_trace(),self.q,"different","offline")

    def test_false_provenance(self):
        self.t["cache_hits"]=[{"origin":"none"}]
        with self.assertRaisesRegex(ValueError,"provenance"):
            prod.checkpoint(self.save_trace(),self.q,"stamp","offline")


class ProductionPacing(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        cfg=prod.pilot.read(prod.pilot.CONFIG)
        self.l=Ledger(Path(self.temp.name)/"temporary.sqlite",cfg,now=lambda:1800000000)
        self.addCleanup(self.l.close)
        self.l.scored_ids=frozenset({"scored"})
        self.l.session_left=1

    def reserve(self):
        return self.l.reserve(PRIMARY,"contract","scored","hash",1000)

    def test_other_scope(self):
        with self.assertRaisesRegex(QuotaStop,"authorized"):
            self.l.reserve(PRIMARY,"contract","pilot","other",1000)

    def test_same_daily_quota(self):
        self.l.finish(self.reserve(),"transient")
        self.assertEqual(self.l.stats()["shared"]["rpd"],1)
        self.assertEqual(self.l.stats()["validation_attempts"],0)

    def test_session_counts_retry(self):
        self.l.finish(self.reserve(),"transient")
        with self.assertRaisesRegex(QuotaStop,"authorized"):
            self.reserve()

    def test_interruption(self):
        self.reserve()
        with self.assertRaisesRegex(QuotaStop,"Unknown delivery"):
            self.reserve()
