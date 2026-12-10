# Bolpatra construction-bid tracker (personal, single user)

Collects construction ("Works") notices from Nepal's Bolpatra e-GP portal, reads each notice's merged bidding PDF,
stores everything in a local SQLite database and shows it in a searchable, filterable dashboard.
No sign-in, no registration, no multi-user features. **Read-only**: it never logs in to or submits anything on Bolpatra.

> **Read this first — one-time check needed.** Bolpatra was rebuilt in late 2026 and publishes no API documentation.
> The endpoints in `.env.example` come from an unofficial third-party description and could not be tested live while this
> project was written. Step 3 below (`probe`) shows what the portal really returns; adjust `.env` / `CANDIDATES` in
> `app/portal.py` until the probe output looks right. Also confirm Bolpatra's terms allow automated reading; the collector is
> deliberately gentle (1 request/second, hourly, honours robots.txt, identifies itself).

## 1. Setup (Python 3.10+)
```bash
cd bolpatra-tracker
python3 -m venv .venv && source .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env                                     # edit if needed
```
## 2. Run
```bash
python run.py            # open http://127.0.0.1:8000 ; first sync starts ~20 s after launch
```
## 3. Verify the portal connection
```bash
python run.py probe
```
It prints the raw JSON shape, how each field was understood (blank = not recognised), and which link was chosen as the
merged bidding PDF. Fix mismatches in `.env` (`LIST_PATH`, `LIST_PAGE_PARAM`, `LIST_SIZE_PARAM`, `CATEGORY_KEYWORDS`,
`NOTICE_URL_TEMPLATE`, `PDF_URL_TEMPLATE`) or in `CANDIDATES` (field-name lists) in `app/portal.py`. Then:
```bash
python run.py sync --full --pdf-limit 30     # first fill; PDFs are read in batches (MAX_PDF_PER_RUN per sync)
```
The dashboard shows how many PDFs are still waiting; old/expired notices are back-filled over successive syncs.

## What it does
* **Schedule:** every `SYNC_INTERVAL_MINUTES` (default 60). **Refresh now** = quick sync; **Full re-scan** = re-reads the whole list.
  Incremental syncs stop after 2 pages with no changes (assumes newest-first order; use Full re-scan if in doubt).
* **One record per notice** (unique Bolpatra id). Changed deadlines/titles/etc. update the same record and are written to its
  change history; a changed PDF is flagged as a possible addendum. Expired bids are never deleted.
* **Status** (Open / Closing soon [≤ `CLOSING_SOON_HOURS`] / Deadline passed) is computed live in Nepal time (UTC+05:45).
* **PDF extraction** is rule-based (no AI): envelope procedure (single/two), method, opening date, estimated cost/contract amount,
  AAACT, minimum experience, similar-work requirement, bid-security amount and validity. Each amount is classified by the nearest
  label or table column header so **bid security, document fee, AAACT, experience amounts and contract amount are never mixed**.
  Stated currency/units are kept verbatim (e.g. `NRs. 3.5 crore`).
* **Needs manual review** is shown (with candidates, PDF page and source link) when a value is missing, conflicting, found
  only inside a table, on a scanned/image-only page, written as a percentage, or a Bikram Sambat / ambiguous date (never converted).
  Text inside PDFs is data only; it is matched, stored and HTML-escaped, never followed as an instruction.
* **Not included:** OCR for scanned PDFs, Bikram Sambat conversion, bid submission.

## Keeping it private (no sign-in screen)
Access control is the network, not a login page:
* Default `HOST=127.0.0.1`: only this computer can open it.
* Requests with an unexpected `Host` header are rejected (`ALLOWED_HOSTS`), and refresh calls must come from the site itself.
* Optional `ALLOWED_NETWORKS` (CIDR list) adds an IP allow-list.
* The database path and all settings live only in `.env` on the server; nothing is sent to the browser (SQLite needs no password).
* **Do not** expose it to the public internet. For phone access use a private network such as Tailscale:
  `tailscale serve --bg 8000` (never `funnel`), then add your `<machine>.<tailnet>.ts.net` name to `ALLOWED_HOSTS`.

## Deploy (always-on Linux box / VPS / Raspberry Pi)
`/etc/systemd/system/bidtracker.service`:
```ini
[Unit]
Description=Bid tracker
After=network-online.target
[Service]
User=YOURUSER
WorkingDirectory=/home/YOURUSER/bolpatra-tracker
ExecStart=/home/YOURUSER/bolpatra-tracker/.venv/bin/python run.py
Restart=always
[Install]
WantedBy=multi-user.target
```
`sudo systemctl enable --now bidtracker`. Run **one** copy only (it hosts the scheduler). Back up `data/bids.sqlite3`.
Tests: `pip install reportlab && python -m unittest discover -s tests -t .`

**Always verify extracted values, deadlines and addenda against the original Bolpatra notice and the bidding PDF.**
