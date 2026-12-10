#!/usr/bin/env python3
"""Usage:
  python run.py                      start the website (+ hourly background sync)
  python run.py sync [--full] [--pdf-limit N]   run one sync now and print the result
  python run.py probe                show what the Bolpatra endpoints really return (use after setup)
"""
import json
import sys

from app import db
from app.config import Config
from app.portal import Portal, PortalError, extract_records, find_document_links, normalize
from app.web import create_app


def serve(cfg):
    if cfg.host not in ("127.0.0.1", "localhost", "::1"):
        print(f"WARNING: HOST={cfg.host}. This site has no sign-in screen — anyone who can reach this address can read it.\n"
              "         Only bind to a private interface (e.g. your Tailscale address) or keep 127.0.0.1.")
    app = create_app(cfg)
    print(f"Bid tracker running at http://{cfg.host}:{cfg.port}  (Ctrl+C to stop)")
    try:
        from waitress import serve as wserve
        wserve(app, host=cfg.host, port=cfg.port, threads=6)
    except ImportError:
        app.run(host=cfg.host, port=cfg.port)


def trim(o, depth=0):
    if isinstance(o, dict):
        return {k: trim(v, depth + 1) for k, v in list(o.items())[:40]}
    if isinstance(o, list):
        return [trim(v, depth + 1) for v in o[:2]] + ([f"... {len(o) - 2} more"] if len(o) > 2 else [])
    return o[:90] + "…" if isinstance(o, str) and len(o) > 90 else o


def probe(cfg):
    p = Portal(cfg)
    print(f"GET {cfg.portal_base}{cfg.list_path}  ({cfg.page_param}={cfg.page_start}, {cfg.size_param}={min(cfg.page_size, 5)})")
    try:
        data = p.get_json(cfg.portal_base + cfg.list_path, {cfg.page_param: cfg.page_start, cfg.size_param: min(cfg.page_size, 5)})
    except PortalError as e:
        sys.exit(f"FAILED: {e}\nOpen https://bolpatra.gov.np/projects in your browser, watch the Network tab for the JSON request the page makes, "
                 "and copy its path and paging parameter names into .env (LIST_PATH, LIST_PAGE_PARAM, LIST_SIZE_PARAM).")
    print("Top level:", list(data.keys()) if isinstance(data, dict) else f"list of {len(data)}")
    recs = extract_records(data)
    print(f"Notices found in response: {len(recs)}")
    if not recs:
        sys.exit("No list of notices could be located. Compare the response with LIST_KEYS in app/portal.py.")
    print("\nFirst raw record (trimmed):\n" + json.dumps(trim(recs[0]), indent=2, ensure_ascii=False))
    print("\nHow the first records are understood (blank = field not recognised -> edit CANDIDATES in app/portal.py):")
    for r in recs[:3]:
        n = normalize(cfg, r)
        print("  ", json.dumps(n, ensure_ascii=False, default=str) if n else "SKIPPED (category does not match CATEGORY_KEYWORDS)")
    first = next((normalize(cfg, r) for r in recs if normalize(cfg, r)), None)
    if first:
        print(f"\nGET detail for {first['external_id']}")
        det = p.detail(first["external_id"])
        print(json.dumps(trim(det), indent=2, ensure_ascii=False) if det else "  (no detail response; check DETAIL_PATH)")
        url, links = p.find_pdf_url(recs[0], det, first["external_id"])
        print("\nDocument link candidates (score, url):")
        for s, u, ctx in links[:8]:
            print(f"  {s}  {u}   [{ctx[:70]}]")
        print("Chosen merged-PDF link:", url or "NONE -> set PDF_URL_TEMPLATE in .env once you know the pattern")


if __name__ == "__main__":
    cfg = Config()
    cmd = sys.argv[1] if len(sys.argv) > 1 else "serve"
    if cmd == "serve":
        serve(cfg)
    elif cmd == "probe":
        probe(cfg)
    elif cmd == "sync":
        from app.sync import run_sync
        db.init(cfg.db_path)
        lim = int(sys.argv[sys.argv.index("--pdf-limit") + 1]) if "--pdf-limit" in sys.argv else None
        rid = run_sync(cfg, "cli", full="--full" in sys.argv, pdf_limit=lim)
        c = db.connect(cfg.db_path)
        print("Another sync is already running." if rid is None else dict(c.execute("SELECT * FROM sync_runs WHERE id=?", (rid,)).fetchone()))
    else:
        sys.exit(__doc__)
