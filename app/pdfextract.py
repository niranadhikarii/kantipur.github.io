"""Extract bid details from a merged bidding-document PDF.

Design rules
  * Rule-based only. There is no AI/LLM and nothing in the PDF is ever executed or obeyed:
    text is matched against fixed patterns and stored as data.
  * Never guess. A value is "ok" only when exactly one distinct value is found in running text.
    Missing, conflicting, table-only or scanned-page values become "review" (Needs manual review),
    with candidates, page numbers and snippets so you can check them quickly.
  * Amounts are classified by the nearest preceding label (or table column header), so a bid
    security, document fee, turnover or experience amount is never reported as the contract amount.
"""
import io
import re

from . import timeutil

# --------------------------------------------------------------------------- reading the PDF
SPACE = re.compile(r"\s+")
NO_TEXT_CHARS = 40


def flatten(t):
    return SPACE.sub(" ", t or "").strip()


class PdfDoc:
    def __init__(self, data, max_pages=600):
        self.pages, self.no_text, self.total = [], [], 0
        self._tables_cache = {}
        try:
            import fitz  # PyMuPDF (fast) if installed
            self._kind, self._doc = "fitz", fitz.open(stream=data, filetype="pdf")
            self.total = len(self._doc)
            for i in range(min(self.total, max_pages)):
                t = self._doc[i].get_text("text") or ""
                self.pages.append(flatten(t))
                self.no_text.append(len(t.strip()) < NO_TEXT_CHARS)
        except ImportError:
            import pdfplumber
            self._kind, self._doc = "plumber", pdfplumber.open(io.BytesIO(data))
            self.total = len(self._doc.pages)
            for i in range(min(self.total, max_pages)):
                t = self._doc.pages[i].extract_text() or ""
                self.pages.append(flatten(t))
                self.no_text.append(len(t.strip()) < NO_TEXT_CHARS)

    def tables(self, i):
        if i not in self._tables_cache:
            try:
                if self._kind == "fitz":
                    out = [t.extract() for t in self._doc[i].find_tables().tables]
                else:
                    out = self._doc.pages[i].extract_tables()
            except Exception:
                out = []
            self._tables_cache[i] = [[[flatten(c or "") for c in row] for row in tb] for tb in out]
        return self._tables_cache[i]

    def close(self):
        try:
            self._doc.close()
        except Exception:
            pass


# --------------------------------------------------------------------------- amounts
NUM = r"\d{1,3}(?:,\d{2,3})+(?:\.\d+)?|\d+(?:\.\d+)?"
UNIT = r"(?P<unit>\s*(?:million|billion|crores?|lakhs?|lacs?|thousand|arba)\b)?"
CUR1 = r"(?P<cur>NRs?\.?|Rs\.?|NPR|USD|US\$|EUR|INR|रु\.?|\$|€)"
CUR2 = r"(?P<cur>Nepalese\s+Rupees?|Nepali\s+Rupees?|NPR|NRs?\.?|Rs\.?)"
AMT1 = re.compile(rf"(?<![A-Za-z]){CUR1}\s*(?P<num>{NUM}){UNIT}(?:\s*/-)?", re.I)
AMT2 = re.compile(rf"(?<![\d,.])(?P<num>{NUM}){UNIT}\s*(?:\([^)]{{0,80}}\)\s*)?{CUR2}(?![A-Za-z])", re.I)
MULT = {"million": 1e6, "billion": 1e9, "crore": 1e7, "crores": 1e7, "lakh": 1e5, "lakhs": 1e5,
        "lac": 1e5, "lacs": 1e5, "thousand": 1e3, "arba": 1e9}


def cur_code(c):
    c = c.lower().replace(".", "").replace(" ", "")
    if c in ("nr", "nrs", "rs", "npr", "रु") or c.startswith(("nepal",)):
        return "NPR"
    return {"us$": "USD", "$": "USD", "usd": "USD", "eur": "EUR", "€": "EUR", "inr": "INR"}.get(c, c.upper())


def scan_amounts(flat):
    found = []
    for rx in (AMT1, AMT2):
        for m in rx.finditer(flat):
            unit = (m.group("unit") or "").strip().lower()
            try:
                value = float(m.group("num").replace(",", "")) * MULT.get(unit, 1)
            except ValueError:
                continue
            text = re.sub(r"\s*/-$", "", m.group(0).strip())
            found.append({"s": m.start(), "e": m.end(), "text": text, "cur": cur_code(m.group("cur")), "value": value})
    found.sort(key=lambda a: (a["s"], -(a["e"] - a["s"])))
    out, end = [], -1
    for a in found:
        if a["s"] >= end:
            out.append(a)
            end = a["e"]
    return out


CLASSES = {
    "bs_validity": r"validity\s+(?:period\s+)?of\s+(?:the\s+)?bid\s+security|bid\s+security\s+validity",
    "bid_security": r"bid\s+security|tender\s+security|bid\s+guarantee",
    "doc_cost": r"cost\s+of\s+(?:the\s+)?(?:bid(?:ding)?\s+)?documents?|non-?\s?refundable\s+fee|price\s+of\s+(?:the\s+)?bid(?:ding)?\s+documents?|document\s+fee",
    "aaact": r"average\s+annual\s+(?:construction\s+)?turnover|\bAAACT\b|annual\s+turnover|\bturnover\b",
    "experience": r"similar\s+(?:nature|works?|contracts?|construction|projects?)|work\s+experience|\bexperience\b|satisfactorily\s+(?:and\s+substantially\s+)?completed",
    "contract_amount": r"estimated\s+(?:contract\s+)?(?:cost|amount|value|price)|cost\s+estimate|engineer'?s\s+estimate|contract\s+(?:amount|price|value)|approved\s+budget",
    "other": r"performance\s+(?:security|guarantee)|advance\s+payment|liquidated\s+damages|retention|insurance|bank\s+guarantee|line\s+of\s+credit|liquid\s+assets|cash\s+flow|\bvat\b|penalty|per\s+day",
}
CLS = {k: re.compile(v, re.I) for k, v in CLASSES.items()}
TARGET = {"contract_amount", "bid_security", "aaact", "experience"}
LABELS = {"bid_security": "Bid security", "contract_amount": "Estimated cost / contract amount",
          "aaact": "AAACT", "experience": "Experience-related"}


def classify_text(flat, a):
    before = flat[max(0, a["s"] - 220):a["s"]]
    best, pos, lab = None, -1, None
    for k, rx in CLS.items():
        last = None
        for m in rx.finditer(before):
            last = m
        if last and last.start() > pos:
            best, pos, lab = k, last.start(), last.group(0)
    if best:
        return best, lab
    after = flat[a["e"]:a["e"] + 70]
    first = None
    for k, rx in CLS.items():
        m = rx.search(after)
        if m and (first is None or m.start() < first[0]):
            first = (m.start(), k, m.group(0))
    return (first[1], first[2]) if first else (None, None)


def classify_header(cell):
    for k, rx in CLS.items():
        if rx.search(cell):
            return k
    return None


def snip(flat, s, e, pad=90):
    return ("…" if s > pad else "") + flat[max(0, s - pad):e + pad // 2].strip() + "…"


def collect_candidates(doc):
    """Amount candidates per class: [{cls, a, page, q, lab, via}]. Table cells are mapped by column header."""
    cands = []
    for i, flat in enumerate(doc.pages):
        if not flat:
            continue
        amts = scan_amounts(flat)
        if not amts:
            continue
        wants = any(classify_text(flat, a)[0] in TARGET for a in amts) or CLS["bs_validity"].search(flat)
        tables = doc.tables(i) if wants else []
        cells = {c for tb in tables for row in tb for c in row if c}
        for a in amts:
            cls, lab = classify_text(flat, a)
            if cls and not any(a["text"] in c for c in cells):
                cands.append({"cls": cls, "a": a, "page": i + 1, "q": snip(flat, a["s"], a["e"]), "lab": lab, "via": "text"})
        for tb in tables:
            cands += table_candidates(tb, i + 1)
    return cands


def table_candidates(tb, page):
    out = []
    for r, row in enumerate(tb):
        heads = {c: classify_header(cell) for c, cell in enumerate(row) if cell and len(cell) < 140}
        heads = {c: k for c, k in heads.items() if k}
        for c, k in heads.items():                      # header row: value cells are below
            for below in tb[r + 1:r + 4]:
                if c < len(below) and below[c]:
                    out += _cell_cands(below[c], k, page, row[c])
        if row and len(row) > 1 and row[0] and classify_header(row[0]) and len(row[0]) < 140:   # label | value
            for cell in row[1:]:
                out += _cell_cands(cell, classify_header(row[0]), page, row[0])
    return out


def _cell_cands(cell, cls, page, label):
    res = [{"cls": cls, "a": a, "page": page, "q": f"Table — {label}: {cell}"[:260], "lab": label, "via": "table"}
           for a in scan_amounts(cell)]
    if cls == "bs_validity" and cell.strip():
        res.append({"cls": cls, "a": None, "txt": cell.strip(), "page": page, "q": f"Table — {label}: {cell}"[:260], "lab": label, "via": "table"})
    return res


# --------------------------------------------------------------------------- field helpers
def review(note, cands=None, extra=None):
    f = {"v": None, "s": "review", "src": "pdf", "p": None, "q": None, "n": note, "cands": cands or []}
    f.update(extra or {})
    return f


def ok(v, page=None, q=None, note=None, lab=None, **extra):
    f = {"v": v, "s": "ok", "src": "pdf", "p": page, "q": q, "n": note, "lab": lab, "cands": []}
    f.update(extra)
    return f


def cand_view(c):
    txt = c["a"]["text"] if c.get("a") else c.get("txt", "")
    suffix = " (in a table)" if c["via"] == "table" else ""
    return {"v": txt + suffix, "p": c["page"], "q": c["q"], "lab": c.get("lab")}


def amount_field(cands, missing_note, label=None):
    if not cands:
        return review(missing_note)
    keyed = {(c["a"]["cur"], round(c["a"]["value"], 2)) for c in cands}
    first = cands[0]
    views = [cand_view(c) for c in cands[:6]]
    if len(keyed) == 1 and all(c["via"] == "text" for c in cands):
        a = first["a"]
        return ok(a["text"], first["page"], first["q"], lab=label or first["lab"], num=a["value"], cur=a["cur"],
                  note=None if len(cands) == 1 else f"Same value stated {len(cands)} times (pages {', '.join(str(c['page']) for c in cands[:6])})")
    why = "Found inside a table — check the PDF page" if len(keyed) == 1 else f"{len(keyed)} different values found — confirm which applies"
    return review(why, views)


def first_pages(doc, n=12):
    return range(min(n, len(doc.pages)))


# --------------------------------------------------------------------------- dates
MON = r"(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|Aug(?:ust)?|Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)"
DATE = (rf"(?:\d{{1,2}}(?:st|nd|rd|th)?[\s\-/,.]*{MON}[\s\-/,.]*\d{{4}}|{MON}\.?\s+\d{{1,2}}(?:st|nd|rd|th)?,?\s+\d{{4}}"
        rf"|\d{{4}}[-/.]\d{{1,2}}[-/.]\d{{1,2}}|\d{{1,2}}[-/.]\d{{1,2}}[-/.]\d{{4}})")
TIME = r"(?:\d{1,2}\s*[:.]\s*\d{2}(?::\d{2})?\s*(?:[AaPp]\.?[Mm]\.?|hours|hrs\.?|noon)?|\d{1,2}\s*[AaPp]\.?[Mm]\.?|12\s*noon|noon)"
OPEN_LABEL = re.compile(r"bid\s+opening|opening\s+of\s+(?:the\s+)?bids?|bids?\s+(?:shall|will)\s+be\s+opened", re.I)
DATE_RX, TIME_RX = re.compile(DATE, re.I), re.compile(TIME, re.I)


def parse_stated(date_s, time_s):
    """-> (iso|None, note|None). Bikram Sambat and ambiguous day/month dates are NOT converted."""
    d = date_s.strip()
    m = re.match(r"(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})$", d)
    y = mo = day = None
    if m:
        y, mo, day = int(m[1]), int(m[2]), int(m[3])
    elif (m := re.match(r"(\d{1,2})[-/.](\d{1,2})[-/.](\d{4})$", d)):
        a, b, y = int(m[1]), int(m[2]), int(m[3])
        if a <= 12 and b <= 12 and a != b:
            return None, f"Day/month order is ambiguous in '{d}'"
        day, mo = (a, b) if b <= 12 else (b, a)
    elif (m := re.match(rf"(\d{{1,2}})(?:st|nd|rd|th)?[\s\-/,.]*({MON})[a-z]*[\s\-/,.]*(\d{{4}})$", d, re.I)):
        day, mo, y = int(m[1]), timeutil.MONTHS[m[2][:3].lower()], int(m[3])
    elif (m := re.match(rf"({MON})[a-z]*\.?\s+(\d{{1,2}})(?:st|nd|rd|th)?,?\s+(\d{{4}})$", d, re.I)):
        mo, day, y = timeutil.MONTHS[m[1][:3].lower()], int(m[2]), int(m[3])
    if y is None:
        return None, f"Could not read date '{d}'"
    if y > 2060:
        return None, f"'{d}' looks like a Bikram Sambat date; not converted"
    hh = mm = 0
    if time_s:
        t = time_s.lower()
        if "noon" in t:
            hh = 12
        else:
            tm = re.match(r"(\d{1,2})\s*(?:[:.]\s*(\d{2}))?", t)
            hh, mm = int(tm[1]), int(tm[2] or 0)
            if "pm" in t.replace(".", "") and hh < 12:
                hh += 12
            if "am" in t.replace(".", "") and hh == 12:
                hh = 0
    try:
        from datetime import datetime
        return timeutil.iso(datetime(y, mo, day, hh, mm, tzinfo=timeutil.NPT)), None
    except ValueError:
        return None, f"Invalid date '{d}'"


# --------------------------------------------------------------------------- sentences
ABBR = re.compile(r"\b(NRs|Rs|No|Nos|i\.e|e\.g|etc|Sl|approx|Max|Min|Ltd|Pvt)\.", re.I)
NUMWORD = r"(?:\d+|one|two|three|four|five|six|seven|eight|nine|ten|twelve|fifteen)"


def sentences(flat):
    t = ABBR.sub(lambda m: m.group(1) + "\u2024", flat)
    return [s.replace("\u2024", ".").strip() for s in re.split(r"(?<=[.;])\s+(?=[A-Z(\[])", t) if len(s.strip()) > 25]


def sentence_field(doc, test, missing_note, max_len=320):
    hits = []   # (page, sentence)
    for i, flat in enumerate(doc.pages):
        for s in sentences(flat):
            if test(s):
                hits.append((i + 1, s[:max_len]))
    if not hits:
        return review(missing_note)
    early = [h for h in hits if h[0] <= 12] or hits
    distinct = {re.sub(r"\W+", "", s.lower()) for _, s in early}
    views = [{"v": s, "p": p, "q": s, "lab": None} for p, s in early[:3]]
    if len(distinct) == 1:
        p, s = early[0]
        extra = {}
        amts = scan_amounts(s)
        if amts:
            extra["amounts"] = [{"label": "Amount stated in this requirement", "text": a["text"]} for a in amts]
        later = len({re.sub(r"\W+", "", x.lower()) for _, x in hits}) - 1
        note = "Sentence quoted as written." + (f" {later} other differing statement(s) appear elsewhere; check the qualification criteria." if later > 0 else "")
        return ok(s, p, s, note=note, **extra)
    return review(f"{len(distinct)} different statements found — confirm which applies", views)


def is_similar(s):
    return bool(re.search(r"\bsimilar\b", s, re.I) and re.search(r"contracts?|works?|projects?|construction|nature|size", s, re.I)
                and re.search(rf"{NUMWORD}|minimum|at least|each", s, re.I) and re.search(r"experience|completed|executed|contracts?", s, re.I))


def is_experience(s):
    return bool(re.search(r"\bexperience\b", s, re.I) and re.search(rf"{NUMWORD}\s*(?:\(\d+\)\s*)?\+?\s*years?", s, re.I)
                and not re.search(r"\bsimilar\b", s, re.I) and re.search(r"construction|contract|works?|general|work\s+experience", s, re.I))


def _scan(doc, pattern, keyfn, early=12):
    """First match per distinct key, looking at the first `early` pages and only widening if nothing was found."""
    rx = re.compile(pattern, re.I)
    for pages in (range(min(early, len(doc.pages))), range(early, len(doc.pages))):
        found = {}
        for i in pages:
            for m in rx.finditer(doc.pages[i]):
                found.setdefault(keyfn(m), (i + 1, snip(doc.pages[i], m.start(), m.end())))
        if found:
            return found
    return {}


VALID_DAYS = re.compile(r"(?P<p>valid(?:ity)?[^.;]{0,160}?\b\d{1,3}\s*(?:\([^)]{0,30}\)\s*)?days\b[^.;]{0,100}(?:\(\s*i\.?e\.?[^)]*\))?)", re.I)
BID_VALIDITY = re.compile(r"bid\s+validity|validity\s+period\s+of\s+(?:the\s+)?bid\b(?!\s+security)", re.I)


def _validity_field(doc, cands, missing_note):
    vals, seen = [], set()
    for i, flat in enumerate(doc.pages):
        for s in sentences(flat):
            bs = re.search(r"bid\s+security", s, re.I)
            if not bs:
                continue
            after = s[bs.end():]
            vm = VALID_DAYS.search(after)
            if vm and not (BID_VALIDITY.search(after[:vm.start()]) and "beyond" not in vm["p"].lower()):
                key = tuple(re.findall(r"\d+", vm["p"])[:1])
                if key not in seen:
                    seen.add(key)
                    vals.append({"v": vm["p"].strip(), "p": i + 1, "q": s[:300], "via": "text"})
                continue
            dm = re.search(r"valid(?:ity)?[^.;]{0,80}?(" + DATE + ")", after, re.I)
            if dm and "days" not in after[:dm.start()].lower() and ("d", dm[1].lower()) not in seen:
                seen.add(("d", dm[1].lower()))
                vals.append({"v": f"until {dm[1]}", "p": i + 1, "q": s[:300], "via": "text"})
    vals += [{"v": c["txt"], "p": c["page"], "q": c["q"], "via": "table"} for c in cands if c["cls"] == "bs_validity" and c.get("txt")]
    if not vals:
        return review(missing_note)
    if len({re.sub(r"\W+", "", v["v"].lower()) for v in vals}) == 1 and vals[0]["via"] == "text":
        return ok(vals[0]["v"], vals[0]["p"], vals[0]["q"], lab="Bid security validity")
    return review("Multiple, or table-only, statements — confirm which applies",
                  [{"v": v["v"] + (" (in a table)" if v["via"] == "table" else ""), "p": v["p"], "q": v["q"], "lab": "Bid security validity"} for v in vals[:4]])


# --------------------------------------------------------------------------- main
def extract(data, max_pages=600):
    doc = PdfDoc(data, max_pages)
    try:
        return _extract(doc)
    finally:
        doc.close()


def _extract(doc):
    n = len(doc.pages)
    no_text_pages = [i + 1 for i, b in enumerate(doc.no_text) if b]
    if n == 0 or len(no_text_pages) >= 0.5 * n:
        note = "PDF is mostly scanned/image-only (no text layer); OCR is not enabled — read the PDF directly"
        names = ["project", "location", "contract_amount", "procurement_method", "envelope", "opening_date", "aaact",
                 "min_experience", "similar_work", "bid_security_amount", "bid_security_validity"]
        return {"state": "scanned", "pages": doc.total, "no_text_pages": no_text_pages, "fields": {k: review(note) for k in names}}

    gap = ""
    if no_text_pages:
        gap = f" {len(no_text_pages)} page(s) have no text layer (e.g. p. {', '.join(map(str, no_text_pages[:8]))}); the value may be on one of them."

    def miss(what):
        return f"{what} not found in the PDF text.{gap}"

    F = {}
    cands = collect_candidates(doc)
    by = lambda k: [c for c in cands if c["cls"] == k and c["a"]]

    # contract amount / estimated cost (kept apart from bid security, AAACT, experience, document fee)
    F["contract_amount"] = amount_field(by("contract_amount"), miss("Contract amount / estimated cost"))
    F["aaact"] = amount_field(by("aaact"), miss("AAACT (average annual construction turnover)"), label="AAACT")
    bs = by("bid_security")
    F["bid_security_amount"] = amount_field(bs, miss("Bid security amount"), label="Bid security")
    if not bs:
        for i, flat in enumerate(doc.pages):
            m = re.search(r"bid\s+security[^.]{0,160}?(\d+(?:\.\d+)?\s*(?:%|per\s?cent))", flat, re.I)
            if m:
                F["bid_security_amount"] = review("Bid security is stated as a percentage, not an amount",
                                                  [{"v": m.group(1), "p": i + 1, "q": snip(flat, m.start(), m.end()), "lab": "Bid security"}])
                break

    # bid security validity
    F["bid_security_validity"] = _validity_field(doc, cands, miss("Bid security validity period"))

    # experience
    F["min_experience"] = sentence_field(doc, is_experience, miss("Minimum work-experience requirement"))
    F["similar_work"] = sentence_field(doc, is_similar, miss("Similar-work requirement"))
    # (amounts found inside experience sentences are shown separately as 'Amount stated in this requirement')

    # procurement method / envelope procedure (cover pages and IFB first, then the rest)
    meth = _scan(doc, r"(National|International)\s+Competitive\s+Bidding(?:\s*\((NCB|ICB)\))?",
                 lambda m: "NCB" if m[1].lower() == "national" else "ICB")
    env = _scan(doc, r"(?:single[\s\-–:]*stage[\s\-–:,]*)?(single|one|two)[\s\-–]*envelope",
                lambda m: ("Two-Envelope" if m[1].lower() == "two" else "Single-Envelope", bool(re.search(r"stage", m.group(0), re.I))))
    if len(meth) == 1:
        (code, (p, q)), = meth.items()
        F["procurement_method"] = ok({"NCB": "National Competitive Bidding (NCB)", "ICB": "International Competitive Bidding (ICB)"}[code], p, q, code=code)
    else:
        F["procurement_method"] = review(miss("Procurement method") if not meth else "Both NCB and ICB wording found — confirm",
                                         [{"v": k, "p": v[0], "q": v[1], "lab": None} for k, v in meth.items()])
    kinds = {k[0] for k in env}
    if len(kinds) == 1:
        kind = next(iter(kinds))
        key = next(k for k in env if k[0] == kind)
        p, q = env[key]
        staged = any(k[1] for k in env)
        F["envelope"] = ok(("Single-Stage: " if staged else "") + kind, p, q, kind=kind)
    else:
        F["envelope"] = review(miss("Envelope procedure") if not env else "Both single- and two-envelope wording found — confirm which applies",
                               [{"v": k[0], "p": v[0], "q": v[1], "lab": None} for k, v in env.items()])

    # bid opening date
    dates = []
    for i, flat in enumerate(doc.pages):
        for m in OPEN_LABEL.finditer(flat):
            seg = flat[m.end():m.end() + 260]
            dm = DATE_RX.search(seg)
            if dm:
                tm = TIME_RX.search(seg[dm.end():dm.end() + 45]) or TIME_RX.search(seg[max(0, dm.start() - 30):dm.start()])
                iso, why = parse_stated(dm[0], tm[0] if tm else None)
                dates.append({"iso": iso, "raw": dm[0] + (f" {tm[0]}" if tm else ""), "why": why, "p": i + 1, "q": snip(flat, m.start(), m.end() + dm.end())})
    distinct = {d["iso"] or d["raw"].lower() for d in dates}
    if not dates:
        F["opening_date"] = review(miss("Bid opening date"))
    elif len(distinct) == 1 and dates[0]["iso"]:
        F["opening_date"] = ok(dates[0]["iso"], dates[0]["p"], dates[0]["q"], is_date=True)
    else:
        note = "; ".join(sorted({d["why"] for d in dates if d["why"]})) or f"{len(distinct)} different dates found"
        F["opening_date"] = review(note, [{"v": d["raw"], "p": d["p"], "q": d["q"], "lab": None} for d in dates[:4]])

    # project name (cover) and project location
    for i in first_pages(doc, 4):
        m = re.search(r"procurement\s+of\s+(.{8,220}?)\s+(?:National|International)\s+Competitive|procurement\s+of\s+(.{8,220}?)\s+Single[\s\-–]*Stage", doc.pages[i], re.I)
        if m:
            F["project"] = ok((m[1] or m[2]).strip(" :-–"), i + 1, snip(doc.pages[i], m.start(), m.end()))
            break
    else:
        F["project"] = review(miss("Project name"))
    locs = []
    lrx = re.compile(r"(?:project\s+location|location\s+of\s+(?:the\s+)?(?:project|works|site)|site\s+location|place\s+of\s+works?)\s*[:\-–]\s*(?P<v>[^.;|]{3,100})", re.I)
    for i, flat in enumerate(doc.pages):
        for m in lrx.finditer(flat):
            locs.append({"v": m["v"].strip(" ,:-"), "p": i + 1, "q": snip(flat, m.start(), m.end())})
    if len({x["v"].lower() for x in locs}) == 1:
        F["location"] = ok(locs[0]["v"], locs[0]["p"], locs[0]["q"])
    else:
        F["location"] = review(miss("Project location") if not locs else "Different locations stated — confirm",
                               [{"v": x["v"], "p": x["p"], "q": x["q"], "lab": None} for x in locs[:4]])
    return {"state": "done", "pages": doc.total, "no_text_pages": no_text_pages, "fields": F}
