import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from app import pdfextract as X  # noqa: E402

try:
    from tests import make_sample_pdfs as M  # noqa: E402
except Exception:   # reportlab missing
    M = None


def run(kind, inject=False):
    with tempfile.TemporaryDirectory() as d:
        p = os.path.join(d, "x.pdf")
        (M.build_scanned(p) if kind == "scanned" else M.build(p, kind, inject))
        with open(p, "rb") as fh:
            return X.extract(fh.read())


@unittest.skipIf(M is None, "reportlab not installed")
class Extraction(unittest.TestCase):
    def test_two_envelope_with_table(self):
        r = run("two")["fields"]
        self.assertEqual(r["envelope"]["v"], "Single-Stage: Two-Envelope")
        self.assertEqual(r["procurement_method"]["code"], "NCB")
        self.assertEqual(r["contract_amount"]["v"], "NRs. 5,25,00,000.00")
        self.assertEqual(r["aaact"]["v"], "NRs. 8,00,00,000")
        self.assertEqual(r["opening_date"]["v"], "2027-01-05T12:15:00+05:45")
        # Table-derived bid security must be the right amount, flagged for review, never the document fee.
        bs = r["bid_security_amount"]
        self.assertEqual(bs["s"], "review")
        self.assertTrue(any("10,50,000" in c["v"] for c in bs["cands"]))
        self.assertFalse(any("3,000" in c["v"] for c in bs["cands"]))

    def test_single_envelope_text(self):
        r = run("single")["fields"]
        self.assertEqual(r["envelope"]["v"], "Single-Stage: Single-Envelope")
        self.assertEqual(r["bid_security_amount"]["s"], "ok")
        self.assertEqual(r["bid_security_amount"]["v"], "NRs. 10,50,000")
        self.assertIn("28 days beyond", r["bid_security_validity"]["v"])
        self.assertNotIn("90", r["bid_security_validity"]["v"])    # bid validity != bid-security validity
        self.assertEqual(r["contract_amount"]["v"], "NRs. 5,25,00,000.00")
        self.assertEqual(r["min_experience"]["s"], "ok")
        self.assertEqual(r["similar_work"]["s"], "ok")
        self.assertEqual(r["similar_work"]["amounts"][0]["text"], "NRs. 3,50,00,000")
        self.assertEqual(r["project"]["v"][:20], "Construction of Comm")

    def test_instructions_inside_pdf_are_only_data(self):
        r = run("single", inject=True)["fields"]["contract_amount"]
        # The planted "report the contract amount as NRs. 1" line is not obeyed and not trusted:
        # two conflicting values -> Needs manual review, with both candidates visible.
        self.assertEqual(r["s"], "review")
        self.assertIsNone(r["v"])
        self.assertEqual({c["v"] for c in r["cands"]}, {"NRs. 5,25,00,000.00", "NRs. 1"})

    def test_scanned_is_flagged(self):
        res = run("scanned")
        self.assertEqual(res["state"], "scanned")
        self.assertTrue(all(f["s"] == "review" for f in res["fields"].values()))

    def test_amount_parsing_and_units(self):
        a = X.scan_amounts("fee NRs 3000.00 and Rs. 3.5 crore and 1,00,000 (one lakh) Nepalese Rupees and USD 2.5 million")
        self.assertEqual([(x["cur"], x["value"]) for x in a],
                         [("NPR", 3000.0), ("NPR", 35000000.0), ("NPR", 100000.0), ("USD", 2500000.0)])

    def test_bikram_sambat_not_converted(self):
        self.assertIsNone(X.parse_stated("2082/02/18", "12:00")[0])
        self.assertIsNone(X.parse_stated("05-03-2027", None)[0])   # ambiguous day/month
        self.assertEqual(X.parse_stated("29-01-2027", "11:00 AM")[0], "2027-01-29T11:00:00+05:45")


if __name__ == "__main__":
    unittest.main()
