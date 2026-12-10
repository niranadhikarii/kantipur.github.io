"""All dates are handled in Nepal time (UTC+05:45, no daylight saving)."""
import re
from datetime import datetime, timedelta, timezone

NPT = timezone(timedelta(hours=5, minutes=45), "NPT")

MONTHS = {m: i for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}


def now():
    return datetime.now(NPT)


def iso(dt):
    return dt.astimezone(NPT).isoformat(timespec="seconds") if dt else None


def now_iso():
    return iso(now())


def parse(value):
    """Portal timestamps -> aware NPT datetime, or None. Never guesses Bikram Sambat dates."""
    if value in (None, "", 0):
        return None
    try:
        if isinstance(value, (int, float)) or re.fullmatch(r"\d{10,13}", str(value).strip()):
            n = float(value)
            return datetime.fromtimestamp(n / 1000 if n > 1e11 else n, NPT)
        s = str(value).strip()
        try:
            dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        except ValueError:
            dt = None
            for f in ("%d-%m-%Y %H:%M:%S", "%d-%m-%Y %H:%M", "%d-%m-%Y", "%d/%m/%Y %H:%M", "%Y/%m/%d %H:%M", "%Y/%m/%d"):
                try:
                    dt = datetime.strptime(s, f)
                    break
                except ValueError:
                    pass
        if dt is None or dt.year > 2060 or dt.year < 1990:   # >2060 is a Bikram Sambat year
            return None
        return dt.astimezone(NPT) if dt.tzinfo else dt.replace(tzinfo=NPT)
    except (ValueError, OverflowError, OSError):
        return None


def fmt(iso_str, with_time=True):
    dt = parse(iso_str)
    if not dt:
        return ""
    return dt.strftime("%d %b %Y, %H:%M NPT" if with_time else "%d %b %Y")


def status(deadline_iso, closing_hours, now_dt=None):
    """open | closing | passed | unknown, judged in Nepal time."""
    dl = parse(deadline_iso)
    if not dl:
        return "unknown"
    now_dt = now_dt or now()
    if dl <= now_dt:
        return "passed"
    return "closing" if dl - now_dt <= timedelta(hours=closing_hours) else "open"


def remaining(deadline_iso, now_dt=None):
    dl = parse(deadline_iso)
    if not dl:
        return ""
    delta = dl - (now_dt or now())
    secs = int(abs(delta.total_seconds()))
    d, h = secs // 86400, (secs % 86400) // 3600
    txt = f"{d}d {h}h" if d else f"{h}h {(secs % 3600) // 60}m"
    return f"{txt} left" if delta.total_seconds() > 0 else f"{txt} ago"
