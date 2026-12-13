"""Offline reference-domain regression tests. No original response is inferred."""
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
import gemini_pilot as a
from campaign.gemini import Contract,Gemini
from campaign.provider import INTERPRET,contract_payload,validate_terms
from campaign.gemini_validation import diagnostic
from campaign.gemini_quota import Ledger
from campaign.store import requests,Store
from pilot import inputs


class References(unittest.TestCase):
    def setUp(self):
        self.store=Store(a.DATA)
        self.addCleanup(self.store.close)
        self.cases={r.case_id:r for r in requests(a.DATA,True)}
        self.cfg=a.read(a.CONFIG)
        d=TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.db=Ledger(Path(d.name)/"fixture.db",self.cfg)
        self.addCleanup(self.db.close)
        self.provider=Gemini(self.db,None,selective=True,cache_only=True)
        self.req=self.cases["case_30"]
        self.data=self.store.load(self.req)

    def schema(self,req,data):
        tr=dict(request=req.model_dump(mode="json"))
        context=contract_payload(tr["request"],data)
        req,_,_,_,_=self.provider.prepare_request("contract",INTERPRET,context,Contract,tr)
        return req["config"].response_json_schema["properties"]

    def test_media_choices_match_exact_deliveries(self):
        obj=self.schema(self.req,self.data)
        ids={v["delivery_id"] for v in self.data["delivery_report"]}
        self.assertEqual(set(obj["inspect"]["items"]["enum"]),ids)
        self.assertEqual(set(obj["visual"]["items"]["properties"]["delivery"]["enum"]),ids)

    def test_unknown_inspect_index_and_wrong_type(self):
        first=self.data["delivery_report"][0]
        with self.assertRaises(ValueError) as issue:
            validate_terms(self.req,self.data,Contract(inspect=[first["delivery_id"],first["ad_id"]]))
        record=diagnostic(issue.exception,Contract)
        self.assertEqual(record["path"],["inspect",1])
        self.assertEqual(record["issue"],"wrong_identifier_type")

    def test_no_media_has_no_inspection_slots(self):
        req,data=inputs("synthetic_routing")
        obj=self.schema(req,data)
        self.assertEqual(obj["inspect"]["maxItems"],0)
        self.assertEqual(obj["visual"]["maxItems"],0)
        with self.assertRaises(ValueError):
            validate_terms(req,data,Contract(inspect=[data["delivery_report"][0]["delivery_id"]]))

    def test_exact_comparison_roles_and_pending(self):
        req,data=inputs("synthetic_routing")
        obj=self.schema(req,data)
        def choices(field,key):
            return set(obj[field]["items"]["properties"][key]["enum"])
        self.assertEqual(choices("partial","delivery"),{"flight2"})
        self.assertEqual(choices("nonpoolable","source_id"),{"flight0","flight1","flight2"})
        self.assertEqual(choices("comparison_changes","source_id"),{"trial"})
        self.assertIn("flight1",choices("reject","source_id"))
        self.assertNotIn("trial",choices("reject","source_id"))
        self.assertIn("flight2",choices("special_terms","source_id"))

    def test_unassigned_synthetic_flights_cannot_cite_assignment(self):
        req,data=inputs("synthetic_margin")
        obj=self.schema(req,data)
        self.assertEqual(obj["nonpoolable"]["maxItems"],0)
        self.assertEqual(obj["comparison_changes"]["maxItems"],0)
        self.assertEqual(obj["partial"]["maxItems"],0)

    def test_legitimate_peer_not_available_for_spend(self):
        r=self.cases["case_33"]
        data=self.store.load(r)
        obj=self.schema(r,data)
        peers={f["delivery_id"] for f in data["peer_deliveries"]}
        self.assertTrue(peers)
        self.assertTrue(peers<=set(obj["inspect"]["items"]["enum"]))
        self.assertFalse({f["ad_id"] for f in data["peer_deliveries"]}&
                         set(obj["prices"]["items"]["properties"]["ad"]["enum"]))
        validate_terms(r,data,Contract(inspect=sorted(peers)))

    def test_wrong_data_ownership_or_duplicate_cannot_be_encoded(self):
        from copy import deepcopy
        for field,value in [("case_id","different"),("campaign_id","different"),("ad_source","peer")]:
            data=deepcopy(self.data)
            target="case_scopes" if field=="case_id" else "ads"
            for row in data[target]:
                row[field]=value
            with self.assertRaisesRegex(ValueError,"ownership"):
                self.schema(self.req,data)
        self.data["delivery_report"].append(self.data["delivery_report"][0])
        with self.assertRaisesRegex(ValueError,"delivery inventory"):
            self.schema(self.req,self.data)

    def test_incomplete_retrieval_stops_before_inference(self):
        req,data=inputs("synthetic_routing")
        data["ab_tests"][0]["delivery_id"]="unretrieved"
        with self.assertRaisesRegex(ValueError,"Incomplete"):
            self.schema(req,data)
        self.req.question+=" Check delivery_999999999."
        with self.assertRaisesRegex(ValueError,"absent"):
            self.schema(self.req,self.data)
        self.assertEqual(self.db.stats()["validation_attempts"],0)

    def test_reference_status_disambiguation(self):
        from campaign.reference_domains import classify_unseen
        old=self.store.load(self.cases["case_01"])["delivery_report"][0]
        flight=self.data["delivery_report"][0]
        self.assertEqual(classify_unseen(a.DATA,self.req,old["delivery_id"]),"cross_case")
        self.assertEqual(classify_unseen(a.DATA,self.req,flight["delivery_id"]),"missing_retrieval")
        self.assertEqual(classify_unseen(a.DATA,self.req,"delivery_999999999"),"unseen_delivery")
        from datetime import date
        self.req.as_of=date(1990,1,1)
        self.assertEqual(classify_unseen(a.DATA,self.req,flight["delivery_id"]),"after_cutoff")

    def test_untrusted_identifier_sanitization(self):
        from campaign.gemini_validation import ValidationStop
        with self.assertRaises(ValueError) as issue:
            validate_terms(self.req,self.data,Contract(inspect=["PRIVATE_SENTINEL"]))
        detail=diagnostic(issue.exception,Contract)
        self.assertNotIn("PRIVATE",str(detail)+str(ValidationStop(detail,Contract)))
        self.assertEqual(len(detail["reference_sha256"]),64)
        self.assertEqual(detail["issue"],"unknown_identifier")

    def test_inspection_repetition_diagnosed(self):
        value=self.data["delivery_report"][0]["delivery_id"]
        with self.assertRaises(ValueError) as issue:
            validate_terms(self.req,self.data,Contract(inspect=[value,value]))
        detail=diagnostic(issue.exception,Contract)
        self.assertEqual(detail["path"],["inspect",1])
        self.assertEqual(detail["issue"],"duplicate_reference")
        self.assertEqual(detail["reference_id"],value)

    def test_table_serialization_errors_fail_closed(self):
        from campaign.reference_domains import rows
        for entry in [dict(columns=["a","a"],rows=[[1,2]]),dict(columns=["a"],rows=[[]]),
                      dict(columns=["a"],rows=[[1,2]]),dict(fields=[],rows=[])]:
            with self.assertRaisesRegex(ValueError,"Malformed"):
                rows({"t":entry},"t")

    def test_nested_placement_domain(self):
        from campaign.reference_domains import domains
        from campaign.terms import Package,Part
        req,data=inputs("synthetic_margin")
        obj=self.schema(req,data)
        fields=obj["packages"]["items"]["properties"]["parts"]["items"]["properties"]
        self.assertEqual(set(fields["ad"]["enum"]),{"north","south"})
        self.assertEqual(fields["scope"]["enum"],["town"])
        wrong=Part(ad="north",scope="other",cost=1,outcomes=2,numerator=1,denominator=3)
        package=Package(name="x",parts=[wrong],excludes=[],quote="test",source_id=req.case_id)
        with self.assertRaises(ValueError) as issue:
            domains(req.model_dump(mode="json"),data).validate(Contract(packages=[package]))
        self.assertEqual(issue.exception.path,["packages",0,"parts",0,"scope"])

    def test_existing_request_stays_terminal_and_revision_bound(self):
        from campaign.gemini import request_parts
        from campaign.gemini_quota import PRIMARY,QuotaStop
        from unittest.mock import patch
        import campaign.gemini as adapter
        tr={"request":self.req.model_dump(mode="json"),"usage":[]}
        args=("contract",INTERPRET,contract_payload(tr["request"],self.data),Contract,tr)
        captured=[]
        def intercepted(*args,**kw):
            v=request_parts(*args,**kw)
            captured.append(v)
            return v
        with patch.object(adapter,"request_parts",side_effect=intercepted):
            self.provider.prepare_request(*args)
        _,key,bound=captured[-2]
        e=self.db.reserve(PRIMARY,"contract",self.req.case_id,key,bound)
        e["validation"]={"reason":"Unknown delivery requested"}
        self.db.finish(e,"invalid")
        req,new,bound,previous,parent=self.provider.prepare_request(*args)
        self.assertNotEqual(new,key)
        self.assertEqual(parent["call_id"],e["call_id"])
        self.assertIn("enum",req["config"].response_json_schema["properties"]["inspect"]["items"])
        with self.assertRaises(QuotaStop): self.provider.ask(*args)
        self.assertEqual(self.db.stats()["validation_attempts"],1)

    def test_explanation_targets_verified_references_only(self):
        from campaign.gemini import Answer
        from campaign.provider import EXPLAIN
        payload=dict(context=dict(ads=[dict(ad_id="ad",ad_copy="Words")],delivery_report=[]),
                     verified={"ad":"copy","flight":"spend"},selected=[{"ad":"ad","scope":"s"}],media=[])
        req,_,_,_,_=self.provider.prepare_request("explanation",EXPLAIN,payload,Answer,{"request":{"case_id":"x"}})
        props=req["config"].response_json_schema["properties"]
        item=props["recommendations"]["items"]["properties"]
        self.assertEqual(item["source_id"]["enum"],["ad"])
        self.assertEqual(item["ad_variant_id"]["enum"],["ad"])
        self.assertEqual(set(props["references"]["items"]["properties"]["source_id"]["enum"]),{"ad","flight"})
        self.assertEqual(props["proposals"]["items"]["properties"]["status"]["enum"],["proposed"])

    def test_replay_preserves_origin_multiplicity(self):
        from gemini_stage_b import equivalent_checkpoint
        old={"usage":[{"call_id":"x","state":"complete"}],"cache_hits":[{"origin":"x"}],"plan":{"cost":1}}
        new={"usage":[],"cache_hits":[{"origin":"x"},{"origin":"x"}],"plan":{"cost":1}}
        equivalent_checkpoint(old,new)
        for change in ({"plan":{"cost":2}},{"cache_hits":[{"origin":"x"}]},
                       {"cache_hits":[{"origin":"y"},{"origin":"x"}]}):
            with self.assertRaisesRegex(ValueError,"replay mismatch"):
                equivalent_checkpoint(old,dict(new,**change))

    def test_comparison_variable_alone_needs_no_new_copy(self):
        from campaign.decision_text import needs_author
        q="Evaluate the existing caption variants and identify confounding."
        self.assertFalse(needs_author(q,{}))
        self.assertTrue(needs_author(q,{"creative":True}))
        self.assertTrue(needs_author(q+" Write a new caption.",{}))

    def test_delivery_reference_for_an_observed_edit(self):
        from campaign.gemini import Answer,json_schema
        from campaign.reference_domains import explanation_schema
        schema=json_schema(Answer)
        payload=dict(context=dict(ads=[],delivery_report=[dict(delivery_id="flight",ad_id="client")]),
                     selected=[],media=[dict(delivery="flight",segment="segment")],
                     verified={"flight":"delivery","segment":"time","unseen":"not inspected"})
        explanation_schema(schema,payload)
        item=schema["properties"]["recommendations"]["items"]["properties"]
        self.assertEqual(item["source_id"]["enum"],["flight","segment"])
        self.assertEqual(item["ad_variant_id"]["enum"],["client"])

    def test_all_development_domains_round_trip_sdk(self):
        from google.genai import models
        from types import SimpleNamespace
        from evaluation.sample import RESERVED
        import json
        count=0
        for cid,req in self.cases.items():
            if cid in RESERVED: continue
            data=self.store.load(req)
            tr={"request":req.model_dump(mode="json")}
            packet,_,_,_,_=self.provider.prepare_request("contract",INTERPRET,contract_payload(tr["request"],data),Contract,tr)
            body=models._GenerateContentParameters_to_mldev(SimpleNamespace(vertexai=False,enterprise=False),packet)
            payload=json.loads(body["contents"][0]["parts"][0]["text"])
            ids=set()
            for name in ("delivery_report","peer_deliveries"):
                table=payload[name]
                if table:
                    pos=table["columns"].index("delivery_id")
                    ids.update(row[pos] for row in table["rows"])
            flights=data["delivery_report"]+data["peer_deliveries"]
            self.assertEqual(ids,{f["delivery_id"] for f in flights})
            content={r["ad_id"] for r in data["ads"] if r["media_path"]}
            props=body["generationConfig"]["responseJsonSchema"]["properties"]
            self.assertEqual(set(props["inspect"]["items"].get("enum",[])),
                             {r["delivery_id"] for r in flights if r["ad_id"] in content})
            count+=1
        self.assertEqual(count,28)
        self.assertEqual(self.db.stats()["validation_attempts"],0)
