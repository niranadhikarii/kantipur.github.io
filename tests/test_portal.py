import json
import os
import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlparse

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from app.config import Config  # noqa: E402
from app import portal as P  # noqa: E402

DATA = [{"id": f"T{i}", "title": f"Works {i}", "category": {"en": "Works"}, "deadline": "2027-01-05T12:00:00"} for i in range(1, 8)]


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        u = urlparse(self.path)
        if u.path == "/robots.txt":
            body = b"User-agent: *\nDisallow: /private\n"
        elif u.path == "/api/v1/tenders":
            q = parse_qs(u.query)
            page, size = int(q["page"][0]), int(q["pageSize"][0])
            body = json.dumps({"data": {"items": DATA[(page - 1) * size:page * size], "total": 7}}).encode()
        elif u.path == "/api/v1/tenders/T1":
            body = json.dumps({"data": {"files": [{"name": "Merged Bidding Document", "downloadUrl": "/api/files/9"}, {"name": "Notice", "downloadUrl": "/api/files/1"}]}}).encode()
        else:
            self.send_response(404); self.end_headers(); return
        self.send_response(200); self.send_header("Content-Type", "application/json"); self.end_headers(); self.wfile.write(body)


class PortalHttp(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = HTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()

    def portal(self):
        cfg = Config()
        cfg.portal_base, cfg.delay, cfg.page_size = f"http://127.0.0.1:{self.srv.server_port}", 0, 3
        return cfg, P.Portal(cfg)

    def test_paging_detail_and_links(self):
        cfg, p = self.portal()
        pages = list(p.iter_pages())
        self.assertEqual([len(r) for _, r in pages], [3, 3, 1])
        n = P.normalize(cfg, pages[0][1][0])
        self.assertEqual(n["category"], "Works")
        self.assertEqual(n["deadline_at"], "2027-01-05T12:00:00+05:45")   # naive portal time = Nepal time
        det = p.detail("T1")
        url, links = p.find_pdf_url(pages[0][1][0], det, "T1")
        self.assertTrue(url.endswith("/api/files/9"))                    # "Merged" beats the plain notice file

    def test_non_construction_skipped_and_download_guards(self):
        cfg, p = self.portal()
        self.assertIsNone(P.normalize(cfg, {"id": "G1", "title": "Chairs", "category": "Goods"}))
        for bad in ("http://bolpatra.gov.np/x.pdf", "https://evil.example/x.pdf", "https://bolpatra.gov.np.evil.example/x.pdf"):
            with self.assertRaises(P.PortalError):
                p.download_pdf(bad)


if __name__ == "__main__":
    unittest.main()
