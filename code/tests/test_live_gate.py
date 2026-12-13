"""Only failure-path tests and synthetic accounting arithmetic. No hosted key reads or transport."""
import json
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
import live_pilot as pilot
from campaign import billing
from campaign.inference import observation_key,compress_text,wire_schema,step_ms,visual_need
from campaign.provider import Provider,Contract,Inspection
from campaign.terms import VisualRule
from pilot import inputs


class Gate(TestCase):
    def setUp(self):
        tmp=TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        change=patch.object(pilot,"BASE",Path(tmp.name))
        change.start()
        self.addCleanup(change.stop)
        self.f=pilot.journal()
        self.f.parent.mkdir()

    def test_baseline_is_not_a_gate(self):
        with self.assertRaises(FileNotFoundError):
            pilot.baseline()

    def test_removed_journal(self):
        (self.f.parent/"stale.txt").touch()
        with self.assertRaises(ValueError):
            pilot.check_budget()

    def test_uncertain_billing(self):
        billing.append(self.f,dict(stage="A",call_id="pending",cost_usd=None))
        with self.assertRaises(ValueError):
            pilot.check_budget()

    def test_truncated_ledger(self):
        billing.append(self.f,dict(stage="A",call_id="pending",cost_usd=None))
        self.f.write_text("")
        with self.assertRaises(ValueError):
            pilot.check_budget()

    def test_shared_journal_across_stages(self):
        self.assertEqual(pilot.journal(),pilot.BASE/"live"/"pilot.jsonl")
        self.assertEqual(pilot.CONFIG["max_cost_usd"],2)
        self.assertEqual(pilot.CONFIG["max_calls"],80)

    def test_charge_includes_retries(self):
        # Arithmetic-only records, never persisted in a live ledger.
        rows=[dict(task="vision",images=2,input_tokens=200,output_tokens=40,latency_ms=10,
                   cost_usd=.002,cached_tokens=4,attempt=n,estimated_image_tokens=150) for n in [1,2]]
        summary=pilot.telemetry(rows)
        self.assertEqual(summary["calls"],2)
        self.assertEqual(summary["retry_calls"],1)
        self.assertEqual(summary["cost_usd"],.004)
        self.assertIsNone(summary["reported_image_tokens"])
        self.assertEqual(summary["vision_request_input_tokens"],400)
        self.assertEqual(summary["latency_ms"],20)

    def test_insufficient_for_next_call(self):
        # A loopback configuration with no credential and a blocked transport.
        cfg=dict(pilot.CONFIG,base_url="http://127.0.0.1:8000/v1",key_env="")
        prov=Provider(cfg,self.f)
        prov.cost=Decimal("1.999")
        with patch("campaign.provider.build_opener",side_effect=AssertionError),self.assertRaises(RuntimeError):
            prov.ask("test","no inference",{},Inspection,{"request":{"case_id":"x"},"usage":[]})
        self.assertFalse(self.f.exists())

    def test_max_calls(self):
        cfg=dict(pilot.CONFIG,base_url="http://127.0.0.1:8000/v1",key_env="")
        prov=Provider(cfg,self.f)
        prov.calls=80
        with patch("campaign.provider.build_opener",side_effect=AssertionError),self.assertRaises(RuntimeError):
            prov.ask("test","no inference",{},Inspection,{"request":{"case_id":"x"},"usage":[]})

    def test_cheaper_model_cannot_replace_approved_model(self):
        self.assertEqual(set(pilot.CONFIG["prices_per_million"]),{pilot.MODEL})
        self.assertEqual(pilot.CONFIG["text_model"],pilot.CONFIG["vision_model"])

    def test_review_partial_not_accurate(self):
        labels=dict(semantic=dict(x=True,y=None))
        self.assertIsNone(pilot.score_review(labels,labels)["semantic"]["accuracy"])

    def test_tampered_review(self):
        with self.assertRaises(ValueError):
            pilot.score_review(dict(creative={}),dict(creative=dict(ocr=None)))

    def test_zero_measured_not_missing(self):
        labels=dict(creative=dict(ocr=False))
        self.assertEqual(pilot.score_review(labels,labels)["creative"]["accuracy"],0)

    def test_unreviewed_ratings(self):
        labels=dict(creative=dict(ocr="yes"))
        with self.assertRaises(ValueError):
            pilot.score_review(labels,labels)

    def test_schema_titles_only(self):
        schema=wire_schema(Contract)
        self.assertEqual(schema["additionalProperties"],False)
        self.assertIn("packages",schema["properties"]["mode"]["enum"])
        self.assertNotIn("title",schema["properties"]["mode"])

    def test_content_identity(self):
        meta={"sha256":"asset","frame_sha256":"pixels","card":1,"crop_pct":100,"ms":500,
              "start_ms":0,"end_ms":1000,"segment":"one"}
        key=lambda **kw: observation_key(b"model prompt and cue",[(dict(meta,**kw),"")],"endpoint")
        self.assertEqual(key(),key(segment="another"))
        for k,v in dict(sha256="other",frame_sha256="changed",card=2,crop_pct=80,ms=560,
                        start_ms=10,end_ms=1200).items():
            self.assertNotEqual(key(),key(**{k:v}))
        self.assertNotEqual(key(),observation_key(b"different model",[(meta,"")],"endpoint"))

    def test_duplicate_strings(self):
        text="approved text "*30
        packed=compress_text(dict(first=[text],second=[text]))
        self.assertEqual(packed["second"][0]["same_text_at"],["first",0])
        self.assertEqual(packed["first"][0],text)

    def test_creative_word_is_not_visual_authority(self):
        q,d=inputs("synthetic_margin")
        self.assertIsNone(visual_need("Which creative earns the next dollar?",d,Contract(),d["delivery_report"][0],""))

    def test_explicit_cue_demands_finer_sampling(self):
        self.assertLess(step_ms(None,"verify transition",True),step_ms(None,"compare",True))

    def test_exact_image_reserve(self):
        self.assertEqual(billing.price(pilot.PRICES,400000,4096),Decimal(".318432"))

    def test_offline_ocr_has_no_vision_proof(self):
        with self.assertRaises(ValueError):
            pilot.validate_observations([{"delivery":"example","ocr":"unverified"}],[])

    def test_evidence_missing_observations(self):
        with self.assertRaises(ValueError):
            pilot.validate_observations([], [{"images":1,"vision_proofs":["missing"]}])

    def test_observation_without_evidence_fails(self):
        p=Provider(pilot.CONFIG,self.f)
        p.observation_dir=self.f.parent
        (p.observation_dir/"key.json").write_text('{"answer":{"observations":[]},"call_id":"missing"}')
        with self.assertRaises(ValueError):
            p.read_observation("key",{})
