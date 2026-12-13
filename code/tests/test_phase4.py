"""Pilot safety checks use offline inputs, invalid evidence and arithmetic only."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from campaign import provider,runner
from campaign.terms import Contract
from campaign.store import Store,requests
from pilot import DEVELOPMENT,SYNTHETIC,inputs

ROOT=Path(__file__).resolve().parents[2]
DATA=ROOT/"dataset"


class Safety(unittest.TestCase):
    def test_prevent_ungated_pilot(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(runner,"Provider",side_effect=AssertionError("unguarded provider")):
            with self.assertRaises(ValueError):
                runner.run(DATA,"pilot",{"provider":"offline-test"},Path(temp))

    def test_no_delivery_for_finance_only(self):
        req,d=inputs("synthetic_margin")
        d["video_segment_metrics"]=[dict(delivery_id="flight0")]
        self.assertFalse(provider.visual_need(req.question,d,Contract(),d["delivery_report"][0],""))

    def test_assignment_requires_inspection(self):
        req,d=inputs("synthetic_routing")
        self.assertTrue(provider.visual_need(req.question,d,Contract(),d["delivery_report"][0],""))

    def test_requested_or_signed_evidence(self):
        req,d=inputs("synthetic_margin")
        f=d["delivery_report"][0]
        self.assertTrue(provider.visual_need(req.question,d,Contract(inspect=["flight0"]),f,""))
        self.assertTrue(provider.visual_need(req.question,d,Contract(),f,"Signed trafficking handoff"))
        self.assertTrue(provider.visual_need("Check the overlay",d,Contract(),f,""))

    def test_pilot_manifest(self):
        import live_pilot as pilot
        self.assertEqual(pilot.stage_ids("A"),("case_01",))
        self.assertEqual(set(pilot.stage_ids("B")),set(DEVELOPMENT[1:]+SYNTHETIC))
        self.assertEqual(len(pilot.stage_ids("B")),9)
        with self.assertRaises(ValueError):
            pilot.stage_ids("all")

    def test_no_offline_promotion(self):
        import live_pilot as pilot
        with self.assertRaises(ValueError):
            pilot.verify_live({"request":{"case_id":"case_01"},"usage":[],"media":[]},[],"A")

    def test_no_b_without_a(self):
        import live_pilot as pilot
        with tempfile.TemporaryDirectory() as temp, patch.object(pilot,"BASE",Path(temp)),patch.object(pilot,"Provider",side_effect=AssertionError):
            with self.assertRaises((ValueError,FileNotFoundError)):
                pilot.launch("B")

    def test_null_usage_blocks(self):
        from campaign.billing import resume
        with tempfile.TemporaryDirectory() as t:
            f=Path(t)/"ledger"
            f.write_text('{"call_id":"id","cost_usd":null}\n')
            with self.assertRaises(ValueError):
                resume(f)
