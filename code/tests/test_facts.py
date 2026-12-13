from pathlib import Path
import unittest
from campaign.facts import facts,render
from campaign.provider import contract_payload
from campaign.agent import decide
from pilot import Lab,inputs
from campaign.billing import price
from decimal import Decimal


class AuthoredQuantities(unittest.TestCase):
    def setUp(self):
        req,data=inputs("synthetic_margin")
        plan,t=decide(Lab(Path("dataset")),req)
        self.lookup=facts(t,{("town","north"):6000},1000)
        self.payload=contract_payload(t["request"],data)

    def test_scoped_amount(self):
        self.assertEqual(render("[[town/north/allocation]]",self.lookup),"book north in town for USD 60")

    def test_unfunded(self):
        with self.assertRaises(ValueError):
            render("[[town/south/allocation]]",self.lookup)

    def test_raw_amount_reuse(self):
        with self.assertRaises(ValueError):
            render("Book north at USD 50",self.lookup)

    def test_bad_template(self):
        with self.assertRaises(ValueError):
            render("[[town/north/volume]",self.lookup)

    def test_preserve_all_columns(self):
        _,source=inputs("synthetic_margin")
        for key,table in self.payload.items():
            if type(table)==dict and "rows" in table:
                self.assertEqual([dict(zip(table["columns"],row)) for row in table["rows"]],source[key])

    def test_cached_tokens(self):
        self.assertEqual(price({"input":1,"output":2,"cached":.1},100,10,20),Decimal(".000102"))

    def test_unsupported_usage(self):
        with self.assertRaises(ValueError):
            price({"input":1,"output":2},3,5,4)
