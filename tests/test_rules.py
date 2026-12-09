"""Unit tests for the deterministic parts: they are what we trust instead of the model.

    python -m unittest discover -s tests -v
"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from intake.extract import build_candidate  # noqa: E402
from intake.normalize import parse_amount, parse_date, rate_to_tax_code  # noqa: E402
from intake.partners import match_partner  # noqa: E402
from intake.pipeline import preview_api_checks  # noqa: E402
from intake.validate import (  # noqa: E402
    check_addressee, check_bank, check_arithmetic, check_handwriting, check_partner, check_second_opinion, check_tax_rules,
    check_text_layer,
)

MASTER = [
    {"partner_code": "P-1001", "name": "株式会社山田製作所", "aliases": ["ヤマダ製作所", "山田製作所"],
     "registration_no": "T1010001000101"},
    {"partner_code": "P-1002", "name": "有限会社佐藤商店", "aliases": ["佐藤商店"],
     "registration_no": "T2020002000202"},
]


def transcription(**over):
    base = {
        "is_invoice": True, "supplier_name": "株式会社山田製作所",
        "supplier_registration_no": "T1010001000101", "invoice_number": "YM-1",
        "issue_date_printed": "2026年1月7日", "due_date_printed": "2026年2月28日",
        "header_total_printed": "334,400", "subtotal_printed": "304,000", "total_printed": "334,400",
        "tax_lines": [{"rate_printed": "10%", "taxable_base_printed": "304,000", "tax_printed": "30,400"}],
        "lines": [
            {"description": "A", "quantity_printed": "120", "unit": "個", "unit_price_printed": "1,250",
             "tax_rate_printed": None, "amount_printed": "150,000"},
            {"description": "B", "quantity_printed": "40", "unit": "個", "unit_price_printed": "3,400",
             "tax_rate_printed": None, "amount_printed": "136,000"},
            {"description": "C", "quantity_printed": None, "unit": "式", "unit_price_printed": None,
             "tax_rate_printed": None, "amount_printed": "18,000"},
        ],
        "handwritten_marks": [], "unreadable_fields": [],
    }
    base.update(over)
    return base


def codes(issues, severity="REVIEW"):
    return {i.code for i in issues if i.severity == severity}


class NormalizeTests(unittest.TestCase):
    def test_dates(self):
        self.assertEqual(parse_date("2026年1月7日"), "2026-01-07")
        self.assertEqual(parse_date("2026/01/18"), "2026-01-18")
        self.assertEqual(parse_date("令和8年2月5日"), "2026-02-05")
        self.assertEqual(parse_date("令和元年5月1日"), "2019-05-01")
        self.assertEqual(parse_date("R8.3.31"), "2026-03-31")
        self.assertEqual(parse_date("２０２６年２月２８日"), "2026-02-28")  # full-width digits
        self.assertIsNone(parse_date("2026年2月30日"))  # not a real date
        self.assertIsNone(parse_date("3/15"))  # no year: never guess

    def test_amounts(self):
        self.assertEqual(parse_amount("¥240,900"), 240900)
        self.assertEqual(parse_amount("△30,000"), -30000)
        self.assertEqual(parse_amount("▲ 1,000"), -1000)
        self.assertEqual(parse_amount("１２，０００"), 12000)
        self.assertIsNone(parse_amount("12.5"))  # JPY has no decimals
        self.assertIsNone(parse_amount(None))
        self.assertIsNone(parse_amount(""))
        # review findings: these used to become wrong numbers silently
        self.assertEqual(parse_amount("¥184,800-"), 184800)  # trailing '-' is not a minus
        self.assertIsNone(parse_amount("184,800円(税込)"))
        self.assertIsNone(parse_amount("¥184,800 (うち消費税16,800)"))
        self.assertIsNone(parse_amount("1,250 x 2"))
        self.assertIsNone(parse_amount("1.000"))

    def test_tax_codes(self):
        self.assertEqual(rate_to_tax_code("10%"), "T10")
        self.assertEqual(rate_to_tax_code("８％"), "T08")
        self.assertEqual(rate_to_tax_code("0.08"), "T08")
        self.assertIsNone(rate_to_tax_code("5%"))
        self.assertEqual(rate_to_tax_code("8%(軽減)"), "T08")
        self.assertEqual(rate_to_tax_code("軽減8%"), "T08")
        self.assertEqual(rate_to_tax_code("8%※"), "T08")


class PartnerTests(unittest.TestCase):
    def test_reg_no_and_alias_agree(self):
        m = match_partner(MASTER, "ヤマダ製作所", "T1010001000101")
        self.assertEqual((m.partner_code, m.method), ("P-1001", "reg_no+name"))
        self.assertEqual(check_partner(m), [])

    def test_unknown_supplier_goes_to_review(self):
        m = match_partner(MASTER, "新星ロジスティクス株式会社", "T9090009000909")
        self.assertIsNone(m.partner_code)
        self.assertIn("PARTNER_NOT_IN_MASTER", codes(check_partner(m)))

    def test_name_and_reg_no_point_to_different_partners(self):
        m = match_partner(MASTER, "佐藤商店", "T1010001000101")
        self.assertEqual(m.method, "conflict")
        self.assertIsNone(m.partner_code)

    def test_name_only_is_not_enough(self):
        m = match_partner(MASTER, "山田製作所", None)
        self.assertEqual(m.method, "name_only")
        self.assertIn("PARTNER_WEAK_MATCH", codes(check_partner(m)))


class ArithmeticAndTaxTests(unittest.TestCase):
    def test_clean_invoice_passes(self):
        c = build_candidate(transcription())
        self.assertEqual(codes(check_arithmetic(c)) | codes(check_tax_rules(c)), set())

    def test_printed_total_that_does_not_add_up(self):
        # invoice_09: 134,088 + 13,408 = 147,496 but 合計 says 147,497
        t = transcription(
            subtotal_printed="134,088", total_printed="147,497", header_total_printed="147,497",
            tax_lines=[{"rate_printed": "10%", "taxable_base_printed": "134,088", "tax_printed": "13,408"}],
            lines=[{"description": "シャフト加工", "quantity_printed": "37", "unit": "個",
                    "unit_price_printed": "2,733", "tax_rate_printed": None, "amount_printed": "101,121"},
                   {"description": "熱処理", "quantity_printed": "37", "unit": "個",
                    "unit_price_printed": "891", "tax_rate_printed": None, "amount_printed": "32,967"}])
        self.assertIn("TOTAL_MISMATCH", codes(check_arithmetic(build_candidate(t))))

    def test_supplier_rounding_differs_from_api_rule(self):
        # floor(134,088 * 10%) = 13,408; a supplier that rounds up prints 13,409
        t = transcription(
            subtotal_printed="134,088", total_printed="147,497",
            tax_lines=[{"rate_printed": "10%", "taxable_base_printed": "134,088", "tax_printed": "13,409"}],
            lines=[{"description": "x", "quantity_printed": None, "unit": "式", "unit_price_printed": None,
                    "tax_rate_printed": None, "amount_printed": "134,088"}])
        self.assertIn("TAX_ROUNDING", codes(check_tax_rules(build_candidate(t))))

    def test_mixed_rates_per_code_rounding(self):
        # invoice_03: 8% on 75,840 = 6,067.2 -> 6,067 ; 10% on 39,500 = 3,950
        t = transcription(
            subtotal_printed="115,340", total_printed="125,357", header_total_printed="125,357",
            tax_lines=[{"rate_printed": "10%", "taxable_base_printed": "39,500", "tax_printed": "3,950"},
                       {"rate_printed": "8%", "taxable_base_printed": "75,840", "tax_printed": "6,067"}],
            lines=[{"description": "豆", "quantity_printed": "24", "unit": "袋", "unit_price_printed": "2,800",
                    "tax_rate_printed": "8%", "amount_printed": "67,200"},
                   {"description": "紙コップ", "quantity_printed": "30", "unit": "箱", "unit_price_printed": "1,200",
                    "tax_rate_printed": "10%", "amount_printed": "36,000"},
                   {"description": "水", "quantity_printed": "48", "unit": "本", "unit_price_printed": "180",
                    "tax_rate_printed": "8%", "amount_printed": "8,640"},
                   {"description": "配送", "quantity_printed": None, "unit": "式", "unit_price_printed": None,
                    "tax_rate_printed": "10%", "amount_printed": "3,500"}])
        c = build_candidate(t)
        self.assertEqual(c.tax_amount, 10017)
        self.assertEqual(codes(check_arithmetic(c)) | codes(check_tax_rules(c)), set())

    def test_mixed_rates_without_line_rates_is_a_parse_problem(self):
        t = transcription(tax_lines=[
            {"rate_printed": "10%", "taxable_base_printed": "1", "tax_printed": "0"},
            {"rate_printed": "8%", "taxable_base_printed": "1", "tax_printed": "0"}])
        self.assertTrue(build_candidate(t).parse_problems)

    def test_discount_line_is_negative_and_only_informational(self):
        t = transcription(
            subtotal_printed="540,000", total_printed="594,000", header_total_printed="594,000",
            tax_lines=[{"rate_printed": "10%", "taxable_base_printed": "540,000", "tax_printed": "54,000"}],
            lines=[{"description": "改修", "quantity_printed": None, "unit": "式", "unit_price_printed": None,
                    "tax_rate_printed": None, "amount_printed": "450,000"},
                   {"description": "ライセンス", "quantity_printed": "5", "unit": "本", "unit_price_printed": "24,000",
                    "tax_rate_printed": None, "amount_printed": "120,000"},
                   {"description": "値引き", "quantity_printed": None, "unit": "式", "unit_price_printed": None,
                    "tax_rate_printed": None, "amount_printed": "△30,000"}])
        c = build_candidate(t)
        issues = check_arithmetic(c) + check_tax_rules(c)
        self.assertEqual(codes(issues), set())
        self.assertIn("NEGATIVE_LINE", codes(issues, "INFO"))

    def test_line_math_error(self):
        t = transcription()
        t["lines"][0]["amount_printed"] = "151,000"
        self.assertIn("LINE_MATH", codes(check_arithmetic(build_candidate(t))))


class HandwritingAndCrossChecks(unittest.TestCase):
    def test_receipt_stamp_does_not_block(self):
        t = transcription(handwritten_marks=[{"text": "受領 1/20 経理", "near": "御中", "kind": "receipt_stamp",
                                              "affected_field": "none", "proposed_value": None}])
        issues = check_handwriting(build_candidate(t))
        self.assertEqual(codes(issues), set())

    def test_handwritten_due_date_change_blocks(self):
        t = transcription(handwritten_marks=[{"text": "→3/15 に変更", "near": "お支払期日",
                                              "kind": "field_correction", "affected_field": "due_date",
                                              "proposed_value": "3/15"}])
        self.assertIn("HANDWRITTEN_CORRECTION", codes(check_handwriting(build_candidate(t))))

    def test_text_layer_catches_a_misread_number(self):
        c = build_candidate(transcription())
        layer = "T1010001000101 YM-1 150,000 136,000 18,000 304,000 30,400 334,400"
        self.assertEqual(codes(check_text_layer(c, layer)), set())
        c.lines[1]["amount"] = 163000
        self.assertIn("TEXT_LAYER_DISAGREES", codes(check_text_layer(c, layer)))

    def test_text_layer_needs_whole_tokens(self):
        c = build_candidate(transcription(invoice_number="YM-2026-01"))
        c.lines[2]["amount"] = 15000  # only exists as part of 150,000
        layer = "YM-2026-0107 150,000 136,000 18,000 304,000 334,400 対象304,000"
        found = {i.message.split()[0] for i in check_text_layer(c, layer)}
        self.assertIn("invoice", found)
        self.assertIn("line", found)

    def test_second_model_disagreement(self):
        a = build_candidate(transcription())
        b = build_candidate(transcription(total_printed="384,400"))
        self.assertIn("MODELS_DISAGREE", codes(check_second_opinion(a, b, "m2")))

    def test_second_model_line_order_does_not_matter(self):
        t2 = transcription()
        t2["lines"] = list(reversed(t2["lines"]))
        issues = check_second_opinion(build_candidate(transcription()), build_candidate(t2), "m2")
        self.assertEqual(codes(issues), set())

    def test_second_model_blank_field_is_not_a_conflict(self):
        issues = check_second_opinion(build_candidate(transcription()),
                                      build_candidate(transcription(issue_date_printed=None)), "m2")
        # a field only one model could read is confirmed by a person
        self.assertIn("SECOND_READ_PARTIAL", codes(issues))
        self.assertNotIn("MODELS_DISAGREE", codes(issues))

    def test_models_read_handwriting_differently(self):
        mark = lambda field: [{"text": "x", "near": "y", "kind": "field_correction",
                               "affected_field": field, "proposed_value": "z"}]
        a = build_candidate(transcription(handwritten_marks=mark("bank_account")))
        b = build_candidate(transcription(handwritten_marks=mark("due_date")))
        self.assertIn("MODELS_DISAGREE", codes(check_second_opinion(a, b, "m2")))


class AddresseeAndBankTests(unittest.TestCase):
    def test_addressee(self):
        ok = build_candidate(transcription(addressee="株式会社サンプル商事 経理部"))
        other = build_candidate(transcription(addressee="株式会社ほかの商事"))
        self.assertEqual(check_addressee(ok, "サンプル商事"), [])
        self.assertIn("NOT_ADDRESSED_TO_US", codes(check_addressee(other, "サンプル商事")))
        self.assertIn("ADDRESSEE_UNREAD", codes(check_addressee(build_candidate(transcription()), "サンプル商事")))

    def test_bank_change_blocks(self):
        c = build_candidate(transcription(bank_account_printed="架空銀行 丸の内支店 普通 7654321"))
        self.assertIn("BANK_CHANGED", codes(check_bank(c, "架空銀行 丸の内支店 普通 1234567", "invoice_01.pdf")))
        self.assertEqual(codes(check_bank(c, "架空銀行 丸の内支店 普通 7654321", "x")), set())


class ApiPreviewTests(unittest.TestCase):
    def test_preview_matches_api_rules(self):
        payload = {"partner_code": "P-1001", "issue_date": "2026-01-28", "due_date": "2026-02-20",
                   "lines": [{"amount": 134088, "tax_code": "T10"}],
                   "subtotal": 134088, "tax_amount": 13408, "total_amount": 147497}
        problems = preview_api_checks(payload, {"P-1001"})
        self.assertEqual(problems, ["total should be 147,496"])


if __name__ == "__main__":
    unittest.main()
