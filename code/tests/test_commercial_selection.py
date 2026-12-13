"""Offline commercial-authority regressions. No inference and no production ledger."""
from pathlib import Path
from tempfile import TemporaryDirectory
import json
import unittest
import gemini_pilot as a
from campaign.gemini import Gemini, Contract
from campaign.gemini_quota import Ledger
from campaign.provider import INTERPRET, contract_payload, validate_terms
from campaign.terms import basic_contract, Price
from pilot import inputs


class Commercial(unittest.TestCase):
    def setUp(self):
        tmp=TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db=Ledger(Path(tmp.name)/"mock.sqlite",a.read(a.CONFIG))
        self.addCleanup(self.db.close)
        self.client=Gemini(self.db,None,selective=True,cache_only=True)
        self.q,self.d=inputs("synthetic_margin")
        self.q.question="Compare the placements."
        for row in self.d["ad_limits"]:
            row["reason"]="Signed placement approval."

    def packet(self):
        tr={"request":self.q.model_dump(mode="json")}
        self.context=contract_payload(tr["request"],self.d)
        req,*_=self.client.prepare_request("contract",INTERPRET,self.context,Contract,tr)
        return req["config"].response_json_schema["properties"]

    def test_no_price_authority_for_request_budget_or_peer(self):
        db=a.Store(a.DATA)
        self.addCleanup(db.close)
        self.q=next(x for x in a.requests(a.DATA,True) if x.case_id=="case_33")
        self.d=db.load(self.q)
        claimed=Price(source_id=self.q.case_id,quote="$50 decision",ad=self.d["delivery_report"][0]["ad_id"],
                      contribution=50,includes_credit=False)
        with self.assertRaisesRegex(ValueError,"Not an account price"):
            validate_terms(self.q,self.d,Contract(prices=[claimed]))
        self.assertEqual(self.packet()["prices"].get("maxItems"),0)

    def test_budget_following_contribution_discussion_is_not_an_override(self):
        self.q.question="Assess net contribution. We spent $25 for ad_17."
        self.assertFalse(basic_contract(self.q,self.d).prices)

    def test_one_time_fee_before_setup_word(self):
        self.q.question="Test at $27 of media per arm plus a one-time $6 setup fee."
        self.assertEqual(basic_contract(self.q,self.d).slots[0].setup,6)

    def selected(self):
        from campaign.selection import Selections
        self.packet()
        self.pick=Selections.build(self.context)
        wire=Contract().model_dump(mode="json")
        wire.update(self.pick.scalars)
        for name,choices in self.pick.groups.items():
            if name in {"comparison_changes","reject","nonpoolable"}: continue
            for key,term in choices.items():
                row={"choice":key}
                if name=="partial":
                    row["delivery"]=term.delivery
                wire[name].append(row)
        return wire

    def resolve(self,wire):
        from campaign.gemini import safe_answer
        terms=safe_answer(json.dumps(wire),Contract,[],selection=self.pick)
        validate_terms(self.q,self.d,terms)
        return terms

    def signed(self):
        self.q,self.d=inputs("synthetic_margin")
        return self.selected()

    def test_typed_price_only_has_choice(self):
        wire=self.signed()
        self.assertEqual(set(self.packet()["prices"]["items"]["properties"]),{"choice"})
        terms=self.resolve(wire)
        self.assertEqual({(v.ad,v.scope,v.contribution,v.includes_credit) for v in terms.prices},
                         {("north","town",9,False),("south","town",4,False)})

    def test_typed_price_binds_source_and_selection(self):
        wire=self.signed()
        wire["prices"][0]["contribution"]=90
        with self.assertRaises(ValueError): self.resolve(wire)

    def test_incorrect_type_for_choice(self):
        wire=self.signed()
        for field in [None,{},42,[],True,{"choice":None},{"choice":["x"]}]:
            wire["prices"][0]=field
            with self.assertRaises(ValueError): self.resolve(wire)

    def test_duplicate_choice_rejected(self):
        wire=self.signed()
        wire["prices"][1]=wire["prices"][0]
        with self.assertRaises(ValueError): self.resolve(wire)

    def test_missing_choice_rejected(self):
        wire=self.signed()
        wire["prices"].pop()
        with self.assertRaises(ValueError): self.resolve(wire)

    def test_another_case_cannot_transfer_choice(self):
        wire=self.signed()
        self.q.case_id="different"
        self.d["case_scopes"][0]["case_id"]="different"
        self.selected()
        with self.assertRaises(ValueError): self.resolve(wire)

    def test_changed_price_or_approval_invalidates_choice(self):
        wire=self.signed()
        self.d["ad_limits"][0]["reason"]="Signed contribution is $11.50 per checkout."
        self.selected()
        with self.assertRaises(ValueError): self.resolve(wire)

    def test_order_independent_terms(self):
        wire=self.signed()
        self.d["ad_limits"].reverse()
        self.d["delivery_report"].reverse()
        self.assertEqual(wire,self.selected())
        self.resolve(wire)

    def test_ambiguous_account_and_placement_prices(self):
        self.account()
        self.d["ad_limits"][0]["reason"]="Signed contribution is $7.50 per checkout."
        with self.assertRaises(ValueError): self.packet()

    def account(self):
        for table in ("ads","delivery_report","ad_limits"):
            self.d[table][0]["ad_id"]="ad_22"
        self.q.question="Signed contribution terms published and effective on 2026-07-01 are $6 for ad_22."

    def test_signed_account_date_and_credit_binding(self):
        self.account()
        self.q.question+=(" These amounts already reflect offer credits. "
                          "Signed contribution terms published and effective on 2026-09-01 are $9 for ad_22.")
        term,=self.resolve(self.selected()).prices
        self.assertEqual((term.scope,term.contribution,term.includes_credit),(None,6,True))

    def test_duplicate_effective_date_rejected(self):
        self.account()
        self.q.question+=" "+self.q.question.replace("$6","$8")
        with self.assertRaises(ValueError): self.packet()

    def test_reject_unsigned_unpriced_promotional_and_historical_sources(self):
        self.account()
        for q in ("Customer incentive of $12 for ad_22.","Signed regional cap $50 for ad_22.",
                  "Peer advertises $45 for ad_22.","Campaign budget $60 for ad_22.",
                  "Cost per acquisition was $21 for ad_22.","Signed production fee $77 for ad_22.",
                  "Signed placement approval up to $60 for ad_22.","Historical contribution $7 for ad_22.",
                  "Unsigned contribution terms are $4 for ad_22.","Signed competitor contribution is $8 for ad_22.",
                  "Measure contribution. Test media is $10 per arm plus a one-time $3 setup fee."):
            with self.subTest(q=q):
                self.q.question=q
                self.assertEqual(self.packet()["prices"]["maxItems"],0)

    def test_credit_or_scope_cannot_be_reassigned(self):
        term=self.resolve(self.signed())
        for patch in ({"includes_credit":True},{"scope":"other"},{"contribution":6.5},{"ad":"south"}):
            t=term.model_copy(deep=True)
            t.prices[0]=t.prices[0].model_copy(update=patch)
            with self.assertRaises(ValueError): validate_terms(self.q,self.d,t)

    def test_inactive_approvals(self):
        for marker in ("Not approved","Revoked","Provisional","Unsigned","Expired","Draft","Withdrawn"):
            self.d["ad_limits"][0]["reason"]=marker+" signed contribution is $17 per order."
            self.assertEqual(self.packet()["prices"]["maxItems"],0)

    def test_future_and_superseded_approvals(self):
        self.d["ad_limits"].extend([dict(self.d["ad_limits"][0],limit_id=day,effective_on=day,
            reason="Signed contribution is $9 per unit.") for day in ("2026-08-11","2026-09-01")])
        self.assertEqual(self.packet()["prices"]["maxItems"],0)

    def test_malformed_signed_value(self):
        for amount in ("3.141","1,234.56","5.00 or contribution is $2.00"):
            self.d["ad_limits"][0]["reason"]=f"Signed contribution is \u0024{amount} per order."
            with self.assertRaises(ValueError): self.packet()

    def test_contradictory_credit_authority(self):
        self.d["ad_limits"][0]["reason"]="Signed contribution is $4 after credits and before credits."
        with self.assertRaises(ValueError): self.packet()

    def test_assignment_and_spend_not_shared_budget(self):
        self.q,self.d=inputs("synthetic_routing")
        properties=self.packet()
        for name in ("shared","slots","prices","packages","audits"):
            self.assertEqual(properties[name]["maxItems"],0)

    def test_contradictory_partial_cohort(self):
        self.q,self.d=inputs("synthetic_routing")
        self.q.question=self.q.question.replace("2 unresolved","3 unresolved")
        with self.assertRaises(ValueError): self.packet()

    def test_typed_cohort_denominator(self):
        self.q,self.d=inputs("synthetic_routing")
        wire=self.selected()
        p,=self.resolve(wire).partial
        self.assertEqual((p.failures,p.unresolved,p.total),(1,2,100))
        wire["partial"][0]["delivery"]="flight0"
        with self.assertRaises(ValueError): self.resolve(wire)

    def test_numerical_constraints_are_not_model_generated(self):
        self.q.question+=" Require at least 5 confirmed outcomes."
        wire=self.selected()
        self.assertEqual(self.resolve(wire).minimum,5)
        for value in (True,1,6,None,"5"):
            wire["minimum"]=value
            with self.assertRaises(ValueError): self.resolve(wire)

    def test_shared_cap_cutoff_membership(self):
        self.q.question=("The shared cap covers north and south together. "
                         "The shared cap published and effective on 2026-07-01 was $20. "
                         "The shared cap published and effective on 2026-09-01 is $50.")
        cap,=self.resolve(self.selected()).shared
        self.assertEqual((cap.ads,cap.amount),(["north","south"],20))

    def test_wrong_arm_price_cannot_be_supplied(self):
        self.q.question="The test requires $12 per arm plus a one-time $4 setup fee."
        terms=self.resolve(self.selected())
        terms.slots[0].setup=0
        with self.assertRaises(ValueError): validate_terms(self.q,self.d,terms)

    def test_media_and_fee_are_not_contributions(self):
        from campaign.comparisons import feasibility
        self.q.question="The test requires $12 per arm plus a one-time $4 setup fee."
        terms=self.resolve(self.selected())
        self.assertEqual(terms.prices,[])
        v=feasibility(terms.slots[0],2799,3000)
        self.assertEqual(v["estimated_cost_usd"],28)
        self.assertFalse(v["fits_budget"])

    def test_slot_calendar_binds_setup_delay_and_capacity(self):
        from campaign.comparisons import feasibility
        self.q.question="Deliver the result by August 16."
        self.d["ad_limits"][0]["reason"]=("Signed test slot begins 2026-08-13. Media is $12 per arm. "
             "Setup is $5. Each arm must book 13 unique people, with 12 available per arm "
             "and 8 assigned per arm per day. Allow two days after delivery.")
        slot,=self.resolve(self.selected()).slots
        self.assertEqual((slot.setup,slot.daily,slot.required,slot.available,slot.review_days),(5,8,13,12,2))
        result=feasibility(slot,3000,3000)
        self.assertFalse(result["fits_deadline"])
        self.assertFalse(result["feasible"])

    def test_multiple_alternative_slots(self):
        self.q.question="Confirm by August 20."
        self.d["ad_limits"][0]["reason"]=("Both slots are mutually exclusive. Start August 14 and allow two more days after delivery. "
              "Basic costs $12 total, needs 8 assigned users per arm, has 9 available per arm, and delivers 5 per arm per day. "
              "Priority costs $22 total, needs 16 per arm, can deliver 16 per arm per day, and has 17 approved unique users per arm.")
        values=self.resolve(self.selected()).slots
        self.assertEqual([(v.total_media,v.available,v.required,v.daily) for v in values],[(12,9,8,5),(22,17,16,16)])

    def test_test_price_conflict(self):
        for q in ("Test for $12 per arm and $16 per arm.","Use $12 per arm plus $14 total for both arms.",
                  "Test for $10 per arm. Setup is $4. Setup is $5."):
            self.q.question=q
            with self.assertRaises(ValueError): self.packet()

    def test_commercial_diagnostics_are_sanitized(self):
        from campaign.gemini_validation import diagnostic
        wire=self.signed()
        wire["prices"][0]["choice"]="PRIVATE_MARKER"
        with self.assertRaises(ValueError) as error: self.resolve(wire)
        detail=diagnostic(error.exception,Contract)
        self.assertEqual(detail["path"],["prices",0])
        self.assertEqual(detail["issue"],"unbound_selection")
        self.assertNotIn("PRIVATE",str(detail))

    def test_resolved_selector_cache_round_trip_mock_transport(self):
        from unittest.mock import Mock
        from types import SimpleNamespace as NS
        from test_gemini_recovery import response
        wire=self.signed()
        send=Mock(return_value=response(json.dumps(wire)))
        provider=Gemini(self.db,NS(models=NS(generate_content=send)),selective=True)
        def interpret(p):
            return p.interpret(self.q,self.d,None,dict(request=self.q.model_dump(mode="json"),review=[],usage=[]))
        terms,_=interpret(provider)
        self.assertEqual(interpret(self.client)[0],terms)
        self.assertEqual(send.call_count,1)
        saved,=self.db.events()
        self.assertEqual(json.loads(self.db.cached(saved["request_hash"])[0]),wire)

    def test_no_unrequested_package_or_threshold(self):
        wire=self.selected()
        for name,value in (("local_ceiling",10),("zero_only_ad","north"),("mode","packages")):
            with self.assertRaises(ValueError): self.resolve(dict(wire,**{name:value}))

    def test_comparison_choice_preserves_exact_evidence(self):
        self.q,self.d=inputs("synthetic_routing")
        wire=self.selected()
        self.assertFalse(self.resolve(wire).comparison_changes)
        key,term=next((k,v) for k,v in self.pick.groups["comparison_changes"].items() if "CTA" in v.quote)
        wire["comparison_changes"]=[dict(choice=key,source_id=term.source_id)]
        self.assertEqual(self.resolve(wire).comparison_changes,[term])

    def test_cannot_swap_assignment_evidence(self):
        self.q,self.d=inputs("synthetic_routing")
        self.d["ab_tests"][0]["assignment_method"]="Repeat exposures with overlapping cohorts."
        wire=self.selected()
        key=next(iter(self.pick.groups["nonpoolable"]))
        wire["nonpoolable"]=[dict(choice=key,source_id="other")]
        with self.assertRaises(ValueError): self.resolve(wire)

    def test_no_authority_to_discard_signed_outcome(self):
        self.assertEqual(self.packet()["reject"]["maxItems"],0)
        self.d["outcome_reports"][0]["measurement_definition"]="Operational dashboard."
        wire=self.selected()
        key,term=next(iter(self.pick.groups["reject"].items()))
        wire["reject"]=[dict(choice=key,source_id=term.source_id)]
        self.assertEqual(self.resolve(wire).reject,[term])

    def test_zero_tolerance_audit(self):
        self.q.question="Require zero live-mode misroutes in a separate audit."
        self.d["secondary_reports"].append(dict(self.d["secondary_reports"][0],
            metric="live_mode_misrouting_rate",report_id="additional"))
        rule,=self.resolve(self.selected()).audits
        self.assertEqual((rule.operator,rule.limit),("<=",0))

    def test_mandatory_experiment_condition(self):
        self.account()
        self.q.question="Propose a follow-up test for ad_22 only if the cohort has a settled count of zero."
        wire=self.selected()
        self.assertEqual(self.resolve(wire).zero_only_ad,"ad_22")
        with self.assertRaises(ValueError): self.resolve(dict(wire,zero_only_ad=None))

    def test_projected_bundle_resolves_joint_and_local_constraints(self):
        self.q.objective="max_confirmed_outcomes"
        self.q.question=("Signed plan has three fixed booking options. North option: spend $15 on ad_1 in A for 10 sales "
             "from 20 activations with 2 expected returns. South option: spend $12 on ad_2 in B for 8 sales "
             "from 9 activations with 0 expected returns. Joint bundle: spend $10 on A ad_1 for 9 sales and $11 on B ad_2 "
             "for 7. The bundle projects 1 return from 10 A activations and 0 from 8 B activations. "
             "The bundle overlaps both standalone buys. Combined projected returns. There is a 14% return cap in every funded market.")
        self.d["case_scopes"]=[dict(self.d["case_scopes"][0],scope_id=i,region=i) for i in "AB"]
        for i,region in enumerate("AB"):
            for table in ("ads","delivery_report","ad_limits"):
                row=self.d[table][i]
                row["ad_id"]=f"ad_{i+1}"
                if table!="ads": row["scope_id"]=region
        terms=self.resolve(self.selected())
        self.assertEqual(terms.local_ceiling,14)
        self.assertEqual(terms.packages[-1].excludes,["North option","South option"])
        self.assertEqual([p.denominator for p in terms.packages[-1].parts],[10,8])
        self.q.question=self.q.question.replace("from 8 B","from 8 C")
        with self.assertRaises(ValueError): self.selected()

    def test_credit_treatment_must_have_specific_evidence(self):
        self.account()
        self.q.question+=" These amounts already reflect fulfillment costs."
        self.assertFalse(self.resolve(self.selected()).prices[0].includes_credit)

    def test_negative_authority_not_inferred_from_sibling_clause(self):
        self.account()
        self.q.question="Signed budget approval, no contribution is approved. Spend $20 for ad_22."
        self.assertEqual(self.packet()["prices"]["maxItems"],0)

    def test_disallow_wrong_account_basis(self):
        self.account()
        self.q.question="Signed contribution is $20 for ad_22 per click."
        with self.assertRaises(ValueError): self.packet()

    def test_fee_cannot_be_marked_as_unit_contribution(self):
        self.d["ad_limits"][0]["reason"]="Signed production contribution is $8 per order."
        with self.assertRaises(ValueError): self.packet()

    def test_prevent_prior_slot_cost_as_future_price(self):
        self.q.question="We spent $15 per arm last week. What would be a fair experiment?"
        with self.assertRaises(ValueError): self.packet()

    def test_no_unverified_production_cost_added_to_test_price(self):
        self.q.question="The media is $8 per arm plus a $9 production fee."
        with self.assertRaises(ValueError): self.packet()

    def test_placement_amount_cannot_come_from_other_ad(self):
        self.account()
        self.d["ad_limits"][1]["reason"]="Signed contribution is $7 for ad_22."
        with self.assertRaises(ValueError): self.packet()

    def test_future_published_authority_with_earlier_effective_date(self):
        self.account()
        self.q.question="Signed contribution terms published on 2026-09-22 effective on 2026-01-05 are $10 for ad_22."
        self.assertEqual(self.packet()["prices"]["maxItems"],0)

    def test_explicit_testable_sentence_requires_intervention(self):
        self.q.question="Write a testable sentence about finishing the form and specify the result for switching the copy."
        tr={"review":[],"commercial_selection":"evidence_choices_v1"}
        terms=self.client.prepare_contract(self.q,self.d,Contract(),tr)
        self.assertTrue(terms.propose and terms.creative)
        self.assertTrue(tr["review"])

    def test_conditional_copy_must_not_be_forced(self):
        self.q.question="Write a testable sentence only if registrations settle at zero."
        tr={"review":[],"commercial_selection":"evidence_choices_v1"}
        terms=self.client.prepare_contract(self.q,self.d,Contract(),tr)
        self.assertFalse(terms.propose or terms.creative)

    def test_explicit_intervention_schema_requires_pair(self):
        from campaign.gemini import Answer
        from campaign.provider import EXPLAIN
        q="Write a testable sentence about finishing the form."
        payload=dict(request={"question":q},contract={"propose":True,"creative":True},
                     context=dict(ads=[dict(ad_id="north",ad_copy="Finish the form.",ad_source="campaign")],
                                  delivery_report=[]),selected=[dict(ad="north",scope="town")],
                     media=[],verified={"north":"copy"})
        packet,*_=self.client.prepare_request("explanation",EXPLAIN,payload,Answer,{"request":{"case_id":"fixture"}})
        props=packet["config"].response_json_schema["properties"]
        self.assertEqual(props["recommendations"]["minItems"],1)
        self.assertEqual(props["proposals"]["minItems"],1)

    def test_peer_intervention_requires_observed_eligible_copy(self):
        from campaign.gemini import Answer
        from campaign.provider import EXPLAIN
        q="Read the actual peer creative. Propose a delivery-message test."
        payload=dict(request={"question":q},contract={"propose":True,"creative":True},
             context=dict(ads=[dict(ad_id="client",ad_copy="Your delivery options.",ad_source="campaign"),
                               dict(ad_id="other",ad_copy="Similar caption.",ad_source="peer"),
                               dict(ad_id="peer",ad_copy="Promotional delivery.",ad_source="peer")],
                          delivery_report=[],peer_deliveries=[dict(ad_id="peer",delivery_id="sample")]),
             selected=[dict(ad="client",scope="town")],media=[dict(delivery="sample")],
             verified={"client":"copy","peer":"copy","other":"copy"})
        args=("explanation",EXPLAIN,payload,Answer,{"request":{"case_id":"fixture"}})
        packet,*_=self.client.prepare_request(*args)
        item=packet["config"].response_json_schema["properties"]["recommendations"]["items"]["properties"]
        self.assertEqual(item["source_id"]["enum"],["peer"])
        self.assertEqual(item["ad_variant_id"]["enum"],["client"])
        payload["media"]=[]
        with self.assertRaises(ValueError): self.client.prepare_request(*args)

    def test_opening_test_with_zero_new_spend(self):
        from campaign.gemini import Answer
        from campaign.provider import EXPLAIN
        q="Recommend a new opening for a future test."
        payload=dict(request={"question":q},contract={"propose":True,"creative":True},
             context=dict(ads=[dict(ad_id="client",ad_copy="Video.",ad_source="campaign")],
                          delivery_report=[dict(ad_id="client",delivery_id="flight")]),
             selected=[],media=[dict(delivery="flight",segment="segment")],
             verified={"client":"copy","segment":"bound","flight":"delivery"})
        packet,*_=self.client.prepare_request("explanation",EXPLAIN,payload,Answer,{"request":{"case_id":"fixture"}})
        item=packet["config"].response_json_schema["properties"]["recommendations"]["items"]["properties"]
        self.assertEqual(item["source_id"]["enum"],["segment"])
        self.assertEqual(item["ad_variant_id"]["enum"],["client"])

    def test_duplicate_matching_prices_stop_before_optimization(self):
        from campaign.evidence import candidates
        terms=self.resolve(self.signed())
        terms.prices.append(terms.prices[0].model_copy(update={"scope":None}))
        with self.assertRaisesRegex(ValueError,"Conflicting prices"):
            candidates(self.q,self.d,terms,set(),{})

    def test_unambiguously_disjoint_assignment_cannot_exclude_arm(self):
        self.q,self.d=inputs("synthetic_routing")
        schema=self.packet()
        for field in ("nonpoolable","reject"):
            self.assertEqual(schema[field]["maxItems"],0)

    def test_conflicting_rollout_day_and_price_day(self):
        self.d["ad_limits"][0]["reason"]="Signed contribution is $12 per order effective on 2028-01-01."
        with self.assertRaises(ValueError): self.packet()

    def test_missing_setup_with_known_required_fee_is_not_free(self):
        self.q.question="The test requires $27 per arm plus a setup fee to be confirmed."
        with self.assertRaises(ValueError): self.packet()

    def test_ambiguous_unsigned_margin_needs_review(self):
        self.account()
        self.q.question="Signed contribution terms are $6 for ad_22 and $9 for an unspecified regional option."
        with self.assertRaises(ValueError): self.packet()
