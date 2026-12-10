import os
import sqlite3

SCHEMA = """
CREATE TABLE IF NOT EXISTS bids(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  external_id TEXT NOT NULL UNIQUE,          -- Bolpatra's own id: one row per notice, ever
  ifb_no TEXT, title TEXT, entity TEXT, category TEXT,
  published_at TEXT, deadline_at TEXT, opening_at TEXT,
  notice_url TEXT, pdf_url TEXT,
  listing_hash TEXT, listing_json TEXT,
  fields TEXT,                                -- JSON: every displayed field with status/page/snippet
  pdf_fields TEXT,                            -- JSON: raw PDF extraction (kept so listing changes can re-merge)
  f_method TEXT, f_envelope TEXT, f_location TEXT, f_cost REAL,
  review_count INTEGER DEFAULT 0, review_fields TEXT, search_text TEXT,
  pdf_state TEXT DEFAULT 'pending',           -- pending|done|scanned|failed|no_link
  pdf_error TEXT, pdf_sha256 TEXT, pdf_pages INTEGER, pdf_checked_at TEXT, pdf_attempts INTEGER DEFAULT 0,
  first_seen_at TEXT, last_seen_at TEXT, updated_at TEXT, change_log TEXT
);
CREATE INDEX IF NOT EXISTS ix_bids_deadline ON bids(deadline_at);
CREATE INDEX IF NOT EXISTS ix_bids_published ON bids(published_at);
CREATE INDEX IF NOT EXISTS ix_bids_pdf ON bids(pdf_state);
CREATE TABLE IF NOT EXISTS sync_runs(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  started_at TEXT, finished_at TEXT, trigger TEXT, mode TEXT, status TEXT,
  listed INTEGER DEFAULT 0, new_count INTEGER DEFAULT 0, updated_count INTEGER DEFAULT 0,
  pdf_done INTEGER DEFAULT 0, pdf_failed INTEGER DEFAULT 0, message TEXT
);
"""


def connect(path):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    conn = sqlite3.connect(path, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=30000")
    return conn


def init(path):
    conn = connect(path)
    conn.executescript(SCHEMA)
    conn.commit()
    conn.close()
