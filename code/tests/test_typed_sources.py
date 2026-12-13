"""Real development inputs plus deliberately invalid terms. No transport or genuine model output."""
import unittest
from types import SimpleNamespace
import json
from campaign.gemini import Gemini,Contract
from campaign.gemini_validation import diagnostic
from campaign.terms import Audit,Cap,Price
from campaign.provider import validate_terms,contract_payload,INTERPRET
from campaign.store import Store,requests
import gemini_pilot as a


class Sources(unittest.TestCase):
    def setUp(self):
        self.db=Store(a.DATA)
        self.addCleanup(self.db.close)
        self.q=next(q for q in requests(a.DATA,True) if q.case_id=="case_06")
        self.data=self.db.load(self.q)
        self.m=Gemini(SimpleNamespace(cfg={}),None)
        self.report=next(r for r in self.data["secondary_reports"] if r["numerator"] is not None)
        self.t=Audit(source_id=self.report["report_id"],quote="numerator: "+str(self.report["numerator"]),
                     metric=self.q.secondary_metric,operator=self.q.secondary_operator,limit=self.q.secondary_limit_pct)

    def checked(self,t):
        self.tr={"review":[]}
        eff=self.m.prepare_contract(self.q,self.data,t,self.tr)
        validate_terms(self.q,self.data,eff)
        return eff

    def test_disambiguate_missing_source(self):
        self.t.source_id="PRIVATE_THAT_MUST_NEVER_LEAK"
        with self.assertRaises(ValueError) as exc: self.checked(Contract(audits=[self.t]))
        detail=diagnostic(exc.exception,Contract)
        self.assertEqual(detail["issue"],"missing_source")
        self.assertNotIn("PRIVATE",str(detail))

    def test_disambiguate_unsupported_source(self):
        scope=self.data["case_scopes"][0]
        self.t.source_id=scope["scope_id"]
        with self.assertRaises(ValueError) as exc: self.checked(Contract(audits=[self.t]))
        detail=diagnostic(exc.exception,Contract)
        self.assertEqual(detail["issue"],"unsupported_source_type")
        self.assertEqual(detail["source_kind"],"case_scopes")
        self.assertEqual(detail["source_id"],scope["scope_id"])
        self.assertEqual(detail["path"],["audits",0,"source_id"])

    def test_disambiguate_incorrect_quote(self):
        self.t.source_id=self.q.case_id
        with self.assertRaises(ValueError) as exc: self.checked(Contract(audits=[self.t]))
        detail=diagnostic(exc.exception,Contract)
        self.assertEqual(detail["issue"],"quotation_mismatch")
        self.assertEqual(detail["path"],["audits",0,"quote"])

    def test_verified_json_observation_excluded(self):
        self.t.quote=json.dumps({k:self.report[k] for k in ("numerator","denominator","metric")})
        self.assertEqual(self.checked(Contract(audits=[self.t])).audits,[])
        self.assertTrue(self.tr["review"])

    def test_metric_label_without_new_rule(self):
        self.t.quote=self.report["metric"]
        self.assertFalse(self.checked(Contract(audits=[self.t])).audits)
        self.t.limit+=0.001
        with self.assertRaises(ValueError): self.checked(Contract(audits=[self.t]))

    def test_verified_scope_cap_does_not_pool_markets(self):
        from copy import deepcopy
        s=next(s for s in self.data["case_scopes"] if s["eligible"])
        cap=Cap(source_id=s["scope_id"],quote=json.dumps({"max_spend_usd":s["max_spend_usd"]}),
                amount=s["max_spend_usd"],ads=list({d["ad_id"] for d in self.data["delivery_report"]
                                                    if d["scope_id"]==s["scope_id"]}))
        saved=deepcopy(self.data["case_scopes"])
        self.assertFalse(self.checked(Contract(shared=[cap])).shared)
        self.assertEqual(saved,self.data["case_scopes"])
        self.assertEqual(self.tr["contract_resolution"]["quarantined"][0]["reason"],"existing_scope_cap_only")
        for bad in (dict(amount=cap.amount+1),dict(ads=cap.ads[:-1]),dict(quote="invented")):
            with self.assertRaises(ValueError): self.checked(Contract(shared=[cap.model_copy(update=bad)]))
        self.q.question+=" Apply an additional shared cap."
        with self.assertRaises(ValueError) as exc:
            self.checked(Contract(shared=[cap]))
        self.assertEqual(diagnostic(exc.exception,Contract)["issue"],"ambiguous_authority")

    def test_temporal_and_join_errors_not_recovered(self):
        for patch in (dict(reported_on="2099-12-31"),dict(delivery_id="not-in-source")):
            original=self.report.copy()
            self.report.update(patch)
            with self.assertRaises(ValueError): self.checked(Contract(audits=[self.t]))
            self.report.update(original)

    def test_type_coercion_partial_match_duplicate_or_fabricated_context_fails(self):
        for q in ['{"numerator":true}', '{"numerator":1,"numerator":1}',
                  '{"denominator":-1}', '{"metric":"fake","numerator":1}', '{"numerator":1,"extra":0}']:
            self.t.quote=q
            with self.assertRaises(ValueError): self.checked(Contract(audits=[self.t]))

    def test_duplicate_source_id_is_not_quarantined(self):
        self.data["secondary_reports"].append(dict(self.report))
        with self.assertRaises(ValueError) as exc:
            self.checked(Contract(audits=[self.t]))
        self.assertEqual(diagnostic(exc.exception,Contract)["issue"],"ambiguous_source")

    def test_signed_approval_and_snapshot(self):
        d=self.data["delivery_report"][0]
        row=dict(scope_id=d["scope_id"],ad_id=d["ad_id"],limit_id="ad-limit_800",
                 effective_on="2025-11-05",reported_on="2025-11-06",reason="Signed contribution is $8 per sale.")
        self.data["ad_limits"]=[row,dict(row,limit_id="ad-limit_799",effective_on="2025-10-01"),
                                dict(row,limit_id="ad-limit_801",effective_on="2099-01-01")]
        item=Price(source_id=row["limit_id"],quote="contribution is $8",scope=d["scope_id"],ad=d["ad_id"],
                   contribution=8,includes_credit=False)
        self.assertEqual(self.checked(Contract(prices=[item])).prices,[item])
        for src in ["ad-limit_799","ad-limit_801"]:
            with self.assertRaises(ValueError) as exc:
                self.checked(Contract(prices=[item.model_copy(update={"source_id":src})]))
            self.assertEqual(diagnostic(exc.exception,Contract)["issue"],"inactive_approval")
        from campaign.contract_sources import wire_catalog
        keys=wire_catalog(contract_payload(self.q.model_dump(mode="json"),self.data))
        self.assertEqual(set(keys),{self.q.case_id,self.q.campaign_id,row["limit_id"]})

    def test_unique_verbatim_signed_placement_rebound_without_changing_raw(self):
        d=self.data["delivery_report"][0]
        row=dict(scope_id=d["scope_id"],ad_id=d["ad_id"],limit_id="ad-limit_800",
                 effective_on="2025-11-05",reported_on="2025-11-06",reason="Signed contribution is $8 per sale.")
        self.data["ad_limits"]=[row]
        item=Price(source_id=d["delivery_id"],quote=row["reason"],scope=d["scope_id"],ad=d["ad_id"],
                   contribution=8,includes_credit=False)
        raw=Contract(prices=[item])
        self.assertEqual(self.checked(raw).prices[0].source_id,row["limit_id"])
        self.assertEqual(raw.prices[0].source_id,d["delivery_id"])
        self.assertTrue(self.tr["contract_resolution"]["rebound"])
        self.assertTrue(self.tr["review"])
        for bad in (dict(scope="other"),dict(ad="other"),dict(contribution=9),dict(quote="contribution is $8"),
                    dict(source_id="unknown")):
            with self.assertRaises(ValueError): self.checked(Contract(prices=[item.model_copy(update=bad)]))
        self.data["ad_limits"].append(dict(row,limit_id="ad-limit_799",effective_on="2025-10-01"))
        with self.assertRaises(ValueError): self.checked(raw)

    def test_guard_conflict_requires_review(self):
        self.q.question+=" A second guard also applies."
        with self.assertRaises(ValueError) as exc:
            self.checked(Contract(audits=[self.t]))
        self.assertEqual(diagnostic(exc.exception,Contract)["issue"],"ambiguous_authority")

    def test_all_development_inputs_wire_and_authority(self):
        from campaign.contract_sources import GOVERNED
        from campaign.gemini_quota import Ledger
        from evaluation.sample import RESERVED
        from google.genai import models
        from tempfile import TemporaryDirectory
        from pathlib import Path
        dev=[q for q in requests(a.DATA,True) if q.case_id not in RESERVED]
        self.assertEqual(len(dev),28)
        with TemporaryDirectory() as tmp:
            ledger=Ledger(Path(tmp)/"offline.sqlite",a.read(a.CONFIG))
            try:
                provider=Gemini(ledger,None,selective=True,cache_only=True)
                for req in dev:
                    data=self.db.load(req)
                    tr={"request":req.model_dump(mode="json")}
                    context=contract_payload(tr["request"],data)
                    wire,key,bound,hit,parent=provider.prepare_request("contract",INTERPRET,context,Contract,tr)
                    packet=models._GenerateContentParameters_to_mldev(SimpleNamespace(vertexai=False,enterprise=False),wire)
                    props=packet["generationConfig"]["responseJsonSchema"]["properties"]
                    self.assertLessEqual(bound,ledger.cfg["tpm"])
                    ids={req.case_id,req.campaign_id}
                    for limit in data["ad_limits"]:
                        if max(limit["effective_on"],limit["reported_on"])<=str(req.as_of):
                            ids.add(limit["limit_id"])
                    self.assertTrue(set(tr["governing_sources"])<=ids)
                    self.assertIn(req.case_id,tr["governing_sources"])
                    self.assertIn(req.campaign_id,tr["governing_sources"])
                    for group in GOVERNED:
                        self.assertEqual(set(props[group]["items"]["properties"]["source_id"]["enum"]),
                                         set(tr["governing_sources"]))
                    # An actual historical report ID is never commercial approval, regardless of numbering.
                    from campaign.contract_sources import resolve,catalog,SourceError
                    from campaign.terms import current_limits
                    active=current_limits(data,str(req.as_of),set())
                    refs,kinds=catalog(req,data,{v["limit_id"]:v for v in active.values()})
                    report=data["outcome_reports"][0]
                    with self.assertRaises(SourceError) as e:
                        resolve(refs,kinds,"prices",0,SimpleNamespace(source_id=report["report_id"],quote=report["event"]))
                    self.assertEqual(e.exception.issue,"unsupported_source_type")
                self.assertEqual(ledger.stats()["validation_attempts"],0)
            finally:
                ledger.close()

    def test_order_and_diagnostic_index(self):
        from campaign.gemini_validation import ValidationStop
        from campaign.gemini_quota import Ledger
        from tempfile import TemporaryDirectory
        from pathlib import Path
        from unittest.mock import Mock
        from test_gemini_recovery import response
        with TemporaryDirectory() as tmp:
            ledger=Ledger(Path(tmp)/"tmp.sqlite",a.read(a.CONFIG))
            try:
                trace={"request":self.q.model_dump(mode="json"),"review":[],"usage":[]}
                claim=self.t.model_copy(update={"source_id":self.q.case_id,"quote":"UNTRUSTED_DETAIL"})
                raw=Contract(audits=[self.t,claim])
                send=Mock(return_value=response(raw.model_dump_json()))
                agent=Gemini(ledger,SimpleNamespace(models=SimpleNamespace(generate_content=send)),selective=True)
                with self.assertRaises(ValidationStop) as e: agent.interpret(self.q,self.data,a.DATA,trace)
                self.assertEqual(trace["contract_resolution"]["quarantined"][0]["index"],0)
                self.assertEqual(e.exception.detail["path"],["audits",1,"quote"])
                self.assertEqual(e.exception.detail["issue"],"quotation_mismatch")
                event,=ledger.events()
                self.assertEqual(event["validation"],e.exception.detail)
                self.assertNotIn("UNTRUSTED_DETAIL",str(event))
                self.assertEqual(event["state"],"invalid")
            finally:
                ledger.close()


class Terminal(unittest.TestCase):
    def test_only_exact_exhausted_pair_can_be_deferred(self):
        import gemini_stage_b as b
        from tempfile import TemporaryDirectory
        from pathlib import Path
        from unittest.mock import Mock,patch
        from campaign.gemini_validation import ValidationStop
        cid=b.manifest()[0]
        ledger=Mock()
        row=dict(call_id="end",state="invalid",task="contract",case_id=cid,correction_of="first")
        ledger.events.return_value=[row,dict(row,call_id="first",correction_of=None)]
        with TemporaryDirectory() as tmp:
            folder=Path(tmp)
            self.assertIsNone(b.deferred_case(ledger,folder,None))
            for key in ["first","missing"]:
                with self.assertRaises(ValueError): b.deferred_case(ledger,folder,key)
            with patch.object(b,"contract_status",return_value=None):
                with self.assertRaises(ValueError): b.deferred_case(ledger,folder,"end")
            err=ValidationStop({"reason":"Wrong source type"},Contract,corrected=True)
            err.terminal_id="end"
            with patch.object(b,"contract_status",side_effect=err):
                self.assertEqual(b.deferred_case(ledger,folder,"end")["state"],"deferred")
                err.terminal_id="unrelated"
                with self.assertRaises(ValidationStop): b.deferred_case(ledger,folder,"end")
                (folder/"traces").mkdir()
                (folder/"traces"/(cid+".json")).write_text("{}")
                with self.assertRaises(ValueError): b.deferred_case(ledger,folder,"end")
            ledger.reserve.assert_not_called()

    def test_existing_history_pins_old_wire_identity(self):
        from campaign.gemini_quota import Ledger,QuotaStop,PRIMARY
        from tempfile import TemporaryDirectory
        from pathlib import Path
        from unittest.mock import patch
        with TemporaryDirectory() as tmp:
            ledger=Ledger(Path(tmp)/"tmp.sqlite",a.read(a.CONFIG))
            try:
                model=Gemini(ledger,None,selective=True,correct_invalid=True)
                tr={"request":{"case_id":"synthetic"},"usage":[]}
                payload=dict(request=dict(case_id="synthetic",campaign_id="client",question="Allocate",as_of="2026-01-01"),
                             ad_limits=[],brief="client brief")
                args=("contract",INTERPRET,payload,Contract,tr)
                with patch.object(ledger,"attempted",return_value=True):
                    _,original,bound,_,_=model.prepare_request(*args)
                _,typed,_,_,_=model.prepare_request(*args)
                self.assertNotEqual(original,typed)
                event=ledger.reserve(PRIMARY,"contract","synthetic",original,bound)
                ledger.finish(event,"rejected")
                with self.assertRaisesRegex(QuotaStop,"Terminal rejected"):
                    model.ask(*args)
                self.assertEqual(ledger.stats()["validation_attempts"],1)
            finally:
                ledger.close()
