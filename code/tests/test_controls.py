import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from campaign.provider import Provider,Inspection


class Safety(unittest.TestCase):
    def setUp(self):
        self.cfg=json.loads((Path(__file__).resolve().parents[1]/"provider.example.json").read_text())
        self.cfg["max_cost_usd"]=2
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.ledger=Path(self.temp.name)/"ledger.jsonl"

    def test_negative_rate(self):
        self.cfg["prices_per_million"][self.cfg["vision_model"]]["cached"]=-1
        with self.assertRaises(ValueError):
            Provider(self.cfg,self.ledger)

    def test_host_requires_key(self):
        self.cfg["key_env"]=""
        with self.assertRaises(ValueError):
            Provider(self.cfg,self.ledger)

    def test_missing_ledger(self):
        with self.assertRaises(ValueError):
            Provider(self.cfg,None)

    def test_loopback(self):
        self.cfg.update(key_env="",base_url="http://127.0.0.1:8000/v1")
        self.cfg["prices_per_million"][self.cfg["text_model"]]={"input":0,"output":0}
        Provider(self.cfg,self.ledger)

    def test_bad_timeout(self):
        self.cfg.update(timeout_seconds=-1)
        with self.assertRaises(ValueError):
            Provider(self.cfg,self.ledger)

    def test_negative_recorded_cost(self):
        self.ledger.write_text('{"cost_usd":-1}\n')
        with self.assertRaises(ValueError):
            Provider(self.cfg,self.ledger)

    def test_restart_spend(self):
        self.ledger.write_text('{"cost_usd":0.8}\n')
        self.assertEqual(float(Provider(self.cfg,self.ledger).cost),.8)

    def test_timeout_is_pre_reserved(self):
        self.cfg.update(key_env="",base_url="http://127.0.0.1:8000/v1")
        with patch("campaign.provider.build_opener",side_effect=TimeoutError):
            with self.assertRaises(TimeoutError):
                Provider(self.cfg,self.ledger).ask("test","no network",{},Inspection,{"usage":[],"request":{"case_id":"x"}})
        self.assertIn("reserved_usd",self.ledger.read_text())
        with self.assertRaises(ValueError):
            Provider(self.cfg,self.ledger)

    def test_no_transport_when_ceiling_too_low(self):
        self.cfg.update(key_env="",base_url="http://127.0.0.1:8000/v1",max_cost_usd=.000001)
        with patch("campaign.provider.build_opener",side_effect=AssertionError):
            with self.assertRaises(RuntimeError):
                Provider(self.cfg,self.ledger).ask("test","no network",{},Inspection,{"usage":[],"request":{"case_id":"x"}})
