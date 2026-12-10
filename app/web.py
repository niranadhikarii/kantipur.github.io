import ipaddress
import json
import re
import threading
from datetime import timedelta
from urllib.parse import urlparse

from flask import Flask, abort, jsonify, render_template, request

from . import db, sync, timeutil
from .config import Config

STATUS_LABEL = {"open": "Open", "closing": "Closing soon", "passed": "Deadline passed", "unknown": "Deadline unknown"}
FIELD_LABEL = {
    "publication_date": "Publication date", "submission_deadline": "Submission deadline", "opening_date": "Bid opening date",
    "entity": "Public entity", "project": "Project name", "location": "Project location",
    "contract_amount": "Contract amount / estimated cost", "procurement_method": "Procurement method",
    "envelope": "Envelope procedure", "aaact": "AAACT (avg. annual construction turnover)",
    "min_experience": "Minimum work experience", "similar_work": "Similar-work requirement",
    "bid_security_amount": "Bid security amount", "bid_security_validity": "Bid security validity",
}


def _esc_like(s):
    return s.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def create_app(cfg=None, start_background=True):
    cfg = cfg or Config()
    db.init(cfg.db_path)
    app = Flask(__name__)
    app.config["JSON_AS_ASCII"] = False
    nets = [ipaddress.ip_network(n, strict=False) for n in cfg.allowed_networks]

    # ------------------------------------------------------------------ access guards (no sign-in screen)
    def host_ok(value):
        h = (value or "").lower().strip()
        h = h[:h.index("]") + 1] if h.startswith("[") and "]" in h else h.split(":")[0]
        return any(h == a or (a.startswith("*.") and h.endswith(a[1:])) for a in cfg.allowed_hosts)

    @app.before_request
    def guard():
        if not host_ok(request.host):
            abort(400, "Host not allowed (see ALLOWED_HOSTS)")
        if nets:
            try:
                ip = ipaddress.ip_address(request.remote_addr or "")
            except ValueError:
                abort(403)
            if not any(ip in n for n in nets):
                abort(403)
        if request.method == "POST":
            origin = request.headers.get("Origin")
            if request.headers.get("X-Requested-With") != "bid-tracker" or (origin and not host_ok(urlparse(origin).netloc)):
                abort(403)

    @app.after_request
    def headers(resp):
        resp.headers["Content-Security-Policy"] = "default-src 'self'; img-src 'self' data:; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["Referrer-Policy"] = "no-referrer"
        resp.headers["X-Robots-Tag"] = "noindex, nofollow"
        resp.headers["Cache-Control"] = "no-store"
        return resp

    @app.route("/robots.txt")
    def robots():
        return "User-agent: *\nDisallow: /\n", 200, {"Content-Type": "text/plain"}

    # ------------------------------------------------------------------ helpers
    def conn():
        return db.connect(cfg.db_path)

    @app.template_filter("dt")
    def _dt(v, with_time=True):
        return timeutil.fmt(v, with_time)

    @app.template_filter("fromjson")
    def _fromjson(v):
        return json.loads(v) if v else []

    def where_clause(a):
        now = timeutil.now()
        now_s, soon_s = timeutil.iso(now), timeutil.iso(now + timedelta(hours=cfg.closing_hours))
        w, p = [], []
        for term in re.findall(r'"([^"]+)"|(\S+)', a.get("q", "").lower())[:8]:
            w.append("search_text LIKE ? ESCAPE '\\'")
            p.append(f"%{_esc_like(term[0] or term[1])}%")
        st = a.get("status", "")
        if st == "active":
            w.append("deadline_at > ?"); p.append(now_s)
        elif st == "open":
            w.append("deadline_at > ?"); p.append(soon_s)
        elif st == "closing":
            w.append("deadline_at > ? AND deadline_at <= ?"); p += [now_s, soon_s]
        elif st == "passed":
            w.append("deadline_at <= ?"); p.append(now_s)
        elif st == "unknown":
            w.append("deadline_at IS NULL")
        for key, col in (("entity", "COALESCE(entity,'')"), ("location", "COALESCE(f_location,'')")):
            if a.get(key, "").strip():
                w.append(f"lower({col}) LIKE ? ESCAPE '\\'"); p.append(f"%{_esc_like(a[key].strip().lower())}%")
        for key, col in (("method", "f_method"), ("envelope", "f_envelope")):
            v = a.get(key, "")
            if v == "__review":
                w.append(f"{col} IS NULL")
            elif v:
                w.append(f"{col} = ?"); p.append(v)
        if a.get("review") == "1":
            w.append("review_count > 0")
        if a.get("pdf") in ("pending", "failed", "no_link", "scanned"):
            w.append("pdf_state = ?"); p.append(a["pdf"])
        for key, col, op, suffix in (("pub_from", "published_at", ">=", "T00:00:00+05:45"), ("pub_to", "published_at", "<=", "T23:59:59+05:45"),
                                     ("dl_from", "deadline_at", ">=", "T00:00:00+05:45"), ("dl_to", "deadline_at", "<=", "T23:59:59+05:45")):
            if re.fullmatch(r"\d{4}-\d{2}-\d{2}", a.get(key, "")):
                w.append(f"{col} {op} ?"); p.append(a[key] + suffix)
        for key, op in (("min_cost", ">="), ("max_cost", "<=")):
            try:
                v = float(a.get(key, "").replace(",", ""))
                w.append(f"f_cost {op} ?"); p.append(v)
            except ValueError:
                pass
        return (" WHERE " + " AND ".join(w)) if w else "", p, now_s

    def view(row, now):
        F = json.loads(row["fields"] or "{}")
        st = timeutil.status(row["deadline_at"], cfg.closing_hours, now)
        return {"id": row["id"], "row": row, "f": F, "status": st, "status_label": STATUS_LABEL[st],
                "left": timeutil.remaining(row["deadline_at"], now), "needs_review": row["review_count"]}

    def sync_info(c):
        last_ok = c.execute("SELECT * FROM sync_runs WHERE status IN ('ok','partial') ORDER BY id DESC LIMIT 1").fetchone()
        last = c.execute("SELECT * FROM sync_runs ORDER BY id DESC LIMIT 1").fetchone()
        running = bool(last and last["status"] == "running"
                       and timeutil.now() - timeutil.parse(last["started_at"]) < timedelta(minutes=90))
        return last_ok, last, running

    # ------------------------------------------------------------------ pages
    @app.route("/")
    def index():
        c = conn()
        a = request.args
        where, params, now_s = where_clause(a)
        now = timeutil.now()
        soon_s = timeutil.iso(now + timedelta(hours=cfg.closing_hours))
        sorts = {
            "newest": "published_at DESC",
            "deadline": "CASE WHEN deadline_at > ? THEN 0 ELSE 1 END, CASE WHEN deadline_at > ? THEN deadline_at END ASC, deadline_at DESC",
            "cost": "f_cost IS NULL, f_cost DESC", "title": "title COLLATE NOCASE ASC",
        }
        sort = a.get("sort") if a.get("sort") in sorts else "newest"
        order_params = [now_s, now_s] if sort == "deadline" else []
        try:
            page = max(1, int(a.get("page", 1)))
        except ValueError:
            page = 1
        total = c.execute("SELECT COUNT(*) FROM bids" + where, params).fetchone()[0]
        rows = c.execute(f"SELECT * FROM bids{where} ORDER BY {sorts[sort]}, id DESC LIMIT ? OFFSET ?",
                         params + order_params + [cfg.ui_page_size, (page - 1) * cfg.ui_page_size]).fetchall()
        q1 = lambda sql, *p: c.execute(sql, p).fetchone()[0]
        stats = {
            "total": q1("SELECT COUNT(*) FROM bids"),
            "active": q1("SELECT COUNT(*) FROM bids WHERE deadline_at > ?", now_s),
            "closing": q1("SELECT COUNT(*) FROM bids WHERE deadline_at > ? AND deadline_at <= ?", now_s, soon_s),
            "passed": q1("SELECT COUNT(*) FROM bids WHERE deadline_at <= ?", now_s),
            "unknown": q1("SELECT COUNT(*) FROM bids WHERE deadline_at IS NULL"),
            "review": q1("SELECT COUNT(*) FROM bids WHERE review_count > 0"),
            "pending": q1("SELECT COUNT(*) FROM bids WHERE pdf_state='pending'"),
            "failed": q1("SELECT COUNT(*) FROM bids WHERE pdf_state IN ('failed','no_link')"),
        }
        methods = c.execute("SELECT f_method m, COUNT(*) n FROM bids GROUP BY f_method ORDER BY n DESC").fetchall()
        method_opts = [m["m"] for m in methods if m["m"]]
        last_ok, last, running = sync_info(c)
        out = render_template("index.html", rows=[view(r, now) for r in rows], total=total, page=page, pages=max(1, -(-total // cfg.ui_page_size)),
                              stats=stats, methods=methods, method_opts=method_opts, a=a, sort=sort, last_ok=last_ok, last=last,
                              running=running, closing_hours=cfg.closing_hours, args_no_page={k: v for k, v in a.items() if k != "page"})
        c.close()
        return out

    @app.route("/bid/<int:bid_id>")
    def detail(bid_id):
        c = conn()
        row = c.execute("SELECT * FROM bids WHERE id=?", (bid_id,)).fetchone()
        c.close()
        if not row:
            abort(404)
        return render_template("bid.html", b=view(row, timeutil.now()), labels=FIELD_LABEL, order=sync.FIELD_ORDER)

    # ------------------------------------------------------------------ refresh API
    @app.route("/api/status")
    def status():
        c = conn()
        last_ok, last, running = sync_info(c)
        pending = c.execute("SELECT COUNT(*) FROM bids WHERE pdf_state='pending'").fetchone()[0]
        c.close()
        return jsonify(running=running, pending_pdfs=pending,
                       last_sync=timeutil.fmt(last_ok["finished_at"]) if last_ok else None,
                       last_status=last["status"] if last else None, last_message=last["message"] if last else None)

    @app.route("/api/refresh", methods=["POST"])
    def refresh():
        full = request.args.get("full") == "1"
        c = conn()
        _, _, running = sync_info(c)
        c.close()
        if running:
            return jsonify(started=False, reason="A sync is already running"), 409
        threading.Thread(target=sync.run_sync, kwargs={"cfg": cfg, "trigger": "manual", "full": full,
                                                       "pdf_limit": cfg.max_pdf_per_run * (3 if full else 1)}, daemon=True).start()
        return jsonify(started=True)

    @app.route("/healthz")
    def healthz():
        return "ok"

    if start_background:
        sync.start_scheduler(cfg)
    return app
