"""Settings come from environment variables / a local .env file. They are read on the
server only and are never passed to templates or JavaScript."""
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _load_dotenv():
    p = ROOT / ".env"
    if not p.exists():
        return
    for line in p.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


def _s(k, d=""):
    return os.environ.get(k, d)


def _i(k, d):
    try:
        return int(os.environ.get(k, d))
    except ValueError:
        return int(d)


def _f(k, d):
    try:
        return float(os.environ.get(k, d))
    except ValueError:
        return float(d)


def _l(k, d=""):
    return [x.strip() for x in _s(k, d).split(",") if x.strip()]


class Config:
    def __init__(self):
        _load_dotenv()
        self.host = _s("HOST", "127.0.0.1")
        self.port = _i("PORT", 8000)
        self.allowed_hosts = [h.lower() for h in _l("ALLOWED_HOSTS", "localhost,127.0.0.1,[::1]")]
        self.allowed_networks = _l("ALLOWED_NETWORKS")
        db = Path(_s("DB_PATH", "data/bids.sqlite3"))
        self.db_path = str(db if db.is_absolute() else ROOT / db)

        self.sync_interval = _i("SYNC_INTERVAL_MINUTES", 60)
        self.closing_hours = _i("CLOSING_SOON_HOURS", 72)
        self.max_pdf_per_run = _i("MAX_PDF_PER_RUN", 20)
        self.pdf_recheck_hours = _i("PDF_RECHECK_HOURS", 24)
        self.max_list_pages = _i("MAX_LIST_PAGES", 300)
        self.early_stop_pages = _i("EARLY_STOP_PAGES", 2)

        self.portal_base = _s("PORTAL_BASE", "https://bolpatra.gov.np").rstrip("/")
        self.list_path = _s("LIST_PATH", "/api/v1/tenders")
        self.detail_path = _s("DETAIL_PATH", "/api/v1/tenders/{id}")
        self.page_param = _s("LIST_PAGE_PARAM", "page")
        self.size_param = _s("LIST_SIZE_PARAM", "pageSize")
        self.page_start = _i("LIST_PAGE_START", 1)
        self.page_size = _i("LIST_PAGE_SIZE", 50)
        self.extra_params = _s("LIST_EXTRA_PARAMS")
        self.category_keywords = [k.lower() for k in _l("CATEGORY_KEYWORDS", "works,construction,निर्माण")]
        self.notice_template = _s("NOTICE_URL_TEMPLATE", "https://bolpatra.gov.np/projects/{id}")
        self.pdf_template = _s("PDF_URL_TEMPLATE")
        self.doc_hosts = [h.lower() for h in _l("ALLOWED_DOC_HOSTS", "bolpatra.gov.np")]
        self.delay = _f("REQUEST_DELAY_SECONDS", "1.0")
        self.timeout = _i("REQUEST_TIMEOUT", 45)
        self.user_agent = _s("USER_AGENT", "PersonalBidTracker/1.0 (personal, low-volume, read-only)")
        self.max_pdf_mb = _i("MAX_PDF_MB", 80)
        self.max_pdf_pages = _i("MAX_PDF_PAGES", 600)
        self.ui_page_size = _i("UI_PAGE_SIZE", 40)
