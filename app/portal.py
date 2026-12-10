"""Read-only client for Bolpatra's public notices.

IMPORTANT: Bolpatra has no documented public API. The endpoints and field names below are
best-effort defaults (the portal was rebuilt in late 2026). Run `python run.py probe` to see
what the portal really returns, then adjust CANDIDATES below and/or the .env settings.
Nothing here ever logs in, submits, or changes anything on Bolpatra: it only issues GET requests.
"""
import hashlib
import json
import re
import time
import urllib.robotparser
from urllib.parse import parse_qsl, urljoin, urlparse

import requests

from . import timeutil

# canonical name -> keys to try (dotted paths allowed, case-insensitive). Edit after running `probe`.
CANDIDATES = {
    "external_id": ["id", "tenderId", "tender_id", "uuid", "noticeId", "projectId", "bidId"],
    "ifb_no": ["ifbNo", "ifb_no", "ifbNumber", "ifbRfpNo", "referenceNo", "referenceNumber", "reference", "refNo", "noticeNo", "tenderNo", "bidNo"],
    "title": ["title", "projectTitle", "projectName", "tenderTitle", "name", "description"],
    "entity": ["publicEntity", "publicEntityName", "entity", "entityName", "procuringEntity", "organization", "officeName", "office", "publicEntity.name", "office.name"],
    "category": ["category", "procurementCategory", "procurementType", "tenderCategory", "type", "category.name"],
    "method": ["procurementMethod", "method", "biddingMethod", "biddingType", "procurementMethod.name"],
    "location": ["projectLocation", "location", "address"],
    "published": ["publishedAt", "publishedDate", "publicationDate", "noticePublishedDate", "publishDate", "noticeDate", "createdAt"],
    "deadline": ["deadline", "submissionDeadline", "bidSubmissionDeadline", "lastDateOfBidSubmission", "lastSubmissionDate", "closingDate", "bidDeadline", "closeDate", "submissionDate"],
    "opening": ["bidOpeningDate", "openingDate", "bidOpeningAt", "openDate"],
    "cost": ["estimatedCost", "estimatedAmount", "estimatedContractAmount", "contractAmount", "costEstimate"],
    "notice_url": ["noticeUrl", "detailUrl", "link", "url"],
}
LIST_KEYS = ["data", "items", "results", "content", "tenders", "records", "rows", "list"]
TEXT_KEYS = ["en", "nameEn", "name_en", "name", "label", "title", "value", "text", "ne"]


class PortalError(Exception):
    pass


def getpath(obj, path):
    cur = obj
    for part in path.split("."):
        if not isinstance(cur, dict):
            return None
        hit = next((k for k in cur if k.lower() == part.lower()), None)
        if hit is None:
            return None
        cur = cur[hit]
    return cur


def as_text(v):
    if v is None:
        return ""
    if isinstance(v, (str, int, float)):
        return str(v).strip()
    if isinstance(v, dict):
        for k in TEXT_KEYS:
            hit = next((kk for kk in v if kk.lower() == k.lower()), None)
            if hit and as_text(v[hit]):
                return as_text(v[hit])
        return ""
    if isinstance(v, list):
        return ", ".join(t for t in (as_text(x) for x in v) if t)
    return ""


def pick(sources, name):
    for src in sources:
        for key in CANDIDATES[name]:
            val = getpath(src, key) if isinstance(src, dict) else None
            if as_text(val):
                return val
    return None


def extract_records(data):
    """Find the list of notices inside whatever envelope the API uses."""
    if isinstance(data, list):
        return [r for r in data if isinstance(r, dict)]
    if isinstance(data, dict):
        for k in LIST_KEYS:
            hit = next((kk for kk in data if kk.lower() == k), None)
            if hit is not None:
                inner = extract_records(data[hit])
                if inner:
                    return inner
    return []


def method_code(text):
    t = (text or "").lower()
    if "international" in t or re.search(r"\bicb\b", t):
        return "ICB"
    if "national" in t or re.search(r"\bncb\b", t):
        return "NCB"
    return None


def normalize(cfg, rec, detail=None):
    """Raw API record(s) -> flat dict. Returns None for non-construction notices."""
    src = [detail or {}, rec]
    d = {k: as_text(pick(src, k)) for k in CANDIDATES}
    cat = d["category"].lower()
    if cat and cfg.category_keywords and not any(k in cat for k in cfg.category_keywords):
        return None
    d["category_known"] = bool(cat)
    if not d["method"]:
        d["method"] = method_code(d["category"]) or ""
    if not d["location"]:
        parts = [as_text(pick(src, "location"))]
        for k in ("municipality", "district", "province"):
            parts.append(as_text(next((s.get(x) for s in src if isinstance(s, dict) for x in s if x.lower() == k), None)))
        d["location"] = ", ".join(p for p in parts if p)
    if not d["external_id"]:
        basis = "|".join([d["ifb_no"], d["entity"], d["title"], d["published"]])
        if not basis.strip("|"):
            return None
        d["external_id"] = "h-" + hashlib.sha1(basis.encode()).hexdigest()[:16]
    d["published_at"] = timeutil.iso(timeutil.parse(pick(src, "published")))
    d["deadline_at"] = timeutil.iso(timeutil.parse(pick(src, "deadline")))
    d["opening_at"] = timeutil.iso(timeutil.parse(pick(src, "opening")))
    d["notice_url"] = d["notice_url"] if d["notice_url"].startswith("http") else (
        urljoin(cfg.portal_base + "/", d["notice_url"]) if d["notice_url"] else
        cfg.notice_template.format(id=d["external_id"]))
    return d


def listing_hash(rec):
    return hashlib.sha256(json.dumps(rec, sort_keys=True, default=str).encode()).hexdigest()


def find_document_links(obj, base):
    """Walk the JSON for document links; rank ones that look like the merged bidding document."""
    found = []

    def walk(node):
        if isinstance(node, dict):
            strings = {k: v for k, v in node.items() if isinstance(v, str)}
            context = " ".join(f"{k} {v}" for k, v in strings.items()).lower()
            for k, v in strings.items():
                looks_link = v.startswith(("http://", "https://", "/")) and len(v) < 600
                keyish = re.search(r"url|link|path|href|file|download|document", k, re.I)
                if looks_link and (keyish or re.search(r"\.pdf|download|document|file", v, re.I)):
                    score = 3 if "merge" in context else 2 if "bidding" in context else 1 if "pdf" in context else 0
                    found.append((score, urljoin(base + "/", v), context[:160]))
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)

    walk(obj)
    return sorted(found, key=lambda x: -x[0])


class Portal:
    def __init__(self, cfg):
        self.cfg = cfg
        self.s = requests.Session()
        self.s.headers.update({"User-Agent": cfg.user_agent, "Accept": "application/json, application/pdf;q=0.9, */*;q=0.5"})
        self.s.max_redirects = 4
        self._last = 0.0
        self._robots = None

    # -- polite, read-only HTTP ------------------------------------------------------------------
    def _wait(self):
        gap = self.cfg.delay - (time.monotonic() - self._last)
        if gap > 0:
            time.sleep(gap)
        self._last = time.monotonic()

    def _allowed_by_robots(self, url):
        if self._robots is None:
            rp = urllib.robotparser.RobotFileParser()
            try:
                r = self.s.get(self.cfg.portal_base + "/robots.txt", timeout=self.cfg.timeout)
                body = r.text if r.status_code == 200 and not r.text.lstrip().startswith("<") else ""
                rp.parse(body.splitlines())
            except requests.RequestException:
                rp.parse([])
            self._robots = rp
        return self._robots.can_fetch(self.cfg.user_agent, url)

    def _get(self, url, params=None, stream=False):
        if not self._allowed_by_robots(url):
            raise PortalError(f"robots.txt disallows {url}")
        last = None
        for attempt in range(3):
            self._wait()
            try:
                r = self.s.get(url, params=params, timeout=self.cfg.timeout, stream=stream)
                if r.status_code in (429, 500, 502, 503, 504):
                    last = f"HTTP {r.status_code}"
                    time.sleep(2 ** attempt * 3)
                    continue
                if r.status_code >= 400:
                    raise PortalError(f"HTTP {r.status_code} for {url}")
                return r
            except requests.RequestException as e:
                last = str(e)[:150]
                time.sleep(2 ** attempt * 3)
        raise PortalError(f"Request failed for {url}: {last}")

    def get_json(self, url, params=None):
        r = self._get(url, params)
        try:
            return r.json()
        except ValueError:
            raise PortalError(f"{url} did not return JSON (the portal may have changed; run `python run.py probe`)")

    # -- notices ---------------------------------------------------------------------------------
    def iter_pages(self):
        cfg = self.cfg
        extra = dict(parse_qsl(cfg.extra_params))
        seen, page = set(), cfg.page_start
        for _ in range(cfg.max_list_pages):
            params = {cfg.page_param: page, cfg.size_param: cfg.page_size, **extra}
            recs = extract_records(self.get_json(cfg.portal_base + cfg.list_path, params))
            fresh = []
            for r in recs:
                rid = as_text(pick([r], "external_id")) or listing_hash(r)
                if rid not in seen:
                    seen.add(rid)
                    fresh.append(r)
            if not fresh:   # empty page, or the server ignored `page` and repeated itself
                return
            yield page, fresh
            page += 1

    def detail(self, external_id):
        try:
            data = self.get_json(self.cfg.portal_base + self.cfg.detail_path.format(id=external_id))
        except PortalError:
            return None
        if isinstance(data, dict):
            for k in ("data", "result", "tender"):
                if isinstance(data.get(k), dict):
                    return data[k]
        return data if isinstance(data, dict) else None

    def find_pdf_url(self, list_rec, detail_rec, external_id):
        links = find_document_links(detail_rec or {}, self.cfg.portal_base) + find_document_links(list_rec, self.cfg.portal_base)
        links.sort(key=lambda x: -x[0])
        if links and links[0][0] >= 1 and (len(links) == 1 or links[0][0] > links[1][0] or links[0][1] == links[1][1]):
            return links[0][1], links
        if self.cfg.pdf_template:
            return self.cfg.pdf_template.format(id=external_id), links
        return None, links

    # -- documents -------------------------------------------------------------------------------
    def host_ok(self, url):
        host = (urlparse(url).hostname or "").lower()
        return urlparse(url).scheme == "https" and any(host == h or host.endswith("." + h) for h in self.cfg.doc_hosts)

    def download_pdf(self, url):
        if not self.host_ok(url):
            raise PortalError(f"Refusing to download from a host that is not in ALLOWED_DOC_HOSTS: {urlparse(url).hostname}")
        r = self._get(url, stream=True)
        try:
            if not self.host_ok(r.url):
                raise PortalError("Download redirected to a host that is not allowed")
            limit = self.cfg.max_pdf_mb * 1024 * 1024
            buf = bytearray()
            for chunk in r.iter_content(65536):
                buf += chunk
                if len(buf) > limit:
                    raise PortalError(f"PDF larger than {self.cfg.max_pdf_mb} MB; skipped")
        finally:
            r.close()
        if not bytes(buf[:1024]).lstrip().startswith(b"%PDF"):
            raise PortalError("Link did not return a PDF file")
        return bytes(buf)
