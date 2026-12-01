"""Меню клиента Pazanda Chick: три языка у всех названий, у каждого блюда есть фото, логотип на месте."""
import json
import unittest
from pathlib import Path

D = Path(__file__).resolve().parent.parent / "clients" / "pazanda"


class Menu(unittest.TestCase):
    def setUp(self):
        self.data = json.loads((D / "menu.json").read_text(encoding="utf-8"))

    def test_items_have_three_languages_and_photo(self):
        items = [i for c in self.data["categories"] for i in c["items"]]
        self.assertEqual(len(items), 6)
        for i in items:
            for k in ("name", "desc"):
                self.assertEqual(set(i[k]), {"ru", "uz", "en"}, i["id"])
                self.assertTrue(all(i[k].values()))
            self.assertTrue((D / "photos" / f"{i['id']}.jpg").stat().st_size > 10_000, i["id"])

    def test_preliminary_prices_set(self):
        for c in self.data["categories"]:
            for i in c["items"]:
                self.assertGreater(i["price"], 0, i["id"])

    def test_owner_prices(self):
        pr = {i["id"]: i["price"] for c in self.data["categories"] for i in c["items"]}
        self.assertEqual((pr["strips"], pr["doner"], pr["lavash"], pr["krilishka"]), (80000, 25000, 25000, 85000))

    def test_logo_and_cash_payment(self):
        self.assertTrue((D / "logo.jpg").exists())
        self.assertEqual(self.data["restaurant"]["payment_methods"], ["pay_cash", "pay_card"])


if __name__ == "__main__":
    unittest.main()
