"""Shared helpers: exact money, dates, names, table files. Standard library only."""
import calendar
import csv
import datetime as dt
import difflib
import json
import os
import re
from decimal import Decimal, ROUND_HALF_UP, InvalidOperation

CENT = Decimal("0.01")
MONTHS = {m.lower(): i for i, m in enumerate(calendar.month_name) if m}
MONTHS.update({m.lower(): i for i, m in enumerate(calendar.month_abbr) if m})
MONTHS["sept"] = 9
MONTH_RE = (r"(?:January|February|March|April|May|June|July|August|September|October|"
            r"November|December|Jan|Feb|Mar|Apr|Jun|Jul|Aug|Sept|Sep|Oct|Nov|Dec)")
DATE_RE = (r"(?:\d{4}-\d{2}-\d{2}|\d{1,2}/\d{1,2}/\d{4}|" + MONTH_RE +
           r"\.?\s+\d{1,2}(?:st|nd|rd|th)?,?\s+\d{4}|\d{1,2}\s+" + MONTH_RE + r"\.?\s+\d{4})")
CUR = {"$": "USD", "€": "EUR", "£": "GBP", "US$": "USD"}
CUR_RE = r"(?:US\$|\$|€|£|USD|EUR|GBP|CAD|AUD|CHF|JPY|MXN|INR|SEK|NOK|DKK|NZD|SGD|PLN)"
LEGAL = {"llc", "inc", "ltd", "limited", "gmbh", "co", "corp", "corporation", "company",
         "plc", "sa", "ag", "bv", "the", "and", "lp", "llp", "pty", "srl", "sarl"}


def money(v):
    """'$1,234.50', '(12.00)', '-5', 'EUR 9' -> Decimal, or None when it is not a number."""
    if v is None or isinstance(v, Decimal):
        return v
    s = str(v).strip().replace("\u2212", "-")
    if not s:
        return None
    neg = (s.startswith("(") and s.endswith(")")) or s.endswith("-") or bool(re.search(r"\bCR$", s))
    s = re.sub(CUR_RE + r"|CR$|DR$", "", s).strip("()- ") if neg else re.sub(CUR_RE, "", s).strip()
    s = s.replace(",", "").replace(" ", "")
    try:
        d = Decimal(s)
    except InvalidOperation:
        return None
    return -d if neg else d


def q(d):
    return Decimal(d).quantize(CENT, rounding=ROUND_HALF_UP)


def parse_date(s):
    if not s:
        return None
    s = re.sub(r"(\d)(st|nd|rd|th)\b", r"\1", str(s).strip()).replace(".", "")
    s = re.sub(r"\bSept\b", "Sep", s)
    s = re.split(r"[T ]\d{2}:\d{2}", s)[0].strip()
    for f in ("%Y-%m-%d", "%m/%d/%Y", "%B %d, %Y", "%b %d, %Y", "%B %d %Y", "%b %d %Y",
              "%d %B %Y", "%d %b %Y", "%Y/%m/%d", "%m/%d/%y", "%a, %d %b %Y"):
        try:
            return dt.datetime.strptime(s, f).date()
        except ValueError:
            pass
    return None


def month_bounds(month):
    y, m = map(int, month.split("-"))
    return dt.date(y, m, 1), dt.date(y, m, calendar.monthrange(y, m)[1])


def add_months(d, n):
    y, m = divmod(d.year * 12 + d.month - 1 + n, 12)
    return dt.date(y, m + 1, min(d.day, calendar.monthrange(y, m + 1)[1]))


def tokens(name):
    t = re.findall(r"[a-z0-9]+", str(name).lower().replace("'", ""))
    keep = [x for x in t if x not in LEGAL]
    return keep or t


def name_in_text(name, text):
    """Share of the name's words present in text (bank lines often truncate words)."""
    a, b = tokens(name), tokens(text)
    if not a or not b:
        return 0.0
    hit = sum(1 for x in a if any(x == y or (len(y) >= 4 and x.startswith(y)) for y in b))
    return hit / len(a)


def same_name(a, b):
    return bool(a and b) and tokens(a) == tokens(b)


def name_like(a, b):
    return difflib.SequenceMatcher(None, " ".join(tokens(a)), " ".join(tokens(b))).ratio()


def best_name(text, names, floor=0.6):
    """Best known party for a piece of text. Longest full match wins, so 'Acme Legal'
    is not swallowed by 'Acme'."""
    scored = sorted(((name_in_text(n, text), len(tokens(n)), n) for n in names if n), reverse=True)
    return scored[0][2] if scored and scored[0][0] >= floor else ""


def norm_ref(r):
    return re.sub(r"[^A-Z0-9]", "", str(r).upper())


def read_table(path):
    if not os.path.exists(path):
        return []
    with open(path, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def write_table(path, rows, cols=None):
    cols = cols or (list(rows[0].keys()) if rows else ["empty"])
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=cols, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)


def load_json(path, default=None):
    if not os.path.exists(path):
        return default
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def save_json(path, obj):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(obj, f, indent=1, ensure_ascii=False, default=str)


def squash(s):
    """Whitespace-free, case-free text, for checking that a quote is really in a file."""
    s = str(s).replace("\u2019", "'").replace("\u201c", "").replace("\u201d", "").replace('"', "")
    return re.sub(r"\s+", "", s).lower()
