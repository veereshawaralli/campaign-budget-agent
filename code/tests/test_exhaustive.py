"""Independent exhaustive truth tables, no production math in the reference calculations."""
from fractions import Fraction as F
import unittest
import random
from itertools import product
from evaluation.oracle import linear,discrete,packages
from campaign.terms import basic_contract
from campaign.provider import validate_terms
from campaign.agent import decide
from test_engine import fixture,plan,DAY
from campaign.terms import Contract,Partial,Slot,Cap,VisualRule


class Enumeration(unittest.TestCase):
    def test_integer_gap(self):
        self.assertEqual(linear(dict(a=1,b=1,c=1),[(set(pair),1) for pair in ("ab","bc","ac")]),1)

    def test_crossing_constraints(self):
        rng=random.Random(878)
        for _ in range(65):
            rates={a:F(rng.randint(-4,12),rng.randint(1,9)) for a in "abcd"}
            limits=[(set(s),rng.randint(1,7)) for s in ("abcd","ab","bc","cd","ac")]
            brute=max(sum(rates[a]*x for a,x in zip("abcd",xs)) for xs in product(range(8),repeat=4)
                      if all(sum(x for a,x in zip("abcd",xs) if a in members)<=cap for members,cap in limits))
            self.assertEqual(linear(rates,limits),brute)

    def test_indivisible_exclusion(self):
        opts=dict(A=[("x",4,7,2,20)],B=[("y",5,8,0,10)],C=[("z",4,6,0,10)])
        plans=discrete(opts,[(set("xyz"),10)],"<=",10,exclusive=[{"A","B"}])
        self.assertEqual(max(plans.values()),14)
        self.assertNotIn((("x",4),("y",5)),plans)

    def test_combined_and_local(self):
        a,b=("E","alpha"),("W","beta")
        units=dict(A=[(a,5,70,3,20)],B=[(b,5,32,1,20)])
        self.assertEqual(max(discrete(units,[({a,b},10)],"<=",10,12).values()),32)
        self.assertEqual(max(discrete(units,[({a,b},10)],"<=",10).values()),102)

    def test_discrete_ties(self):
        choices=discrete(dict(A=[("x",21,4,1,2)],B=[("y",21,4,2,3)]),[(set("xy"),21)],">=",50)
        self.assertEqual(sum(x==4 for x in choices.values()),2)

    def test_package_reconstruction(self):
        q=("Three fixed booking options. Early: spend $40 on x in East for 7 qualifying orders from 15 installs with 2 expected returns. "
           "Late: spend $30 on y in West for 4 qualifying orders from 9 installs with 1 expected return. "
           "Bundle: spend $28 on East x for 6 qualifying orders and $22 on West y for 3. "
           "The bundle projects 1 return from 10 East installs and 1 from 12 West installs.")
        ids=[("1","x"),("2","y")]
        groups=packages(q,ids,{"1":{"region":"East"},"2":{"region":"West"}},dict.fromkeys(ids))
        self.assertEqual(groups["bundle"],[(ids[0],2800,6,1,10),(ids[1],2200,3,1,12)])

    def test_exhaustive_three_objectives(self):
        rng=random.Random(9384)
        for obj in ["cost_per_outcome","net_value","max_confirmed_outcomes"]:
            for _ in range(20):
                q,d=fixture()
                q.objective=obj
                q.budget_usd=.10
                amounts=[rng.randint(1,8) for _ in "abc"]
                for r,n in zip(d["ad_limits"],amounts):
                    r["max_spend_usd"]=n/100
                d["secondary_reports"][0]["numerator"]=2
                q.outcome_value_usd=rng.randint(3,8)
                term=Contract(shared=[Cap(ads=list(v),amount=.05,source_id="fiction",quote="cap") for v in ("ab","bc")])
                chosen=plan(q,d,term)[0]
                def score(xs):
                    weights=[F(10,i*100) for i in (40,50,60)]
                    if obj=="net_value":
                        weights=[x*int(q.outcome_value_usd*100)-1 for x in weights]
                    return sum(a*b for a,b in zip(xs,weights))
                brute=max(score((a,b,c)) for a,b,c in product(*(range(n+1) for n in amounts)) if a+b<=5 and b+c<=5)
                self.assertEqual(score([chosen.get(("s",i),0) for i in "abc"]),brute)


class Edge(unittest.TestCase):
    def setUp(self):
        self.q,self.d=fixture()

    def test_mandatory_signed_guard(self):
        self.q.question="Use the latest signed seven-day reconciliation."
        for r in self.d["outcome_reports"]:
            r["measurement_definition"]="Signed seven-day reconciliation."
        self.d["secondary_reports"][1].update(measurement_definition="Unsigned projection.")
        self.assertNotIn(("s","b"),plan(self.q,self.d)[0])

    def test_ambiguous_pending_attribution(self):
        self.q.question="The audit handoff records 0 misroutes among the 18 adjudicated. Require worst-case approval."
        self.d["secondary_reports"][2].update(numerator=None,settles_on="2026-05-15")
        terms=Contract(partial=[Partial(delivery="b",source_id="fiction",quote=self.q.question,failures=0,unresolved=2,total=20)])
        with self.assertRaises(ValueError):
            validate_terms(self.q,self.d,terms)

    def test_mandatory_card_unsigned(self):
        term=VisualRule(delivery="b",source_id="limb",quote="signed",cue="no logo",required=True,card=2)
        with self.assertRaises(ValueError):
            validate_terms(self.q,self.d,Contract(visual=[term]))

    def test_multiple_dated_prices(self):
        self.q.question=("The signed contribution terms published and effective on 2026-05-01 are $6 for ad_b. "
                         "The signed contribution terms published and effective on 2026-06-01 are $9 for ad_b.")
        self.assertEqual([p.contribution for p in basic_contract(self.q,self.d).prices],[6])

    def test_provisional_does_not_release(self):
        self.d["ad_limits"][1].update(reason="Provisional clearance pending approval.")
        self.assertNotIn(("s","b"),plan(self.q,self.d)[0])

    def test_signature_word_assigned(self):
        from campaign.evidence import snapshot
        self.assertIsNone(snapshot([dict(self.d["outcome_reports"][0],measurement_definition="Assigned audience")],DAY,set(),True))

    def test_setup_cannot_be_omitted(self):
        self.q.question="Test $10 per arm. Setup is $7."
        self.assertEqual(basic_contract(self.q,self.d).slots[0].setup,7)

    def test_partial_never_overwrites_confirmed(self):
        rule=Partial(delivery="b",source_id="fiction",quote="diagnostic",failures=0,unresolved=1,total=20)
        with self.assertRaises(ValueError):
            plan(self.q,self.d,Contract(partial=[rule]))

    def test_partial_approval_flip(self):
        row=self.d["secondary_reports"][1]
        row.update(numerator=None,settles_on="2026-05-12")
        rule=Partial(delivery="b",source_id="fiction",quote="diagnostic",failures=1,unresolved=1,total=20)
        self.assertIn(("s","b"),plan(self.q,self.d,Contract(partial=[rule]))[0])
        rule.unresolved=2
        self.assertNotIn(("s","b"),plan(self.q,self.d,Contract(partial=[rule]))[0])
