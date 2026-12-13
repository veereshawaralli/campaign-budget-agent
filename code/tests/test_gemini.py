"""Quota simulations use temporary local state and synthetic counters only. No live client."""
import json
import unittest
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch
from campaign.gemini_quota import validate,QuotaStop,Ledger,PRIMARY,SECONDARY,reset,day,PACIFIC
from campaign.gemini import (Gemini,TASKS,options,request_parts,client_for_free_project,read_usage,
                             pause_for,safe_answer,Contract,Inspection,Answer)
from campaign.gemini_pair import pack,compare,Pair
from campaign.provider import INTERPRET,VISION,contract_payload
from campaign.store import Store,requests
from campaign.media import decode
import gemini_pilot as pilot


class SDK(unittest.TestCase):
    def setUp(self):
        self.cfg=pilot.read(pilot.CONFIG)

    def test_official_package_and_retry_settings(self):
        import importlib.metadata
        self.assertEqual(importlib.metadata.version("google-genai"),"3.9.0")
        h=options(self.cfg)
        self.assertEqual(h.retry_options.attempts,1)
        self.assertFalse(h.client_args["follow_redirects"])
        self.assertFalse(h.client_args["trust_env"])
        self.assertEqual(h.base_url,"https://generativelanguage.googleapis.com")

    def test_sdk_developer_wire_shapes(self):
        # Pure serialization via the pinned SDK, no client initialization or transport.
        from google.genai import models
        db=Store(pilot.DATA)
        self.addCleanup(db.close)
        q=requests(pilot.DATA,True)[0]
        data=db.load(q)
        asset=next(a for a in data["ads"] if a["media_path"])
        frame=next(decode(pilot.DATA,asset,data["video_segment_metrics"][:1]))
        for name,cls in TASKS.items():
            payload=contract_payload(q.model_dump(mode="json"),data) if name=="contract" else {}
            for m in (PRIMARY,SECONDARY):
                frames=[frame] if name=="vision" else []
                request,key,bound=request_parts(self.cfg,m,name,INTERPRET,payload,cls,[x[1] for x in frames],frames)
                wire=models._GenerateContentParameters_to_mldev(SimpleNamespace(vertexai=False,enterprise=False),request)
                self.assertEqual(wire["_url"]["model"],"models/"+m)
                self.assertEqual(wire["generationConfig"]["responseMimeType"],"application/json")
                self.assertIn("responseJsonSchema",wire["generationConfig"])
                self.assertNotIn("temperature",wire["generationConfig"])
                self.assertFalse(request["config"].automatic_continuation)
                self.assertLess(bound,self.cfg["tpm"])
                if frames:
                    self.assertEqual(wire["contents"][0]["parts"][1]["inlineData"].mime_type,"image/png")

    def test_key_not_read_without_explicit_confirmation(self):
        with patch("campaign.gemini.os.environ",{}),self.assertRaises(ValueError):
            client_for_free_project(self.cfg,False)

    def test_credential_missing(self):
        with patch("campaign.gemini.os.environ",{}),self.assertRaises(ValueError):
            client_for_free_project(self.cfg,True)

    def test_explicit_free_only(self):
        for name,value in [("primary","some-other-model"),("secondary","other"),("max_cost_usd",.01),
                           ("tier","paid"),("batch_size",2),("rpm",15),("tpm",250000),("rpd",500),
                           ("timeout_ms",0),("max_attempts",4),("api_key","")]:
            with self.subTest(name=name),self.assertRaises(ValueError):
                validate(dict(self.cfg,**{name:value}))

    def test_model_switch_invalidates_cache(self):
        def key(m,p):
            return request_parts(self.cfg,m,"contract","prompt",p,Contract,(),())[1]
        self.assertNotEqual(key(PRIMARY,{}),key(SECONDARY,{}))
        self.assertNotEqual(key(PRIMARY,{"price":3}),key(PRIMARY,{"price":4}))

    def test_window_and_cue_bind_observation(self):
        def key(start,cue):
            return request_parts(self.cfg,PRIMARY,"vision",VISION,{"cue":cue},Inspection,
                                ["iVBORw0KGgo="],[({"start_ms":start},"")])[1]
        self.assertNotEqual(key(0,"header"),key(100,"header"))
        self.assertNotEqual(key(0,"header"),key(0,"logo"))

    def test_unknown_provider_rejected(self):
        with self.assertRaises(ValueError):
            request_parts(self.cfg,"unknown","contract","prompt",{},Contract,(),())

    def test_misaligned_or_missing_images(self):
        with self.assertRaises(ValueError):
            request_parts(self.cfg,PRIMARY,"vision","prompt",{},Inspection,(),())
        with self.assertRaises(ValueError):
            safe_answer('{"observations":[]}',Inspection,["one"])

    def test_disallow_contract_extension(self):
        with self.assertRaises(ValueError):
            safe_answer('{"spend":300}',Contract,())

    def test_missing_usage(self):
        with self.assertRaises(ValueError):
            read_usage(SimpleNamespace(usage_metadata=None),PRIMARY)

    def test_accounting_includes_thoughts(self):
        quantities=SimpleNamespace(prompt_token_count=110,candidates_token_count=20,thoughts_token_count=15,
            total_token_count=145,cached_content_token_count=8,tool_use_prompt_token_count=0,
            prompt_tokens_details=[SimpleNamespace(modality="IMAGE",token_count=60)])
        audit=read_usage(SimpleNamespace(model_version=PRIMARY,usage_metadata=quantities),PRIMARY)
        self.assertEqual((audit["reported_image_tokens"],audit["output_tokens"],audit["total_tokens"]),(60,35,145))
        quantities.total_token_count=1
        with self.assertRaises(ValueError):
            read_usage(SimpleNamespace(model_version=PRIMARY,usage_metadata=quantities),PRIMARY)


class Quota(unittest.TestCase):
    def setUp(self):
        self.cfg=pilot.read(pilot.CONFIG)
        temp=TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.file=Path(temp.name)/"counter.db"
        self.t=datetime(2026,12,12,15,tzinfo=PACIFIC).timestamp()
        self.reopen()

    def reopen(self):
        self.ledger=Ledger(self.file,self.cfg,now=lambda:self.t,sleep=self.advance)
        self.addCleanup(self.ledger.close)

    def advance(self,n):
        self.t+=n

    def take(self,key="one",m=PRIMARY,size=1000):
        return self.ledger.reserve(m,"contract","unit",key,size)

    def test_pending_survives_process_restart(self):
        self.take()
        self.ledger.close()
        self.reopen()
        with self.assertRaises(QuotaStop):
            self.take("next")

    def test_uncertain_does_not_automatically_retry(self):
        self.take()
        self.advance(90000)
        with self.assertRaises(QuotaStop):
            self.take()

    def test_two_models_share_allowance(self):
        self.ledger.cfg["rpd"]=1
        self.ledger.finish(self.take(),"rejected")
        with self.assertRaises(QuotaStop):
            self.take("two",SECONDARY)
        self.assertEqual(self.ledger.stats()[SECONDARY]["rpd"],0)

    def test_daily_reset_and_lifetime_validation_cap(self):
        self.ledger.cfg.update(rpd=1,validation_calls=2)
        self.ledger.finish(self.take(),"rejected")
        self.t=reset(self.t)+1
        self.ledger.finish(self.take("two"),"rejected")
        self.t=reset(self.t)+1
        with self.assertRaises(QuotaStop):
            self.take("three")

    def test_reset_is_midnight_pacific(self):
        point=reset(self.t)
        self.assertEqual(day(point-1),"2026-12-12")
        self.assertEqual(day(point),"2026-12-13")
        self.assertEqual(datetime.fromtimestamp(point,PACIFIC).hour,0)

    def test_token_pacing(self):
        start=self.t
        self.ledger.finish(self.take(size=100001),"rejected")
        self.take("two",SECONDARY,size=100001)
        self.assertGreaterEqual(self.t-start,60)

    def test_refuse_oversized(self):
        with self.assertRaises(QuotaStop):
            self.take(size=200001)
        self.assertEqual(self.ledger.stats()["validation_attempts"],0)

    def test_rpm_spacing(self):
        start=self.t
        self.ledger.finish(self.take(),"rejected")
        self.take("two")
        self.assertGreaterEqual(self.t-start,5)

    def test_429_persistent_cooldown(self):
        start=self.t
        self.ledger.finish(self.take(),"limited",cooldown=self.t+95)
        self.ledger.close()
        self.reopen()
        e=self.take()
        self.assertEqual(e["attempt"],2)
        self.assertGreaterEqual(self.t-start,95)

    def test_limited_retries(self):
        for _ in range(3):
            self.ledger.finish(self.take(),"transient")
        with self.assertRaises(QuotaStop):
            self.take()

    def test_timeout_reservation_before_transport(self):
        transport=SimpleNamespace(generate_content=lambda **kw:(_ for _ in ()).throw(TimeoutError()))
        test=Gemini(self.ledger,SimpleNamespace(models=transport))
        with self.assertRaises(QuotaStop):
            test.ask("contract","test",{},Contract,dict(request={"case_id":"unit"},usage=[]))
        self.assertEqual(list(self.ledger.events())[0]["state"],"uncertain")

    def test_cache_digest_integrity(self):
        # Deliberately corrupt bytes, no model output constructed.
        row=self.take()
        row["answer_sha256"]="invalid"
        self.ledger.finish(row,"complete","corrupt")
        with self.assertRaises(QuotaStop):
            self.ledger.cached("one")

    def test_cache_reuse_after_restart(self):
        # Opaque storage sentinel tests only the journal, never parsed as a response.
        row=self.take()
        row["answer_sha256"]=pilot.digest(b"storage-sentinel")
        self.ledger.finish(row,"complete","storage-sentinel")
        self.ledger.close()
        self.reopen()
        self.assertEqual(self.ledger.cached("one")[0],"storage-sentinel")
        with self.assertRaises(QuotaStop):
            self.take()

    def test_unknown_origin_not_live(self):
        with self.assertRaises(ValueError):
            pilot.verified_events({"execution_mode":"offline"},self.ledger)

    def test_quota_retry_header_and_daily(self):
        status=SimpleNamespace(code=429,response=SimpleNamespace(headers={"retry-after":"98"}))
        self.assertGreaterEqual(pause_for(status,1,self.t)-self.t,98)
        status.details="GenerateRequestsPerDay"
        self.assertGreater(pause_for(status,1,self.t),reset(self.t))

    def test_transient_backoff(self):
        status=SimpleNamespace(code=503)
        self.assertEqual(pause_for(status,2,self.t)-self.t,6.25)
        self.assertIsNone(pause_for(SimpleNamespace(code=401),1,self.t))

    def test_invalid_pair_cannot_enter_production(self):
        with self.assertRaises(ValueError):
            request_parts(self.cfg,PRIMARY,"contract","pair",{},Pair,(),())

    def test_pair_rejects_duplicate_sources(self):
        db=Store(pilot.DATA)
        self.addCleanup(db.close)
        item=requests(pilot.DATA,True)[0]
        with self.assertRaises(ValueError):
            pack([(item,db.load(item))]*2)

    def test_cross_case_pair_ineligible_without_outputs(self):
        db=Store(pilot.DATA)
        self.addCleanup(db.close)
        items=[(q,db.load(q)) for q in requests(pilot.DATA,True) if q.case_id in ("case_01","case_06")]
        self.assertEqual(len(pack(items)["cases"]),2)
        with self.assertRaises(ValueError):
            compare(items,[],'{"cases":[]}')
