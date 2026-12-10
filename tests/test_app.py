import json
import os
import sys
import tempfile
import unittest
from datetime import timedelta

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ["SYNC_INTERVAL_MINUTES"] = "0"
from app import db, sync, timeutil  # noqa: E402
from app.config import Config  # noqa: E402
from app.web import create_app  # noqa: E402

try:
    from tests import make_sample_pdfs as M  # noqa: E402
except Exception:
    M = None


BASE = timeutil.now().replace(second=0, microsecond=0)


class FakePortal:
    """Stands in for Bolpatra so the whole pipeline can be tested offline."""
    def __init__(self, cfg, pdfs, deadline_shift=0):
        self.cfg, self.pdfs = cfg, pdfs
        iso = lambda d: (BASE + timedelta(days=d, hours=deadline_shift)).strftime("%Y-%m-%dT%H:%M:%S")
        self.recs = [
            {"id": "A1", "ifbNo": "PMC/W/NCB/01", "title": "Construction of Community Hall", "publicEntity": "Pokhara Metropolitan City",
             "category": "Works", "publishedDate": iso(-3), "deadline": iso(10), "procurementMethod": "NCB"},
            {"id": "A2", "ifbNo": "PMC/W/NCB/02", "title": "Road upgrading (two envelope)", "publicEntity": "Kaski Road Office",
             "category": "Works", "publishedDate": iso(-2), "deadline": iso(1), "procurementMethod": "NCB"},
            {"id": "A3", "ifbNo": "OLD/W/03", "title": "Old bridge repair", "publicEntity": "Old Office",
             "category": "Works", "publishedDate": iso(-60), "deadline": iso(-30)},
            {"id": "A4", "ifbNo": "G/04", "title": "Supply of chairs", "publicEntity": "Some Office", "category": "Goods",
             "publishedDate": iso(-1), "deadline": iso(5)},
            {"id": "A5", "ifbNo": "SC/W/05", "title": "Scanned-only works notice", "publicEntity": "Scan Office",
             "category": "Works", "publishedDate": iso(-1), "deadline": iso(7)},
            {"id": "A6", "ifbNo": "NL/W/06", "title": "No document link", "publicEntity": "Nolink Office",
             "category": "Works", "publishedDate": iso(-1), "deadline": iso(7)},
        ]

    def iter_pages(self):
        yield 1, self.recs

    def detail(self, ext_id):
        return {"documents": [{"type": "MERGED_BIDDING_DOCUMENT", "url": f"https://bolpatra.gov.np/files/{ext_id}.pdf"}]} if ext_id != "A6" else {}

    def find_pdf_url(self, rec, det, ext_id):
        from app.portal import Portal
        return Portal.find_pdf_url(self, rec, det, ext_id)

    def download_pdf(self, url):
        return self.pdfs[url.rsplit("/", 1)[1][:-4]]


@unittest.skipIf(M is None, "reportlab not installed")
class Pipeline(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.environ["DB_PATH"] = os.path.join(self.tmp.name, "t.sqlite3")
        self.cfg = Config()
        self.cfg.delay = 0
        pdfs = {}
        for k, kind in (("A1", "single"), ("A2", "two"), ("A3", "single")):
            p = os.path.join(self.tmp.name, k + ".pdf")
            M.build(p, kind)
            pdfs[k] = open(p, "rb").read()
        p = os.path.join(self.tmp.name, "A5.pdf")
        M.build_scanned(p)
        pdfs["A5"] = open(p, "rb").read()
        db.init(self.cfg.db_path)
        self.pdfs = pdfs

    def tearDown(self):
        self.tmp.cleanup()

    def sync(self, **kw):
        return sync.run_sync(self.cfg, "test", portal=FakePortal(self.cfg, self.pdfs, **kw), pdf_limit=50)

    def run_row(self, run_id):
        c = db.connect(self.cfg.db_path)
        r = dict(c.execute("SELECT * FROM sync_runs WHERE id=?", (run_id,)).fetchone())
        c.close()
        return r

    def rows(self):
        c = db.connect(self.cfg.db_path)
        r = {x["external_id"]: x for x in c.execute("SELECT * FROM bids")}
        c.close()
        return r

    def test_full_cycle(self):
        self.assertIsNotNone(self.sync())
        rows = self.rows()
        self.assertEqual(set(rows), {"A1", "A2", "A3", "A5", "A6"})          # Goods notice skipped, expired kept
        self.assertEqual(rows["A1"]["pdf_state"], "done")
        self.assertEqual(rows["A5"]["pdf_state"], "scanned")
        self.assertEqual(rows["A6"]["pdf_state"], "no_link")
        f = json.loads(rows["A1"]["fields"])
        self.assertEqual(f["envelope"]["v"], "Single-Stage: Single-Envelope")
        self.assertEqual(f["bid_security_amount"]["v"], "NRs. 10,50,000")
        self.assertEqual(f["procurement_method"]["code"], "NCB")
        self.assertEqual(f["contract_amount"]["v"], "NRs. 5,25,00,000.00")
        self.assertEqual(json.loads(rows["A5"]["fields"])["aaact"]["s"], "review")
        self.assertGreater(rows["A5"]["review_count"], 5)
        # second run: nothing duplicated, nothing marked changed
        run = self.run_row(self.sync())
        self.assertEqual((len(self.rows()), run["new_count"], run["updated_count"]), (5, 0, 0))
        # a deadline extension updates the same record (no duplicate) and is logged
        run = self.run_row(self.sync(deadline_shift=48))
        self.assertEqual((len(self.rows()), run["new_count"], run["updated_count"]), (5, 0, 5))
        log = json.loads(self.rows()["A1"]["change_log"])
        dl = [e for e in log if e["what"] == "Submission deadline"][0]
        self.assertEqual(timeutil.parse(dl["new"]) - timeutil.parse(dl["old"]), timedelta(hours=48))

    def test_web(self):
        self.sync()
        app = create_app(self.cfg, start_background=False)
        c = app.test_client()
        h = {"Host": "localhost"}
        r = c.get("/", headers=h)
        self.assertEqual(r.status_code, 200)
        html = r.get_data(as_text=True)
        self.assertIn("Community Hall", html)
        self.assertIn("Needs manual review", html)
        self.assertIn("Deadline passed", html)                               # expired bid is still listed
        self.assertIn("Closing soon", html)
        self.assertNotIn("Supply of chairs", html)
        self.assertIn("Last synced", html)
        self.assertIn("verify", html.lower())
        for q in ("?status=passed", "?status=closing", "?status=active", "?q=bridge", "?envelope=Two-Envelope", "?method=NCB",
                  "?review=1", "?min_cost=1000000&max_cost=900000000", "?sort=deadline", "?sort=cost&pub_from=2020-01-01", "?pdf=failed", "?entity=pokhara"):
            self.assertEqual(c.get("/" + q, headers=h).status_code, 200, q)
        self.assertIn("Old bridge", c.get("/?status=passed", headers=h).get_data(as_text=True))
        self.assertNotIn("Old bridge", c.get("/?status=active", headers=h).get_data(as_text=True))
        self.assertEqual(c.get("/bid/1", headers=h).status_code, 200)
        self.assertEqual(c.get("/bid/9999", headers=h).status_code, 404)
        # access guards
        self.assertEqual(c.get("/", headers={"Host": "evil.example"}).status_code, 400)
        self.assertEqual(c.post("/api/refresh", headers=h).status_code, 403)                       # needs custom header
        self.assertEqual(c.post("/api/refresh", headers={**h, "X-Requested-With": "bid-tracker", "Origin": "http://evil.example"}).status_code, 403)
        st = c.get("/api/status", headers=h).get_json()
        self.assertIn("last_sync", st)
        self.assertIn("default-src 'self'", r.headers["Content-Security-Policy"])
        # credentials / settings never reach the browser
        for needle in (self.cfg.db_path, "DB_PATH", "USER_AGENT"):
            self.assertNotIn(needle, html)


if __name__ == "__main__":
    unittest.main()
