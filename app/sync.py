"""Collect notices, update changed records, extract PDFs, merge everything into display fields."""
import hashlib
import json
import re
import threading
import time
from datetime import timedelta

from . import db, pdfextract, portal as portal_mod, timeutil

FIELD_ORDER = ["publication_date", "submission_deadline", "opening_date", "entity", "project", "location",
               "contract_amount", "procurement_method", "envelope", "aaact", "min_experience", "similar_work",
               "bid_security_amount", "bid_security_validity"]
PDF_ONLY = ["envelope", "aaact", "min_experience", "similar_work", "bid_security_amount", "bid_security_validity"]
_local_lock = threading.Lock()


# ----------------------------------------------------------------------------- field merging
def _ok(v, src="portal", **kw):
    return {"v": v, "s": "ok", "src": src, "p": None, "q": None, "n": kw.pop("n", None), "cands": [], **kw}


def _rev(note, cands=None):
    return {"v": None, "s": "review", "src": "portal", "p": None, "q": None, "n": note, "cands": cands or []}


def _num(text):
    m = re.search(r"\d[\d,]*\.?\d*", text or "")
    try:
        return float(m.group(0).replace(",", "")) if m else None
    except ValueError:
        return None


def merge_fields(norm, state, error, pdf_fields):
    """Combine portal listing data with PDF extraction. Disagreements become 'review', never a silent pick."""
    F = {}
    F["publication_date"] = _ok(norm["published_at"], is_date=True) if norm["published_at"] else _rev("Publication date not provided by the portal")
    F["submission_deadline"] = (_ok(norm["deadline_at"], is_date=True, n="As listed by the portal; check addenda for extensions")
                                if norm["deadline_at"] else _rev("Deadline not provided by the portal — read it from the notice"))
    F["entity"] = _ok(norm["entity"]) if norm["entity"] else _rev("Public entity not provided by the portal")
    pdf = pdf_fields or {}
    no_pdf = {"pending": "Bidding PDF has not been processed yet", "no_link": "Merged bidding PDF link was not found automatically",
              "failed": f"Bidding PDF could not be processed: {error or 'unknown error'}"}.get(state, "Not available")

    def from_pdf(name):
        return pdf.get(name) or _rev(no_pdf)

    F["project"] = _ok(norm["title"]) if norm["title"] else from_pdf("project")
    F["location"] = _ok(norm["location"]) if norm["location"] else from_pdf("location")
    F["opening_date"] = _ok(norm["opening_at"], is_date=True) if norm["opening_at"] else from_pdf("opening_date")

    # contract amount: PDF is primary; the portal's own figure is only used to cross-check
    ca = from_pdf("contract_amount")
    pc = norm.get("cost")
    if pc:
        pv = _num(pc)
        cand = {"v": f"{pc} (portal listing; currency/units not stated)", "p": None, "q": None, "lab": "Portal-listed cost"}
        if ca["s"] == "ok" and pv is not None and ca.get("num") and abs(pv - ca["num"]) < 1:
            ca = {**ca, "n": "Matches the portal-listed cost"}
        elif ca["s"] == "ok":
            ca = _rev("PDF and portal give different figures — confirm which applies",
                      [{"v": ca["v"], "p": ca["p"], "q": ca["q"], "lab": ca.get("lab")}, cand])
        else:
            ca = {**ca, "cands": ca["cands"] + [cand]}
    F["contract_amount"] = ca

    # procurement method
    pm = from_pdf("procurement_method")
    code = portal_mod.method_code(norm["method"])
    if norm["method"] and pm["s"] == "ok" and code and pm.get("code") and code != pm["code"]:
        pm = _rev("Portal and PDF disagree on the procurement method",
                  [{"v": norm["method"] + " (portal)", "p": None, "q": None, "lab": None}, {"v": pm["v"], "p": pm["p"], "q": pm["q"], "lab": None}])
    elif norm["method"] and pm["s"] != "ok":
        pm = _ok(norm["method"], n="From the portal listing; PDF wording not confirmed")
    F["procurement_method"] = pm
    for k in PDF_ONLY:
        F[k] = from_pdf(k)
    return {k: F[k] for k in FIELD_ORDER}


def denormalize(F, norm):
    review = [k for k, f in F.items() if f["s"] == "review"]
    kind = F["envelope"].get("kind") if F["envelope"]["s"] == "ok" else None
    pm = F["procurement_method"]
    cost = F["contract_amount"]
    parts = [norm["title"], norm["entity"], norm["ifb_no"], norm["external_id"], norm["location"]]
    for f in F.values():
        parts += [f.get("v") if not f.get("is_date") else "", *[c["v"] for c in f.get("cands", [])]]
    return {
        "f_method": (pm.get("code") or pm["v"]) if pm["s"] == "ok" else None,
        "f_envelope": kind,
        "f_location": F["location"]["v"] if F["location"]["s"] == "ok" else None,
        "f_cost": cost.get("num") if cost["s"] == "ok" and cost.get("cur") == "NPR" else None,
        "review_count": len(review), "review_fields": ",".join(review),
        "search_text": " ".join(str(p) for p in parts if p).lower(),
    }


# ----------------------------------------------------------------------------- database writes
def _log(row_log, what, old, new, now_s):
    log = json.loads(row_log or "[]")
    log.append({"at": now_s, "what": what, "old": old, "new": new})
    return json.dumps(log[-30:])


def rebuild(conn, cfg, bid_id):
    row = conn.execute("SELECT * FROM bids WHERE id=?", (bid_id,)).fetchone()
    lj = json.loads(row["listing_json"])
    norm = portal_mod.normalize(cfg, lj["list"], lj.get("detail"))
    if norm is None:
        return
    pdf_fields = json.loads(row["pdf_fields"]) if row["pdf_fields"] else None
    F = merge_fields(norm, row["pdf_state"], row["pdf_error"], pdf_fields)
    d = denormalize(F, norm)
    conn.execute("""UPDATE bids SET ifb_no=?, title=?, entity=?, category=?, published_at=?, deadline_at=?, opening_at=?,
                    notice_url=?, fields=?, f_method=?, f_envelope=?, f_location=?, f_cost=?, review_count=?,
                    review_fields=?, search_text=? WHERE id=?""",
                 (norm["ifb_no"], norm["title"], norm["entity"], norm["category"], norm["published_at"], norm["deadline_at"],
                  norm["opening_at"], norm["notice_url"], json.dumps(F), d["f_method"], d["f_envelope"], d["f_location"],
                  d["f_cost"], d["review_count"], d["review_fields"], d["search_text"], bid_id))


def upsert_listing(conn, cfg, rec, norm, now_s):
    h = portal_mod.listing_hash(rec)
    row = conn.execute("SELECT * FROM bids WHERE external_id=?", (norm["external_id"],)).fetchone()
    if row is None:
        cur = conn.execute("""INSERT INTO bids(external_id, listing_hash, listing_json, pdf_state, first_seen_at, last_seen_at, updated_at, change_log)
                              VALUES(?,?,?,?,?,?,?,?)""",
                           (norm["external_id"], h, json.dumps({"list": rec}), "pending", now_s, now_s, now_s, "[]"))
        rebuild(conn, cfg, cur.lastrowid)
        return "new"
    if row["listing_hash"] == h:
        conn.execute("UPDATE bids SET last_seen_at=? WHERE id=?", (now_s, row["id"]))
        return "same"
    log = row["change_log"]
    for col, label in (("deadline_at", "Submission deadline"), ("opening_at", "Bid opening"), ("title", "Project name"),
                       ("entity", "Public entity"), ("published_at", "Publication date")):
        if (row[col] or None) != (norm[col] or None):
            log = _log(log, label, row[col], norm[col], now_s)
    lj = json.loads(row["listing_json"])
    lj["list"] = rec
    conn.execute("""UPDATE bids SET listing_hash=?, listing_json=?, pdf_state='pending', last_seen_at=?, updated_at=?, change_log=?
                    WHERE id=?""", (h, json.dumps(lj), now_s, now_s, log, row["id"]))
    rebuild(conn, cfg, row["id"])
    return "updated"


def process_pdf(conn, cfg, portal, row):
    now_s = timeutil.now_iso()
    lj = json.loads(row["listing_json"])
    url, state, err, sha, pages, fields, log = row["pdf_url"], row["pdf_state"], None, row["pdf_sha256"], row["pdf_pages"], row["pdf_fields"], row["change_log"]
    attempts = row["pdf_attempts"] or 0
    try:
        if not url or "detail" not in lj:
            lj["detail"] = portal.detail(row["external_id"]) or lj.get("detail") or {}
            url, links = portal.find_pdf_url(lj["list"], lj["detail"], row["external_id"])
        if not url:
            state, err, attempts = "no_link", f"{len(links)} candidate link(s), none clearly the merged bidding PDF", attempts + 1
        else:
            data = portal.download_pdf(url)
            new_sha = hashlib.sha256(data).hexdigest()
            if new_sha == sha and state in ("done", "scanned"):
                pass   # unchanged since last check
            else:
                res = pdfextract.extract(data, cfg.max_pdf_pages)
                if sha and new_sha != sha:
                    log = _log(log, "Bidding PDF content changed (possible addendum — re-check dates and values)", None, None, now_s)
                fields, state, pages, sha, err, attempts = json.dumps(res["fields"]), res["state"], res["pages"], new_sha, None, 0
    except Exception as e:   # one bad document must never stop the run
        state, err, attempts = "failed", f"{type(e).__name__}: {str(e)[:200]}", attempts + 1
    conn.execute("""UPDATE bids SET pdf_url=?, pdf_state=?, pdf_error=?, pdf_sha256=?, pdf_pages=?, pdf_fields=?, pdf_checked_at=?,
                    pdf_attempts=?, listing_json=?, change_log=? WHERE id=?""",
                 (url, state, err, sha, pages, fields, now_s, attempts, json.dumps(lj), log, row["id"]))
    rebuild(conn, cfg, row["id"])
    return state in ("done", "scanned"), err


# ----------------------------------------------------------------------------- the run
def run_sync(cfg, trigger="manual", full=False, pdf_limit=None, portal=None):
    """Returns the run id, or None if another sync is already running."""
    if not _local_lock.acquire(blocking=False):
        return None
    conn = db.connect(cfg.db_path)
    try:
        now = timeutil.now()
        conn.execute("BEGIN IMMEDIATE")
        if conn.execute("SELECT 1 FROM sync_runs WHERE status='running' AND started_at>?",
                        (timeutil.iso(now - timedelta(minutes=90)),)).fetchone():
            conn.rollback()
            return None
        run_id = conn.execute("INSERT INTO sync_runs(started_at, trigger, mode, status) VALUES(?,?,?, 'running')",
                              (timeutil.iso(now), trigger, "full" if full else "incremental")).lastrowid
        conn.commit()
        portal = portal or portal_mod.Portal(cfg)
        stats = {"listed": 0, "new": 0, "updated": 0, "done": 0, "failed": 0, "skipped": 0}
        errors = []

        def save(status="running"):
            conn.execute("""UPDATE sync_runs SET status=?, listed=?, new_count=?, updated_count=?, pdf_done=?, pdf_failed=?, message=?, finished_at=?
                            WHERE id=?""", (status, stats["listed"], stats["new"], stats["updated"], stats["done"], stats["failed"],
                                            " | ".join(errors[:6]) or None, None if status == "running" else timeutil.now_iso(), run_id))
            conn.commit()

        try:   # stage 1: notice list
            quiet = 0
            for page, recs in portal.iter_pages():
                changed = 0
                for rec in recs:
                    norm = portal_mod.normalize(cfg, rec)
                    stats["listed"] += 1
                    if norm is None:
                        stats["skipped"] += 1
                        continue
                    r = upsert_listing(conn, cfg, rec, norm, timeutil.now_iso())
                    stats["new"] += r == "new"
                    stats["updated"] += r == "updated"
                    changed += r != "same"
                conn.commit()
                save()
                quiet = 0 if (changed or full) else quiet + 1
                if quiet >= cfg.early_stop_pages:
                    break
            if stats["listed"] == 0:
                errors.append("The portal returned no notices — run `python run.py probe` to check the endpoint settings")
            elif stats["listed"] == stats["skipped"]:
                errors.append("Every notice was skipped as non-construction — check CATEGORY_KEYWORDS / field mapping with `probe`")
        except Exception as e:
            errors.append(f"Notice list: {str(e)[:200]}")

        try:   # stage 2: bidding PDFs (throttled; open bids first)
            limit = cfg.max_pdf_per_run if pdf_limit is None else pdf_limit
            now_s = timeutil.now_iso()
            rows = conn.execute("""SELECT * FROM bids WHERE
                    pdf_state='pending'
                 OR (pdf_state IN ('done','scanned') AND deadline_at>? AND (pdf_checked_at IS NULL OR pdf_checked_at<?))
                 OR (pdf_state IN ('failed','no_link') AND pdf_attempts<5 AND (pdf_checked_at IS NULL OR pdf_checked_at<?))
                 ORDER BY CASE WHEN pdf_state='pending' THEN 0 ELSE 1 END, CASE WHEN deadline_at>? THEN 0 ELSE 1 END, published_at DESC
                 LIMIT ?""", (now_s, timeutil.iso(now - timedelta(hours=cfg.pdf_recheck_hours)),
                              timeutil.iso(now - timedelta(hours=6)), now_s, limit)).fetchall()
            for row in rows:
                good, err = process_pdf(conn, cfg, portal, row)
                stats["done" if good else "failed"] += 1
                if err:
                    errors.append(f"{row['ifb_no'] or row['external_id']}: {err[:90]}")
                conn.commit()
                save()
        except Exception as e:
            errors.append(f"PDF stage: {str(e)[:200]}")

        hard_fail = stats["listed"] == 0 and any(e.startswith(("Notice list", "The portal")) for e in errors)
        save("failed" if hard_fail else ("partial" if errors else "ok"))
        return run_id
    finally:
        conn.close()
        _local_lock.release()


def start_scheduler(cfg):
    if cfg.sync_interval <= 0:
        return None

    def loop():
        time.sleep(20)
        while True:
            try:
                conn = db.connect(cfg.db_path)
                last = conn.execute("SELECT started_at FROM sync_runs WHERE trigger='schedule' OR status IN ('ok','partial') ORDER BY id DESC LIMIT 1").fetchone()
                conn.close()
                due = not last or (timeutil.now() - timeutil.parse(last["started_at"])) >= timedelta(minutes=cfg.sync_interval)
                if due:
                    run_sync(cfg, "schedule")
            except Exception:
                pass
            time.sleep(60)

    t = threading.Thread(target=loop, daemon=True, name="bid-scheduler")
    t.start()
    return t
