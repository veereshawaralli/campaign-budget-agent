"""No network, actual key or production journal. Simulate SDK errors in a temporary ledger."""
import json
import unittest
from tempfile import TemporaryDirectory
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
from google.genai import errors, models
from campaign.gemini import (Gemini, Contract, TASKS, json_schema, safe_answer, request_parts)
from campaign.gemini_quota import Ledger, QuotaStop, PRIMARY
from campaign.provider import INTERPRET, contract_payload
from campaign.store import Store, requests
import gemini_pilot as pilot


class Rejection(unittest.TestCase):
    def setUp(self):
        self.cfg = pilot.read(pilot.CONFIG)
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = Ledger(Path(tmp.name)/"test.db", self.cfg)
        self.addCleanup(self.store.close)

    def reject(self, message, reason=None, status="INVALID_ARGUMENT"):
        detail = {"reason":reason, "metadata":{"private":"PRIVATE_SENTINEL"}}
        error = errors.ClientError(400, {"error":{"message":message,"status":status,"details":[detail]}})
        client = SimpleNamespace(models=SimpleNamespace(generate_content=Mock(side_effect=error)))
        agent = Gemini(self.store, client)
        for _ in range(2):
            with self.assertRaises(QuotaStop):
                agent.ask("contract", INTERPRET, {}, Contract, {"request":{"case_id":"unit"},"usage":[]})
        self.assertEqual(client.models.generate_content.call_count, 1)
        report = pilot.usage(self.store)
        self.assertEqual((report["attempts"],report["unknown_usage"]), (1,1))
        event, = self.store.events()
        self.assertEqual(event["state"],"rejected")
        self.assertNotIn("PRIVATE_SENTINEL",json.dumps([event,report]))
        diag = report["last_http_error"]
        self.assertEqual(diag["http_status"],400)
        self.assertEqual(diag["task"],"contract")
        return diag["diagnostic"]

    def test_schema_error_keeps_safe_context(self):
        d = self.reject("The specified schema produces a constraint that has too many states. PRIVATE_SENTINEL")
        self.assertEqual(d["provider_status"],"INVALID_ARGUMENT")
        self.assertEqual(d["category"],"schema_complexity")

    def test_specific_error_reason_and_known_safe_message(self):
        msg = "API key not valid. Please pass a valid API key."
        d = self.reject(msg,"API_KEY_INVALID")
        self.assertEqual(d["reason"],"API_KEY_INVALID")
        self.assertEqual(d["message"],msg)

    def test_project_restriction(self):
        d = self.reject("Gemini API free tier is not available in your country. PRIVATE_SENTINEL",
                        status="FAILED_PRECONDITION")
        self.assertEqual(d["category"],"free_tier")

    def test_untrusted_fields_are_never_echoed(self):
        d = self.reject("PRIVATE_SENTINEL","PRIVATE_SENTINEL","PRIVATE_SENTINEL")
        self.assertEqual(d["category"],"unknown")
        self.assertIsNone(d["message"])

    def test_legacy_status_does_not_guess_provider_message(self):
        event = self.store.reserve(PRIMARY,"contract","unit","old",100)
        event["http_status"] = 400
        self.store.finish(event,"rejected")
        info = pilot.usage(self.store)["last_http_error"]
        self.assertEqual(info["http_status"],400)
        self.assertIsNone(info["diagnostic"])

    def test_contract_retains_fields_without_optional_branches(self):
        schema = json_schema(Contract)
        self.assertEqual(set(schema["required"]),set(Contract.model_fields))
        self.assertEqual(set(schema["properties"]),set(Contract.model_fields))
        self.assertEqual(schema["properties"]["local_ceiling"]["type"],["number","null"])
        self.assertEqual(schema["properties"]["minimum"]["type"],"integer")
        for cls in TASKS.values():
            self.assertNotIn('"anyOf"',json.dumps(json_schema(cls)))

    def test_local_constraints_still_apply(self):
        for raw in ['{"minimum":-1}', '{"local_ceiling":101}', '{"minimum":"1"}',
                    '{"shared":[{"source_id":"a","quote":"b","ads":[],"amount":2}]}']:
            with self.assertRaises(ValueError):
                safe_answer(raw,Contract,())

    def test_pinned_sdk_serialization_before_transport(self):
        db = Store(pilot.DATA)
        self.addCleanup(db.close)
        q = next(q for q in requests(pilot.DATA,True) if q.case_id == pilot.CID)
        payload = contract_payload(q.model_dump(mode="json"),db.load(q))
        req, _, bound = request_parts(self.cfg,PRIMARY,"contract",INTERPRET,payload,Contract,(),())
        self.assertLess(bound,self.cfg["tpm"])
        class OfflineStop(Exception):
            pass
        capture = Mock(side_effect=OfflineStop)
        sdk = models.Models(api_client_=SimpleNamespace(vertexai=False,enterprise=False,request=capture))
        with self.assertRaises(OfflineStop):
            sdk.generate_content(**req)
        method,path,body,_ = capture.call_args.args
        self.assertEqual((method,path),("post","models/"+PRIMARY+":generateContent"))
        g = body["generationConfig"]
        self.assertEqual(set(g),{"responseJsonSchema","maxOutputTokens","responseMimeType"})
        self.assertEqual(g["responseJsonSchema"],json_schema(Contract))
        self.assertEqual(len(body["contents"][0]["parts"]),1)
        self.assertIn("request",json.loads(body["contents"][0]["parts"][0]["text"]))
