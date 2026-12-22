#!/usr/bin/env python3
"""Turn a month folder (or a .zip of one) into plain tables.

  python3 parse_books.py <month-folder-or-zip> <work-dir> [--month YYYY-MM]

Writes <work-dir>/tables/*.csv, <work-dir>/text/* (plain text of every document) and
<work-dir>/manifest.json (every input file, what it was read as, and any warning).
Nothing in the input folder is changed. Answer keys are never read.
"""
import argparse
import collections
import csv
import email
import email.policy
import os
import re
import shutil
import subprocess
import sys
import zipfile

from books_lib import (CUR, CUR_RE, DATE_RE, best_name, load_json, money, norm_ref,  # noqa: F401
                       parse_date, q, save_json, tokens, write_table)

ROLE_BY_NAME = [("payouts", r"payout|settlement|processor"), ("customer_invoices", r"customer|sales_inv|receivable"),
                ("fx", r"fx|exchange|currency"), ("ledger", r"ledger|journal|\bgl\b"),
                ("bank", r"bank|statement"), ("policy", r"policy|rules")]
COLS = {
    "bank": {"date": "date posted posting_date transaction_date", "description": "description details memo narrative payee",
             "amount": "amount value", "balance": "balance running_balance", "debit": "debit withdrawal withdrawals money_out",
             "credit": "credit deposit deposits money_in"},
    "ledger": {"date": "date posting_date entry_date", "account": "account account_name category gl_account",
               "party": "party vendor name counterparty payee customer", "reference": "reference ref document doc invoice invoice_no",
               "amount": "amount value", "memo": "memo description notes narration", "debit": "debit dr", "credit": "credit cr"},
    "payouts": {"payout": "payout payout_id id reference batch", "date": "date payout_date", "gross": "gross gross_sales sales",
                "transactions": "transactions count txn_count transaction_count", "fees": "fees fee", "net": "net net_amount paid_out"},
    "customer_invoices": {"invoice": "invoice invoice_no number id reference", "customer": "customer client name party",
                          "date": "date invoice_date", "amount": "amount total value"},
}
NUMERIC = {"amount", "balance", "debit", "credit", "gross", "fees", "net"}


def slug(s):
    return re.sub(r"[^a-z0-9]+", "_", str(s).lower()).strip("_")


def pdf_text(path):
    """Text layer first; OCR only when a page has none."""
    text, how = "", "text"
    if shutil.which("pdftotext"):
        text = subprocess.run(["pdftotext", "-layout", path, "-"], capture_output=True, text=True).stdout
    if not text.strip():
        try:
            import pdfplumber
            with pdfplumber.open(path) as p:
                text = "\n".join((pg.extract_text(layout=True) or "") for pg in p.pages)
        except Exception:
            pass
    if not text.strip() and shutil.which("pdftoppm") and shutil.which("tesseract"):
        import tempfile
        with tempfile.TemporaryDirectory() as t:
            subprocess.run(["pdftoppm", "-r", "200", "-png", path, os.path.join(t, "p")], check=False)
            for f in sorted(os.listdir(t)):
                text += subprocess.run(["tesseract", os.path.join(t, f), "-", "--psm", "6"],
                                       capture_output=True, text=True).stdout + "\n"
        how = "ocr"
    return text, how


def any_text(path):
    ext = os.path.splitext(path)[1].lower()
    if ext == ".pdf":
        return pdf_text(path)
    if ext == ".docx":
        import docx
        d = docx.Document(path)
        rows = [p.text for p in d.paragraphs]
        rows += ["   ".join(c.text for c in r.cells) for t in d.tables for r in t.rows]
        return "\n".join(rows), "text"
    if ext in (".png", ".jpg", ".jpeg", ".tif", ".tiff"):
        if not shutil.which("tesseract"):
            return "", "unread"
        return subprocess.run(["tesseract", path, "-", "--psm", "6"], capture_output=True, text=True).stdout, "ocr"
    with open(path, encoding="utf-8-sig", errors="replace") as f:
        return f.read(), "text"


def grid(path):
    """CSV/TSV/XLSX -> list of dicts plus 1-based source line numbers."""
    if path.lower().endswith((".xlsx", ".xlsm")):
        import openpyxl
        ws = openpyxl.load_workbook(path, data_only=True).worksheets[0]
        rows = [["" if c is None else str(c) for c in r] for r in ws.iter_rows(values_only=True)]
    else:
        with open(path, newline="", encoding="utf-8-sig", errors="replace") as f:
            sample = f.read()
        try:
            dialect = csv.Sniffer().sniff(sample[:4000], delimiters=",;\t|")
        except csv.Error:
            dialect = csv.excel
        rows = list(csv.reader(sample.splitlines(), dialect))
    if not rows:
        return [], []
    head = max(range(min(8, len(rows))), key=lambda i: (sum(bool(c.strip()) and money(c) is None for c in rows[i]), -i))
    cols = [slug(c) or f"col{i}" for i, c in enumerate(rows[head])]
    out = []
    for i, r in enumerate(rows[head + 1:], head + 2):
        if any(c.strip() for c in r):
            out.append(dict(zip(cols, [c.strip() for c in r]), line=i))
    return cols, out


def map_cols(role, cols, rows, warn):
    m, used = {}, set()
    for want, names in COLS[role].items():
        names = names.split()
        hit = next((c for n in names for c in cols if c == n and c not in used), None) or \
            next((c for n in names for c in cols if n in c.split("_") and c not in used), None)
        if hit:
            m[want] = hit
            used.add(hit)
    out = []
    for r in rows:
        o = {"line": r["line"]}
        for want in COLS[role]:
            v = r.get(m.get(want), "")
            if want in NUMERIC and v:
                n = money(v)
                if n is None:
                    warn.append(f"line {r['line']}: '{v}' in column {want} is not a number")
                v = "" if n is None else str(n)
            if want == "date":
                d = parse_date(v)
                if v and not d:
                    warn.append(f"line {r['line']}: date '{v}' not understood")
                v = d.isoformat() if d else v
            o[want] = v
        if "debit" in o:
            if not o.get("amount") and (o["debit"] or o["credit"]):
                a, b = money(o["debit"] or "0"), money(o["credit"] or "0")
                o["amount"] = str(abs(b) - abs(a) if role == "bank" else abs(a) - abs(b))
            o.pop("debit"), o.pop("credit")
        for c in cols:                       # keep columns we did not expect
            if c not in used:
                o["extra_" + c] = r.get(c, "")
        out.append(o)
    need = {"bank": ["date", "description", "amount"], "ledger": ["date", "account", "amount"],
            "payouts": ["payout", "gross", "fees", "net"], "customer_invoices": ["invoice", "customer", "amount"]}[role]
    for n in need:
        if out and not any(o.get(n) for o in out):
            warn.append(f"column '{n}' was not found; columns are {cols}")
    return out


NUM = r"\(?-?(?:" + CUR_RE + r"\s?)?-?[\d,]*\.?\d+\)?"


def parse_invoice(text, fname, warn):
    lines = [l.rstrip() for l in text.splitlines()]
    body = [l for l in lines if l.strip()]
    h = {"file": fname, "vendor": body[0].strip() if body else "", "number": "", "date": "", "due": "", "bill_to": "",
         "account": "", "currency": "", "subtotal": "", "total": "", "notes": ""}
    m = re.search(r"(?im)^\s*(?:tax\s+|credit\s+)?(?:invoice|credit note|bill|statement)\s*(?:no\.?|number|#|:)*\s*([A-Z0-9][\w\-/.]*\d[\w\-/.]*)", text)
    h["number"] = m.group(1) if m else ""
    m = re.search(r"(?i)(?:invoice\s+)?date\s*:?\s*(" + DATE_RE + ")", text)
    h["date"] = str(parse_date(m.group(1)) or "") if m else ""
    m = re.search(r"(?i)due(?:\s+date)?\s*:?\s*(" + DATE_RE + ")", text)
    h["due"] = str(parse_date(m.group(1)) or "") if m else ""
    m = re.search(r"(?i)bill(?:ed)?\s+to\s*:?\s*(.+)", text)
    h["bill_to"] = re.split(r"\s{3,}", m.group(1).strip())[0] if m else ""
    m = re.search(r"(?i)(?:account|acct|iban)[^\n]*?(?:ending(?:\s+in)?|no\.?|number|#|:|\*+)\s*:?\s*\**([\dA-Z]*\d{3,})", text)
    h["account"] = m.group(1)[-4:] if m else ""
    items, notes, in_items, after = [], [], False, False
    for l in lines:
        s = l.strip()
        if not s:
            continue
        if not in_items and re.search(r"(?i)\b(description|item|service|details)\b.*\b(amount|total|price)\b", s):
            in_items = True
            continue
        if not in_items:
            continue
        mt = re.match(r"(?i)^(sub\s?-?total|total(?:\s+(?:due|amount|payable|usd|eur|gbp))*|amount due|balance due)\b\s*:?\s*(.*)$", s)
        if mt and re.search(r"\d", mt.group(2)):
            val = money(mt.group(2))
            if val is None:
                nums = re.findall(NUM, mt.group(2))
                val = money(nums[-1]) if nums else None
            if mt.group(1).lower().startswith("sub"):
                h["subtotal"] = str(val)
            else:
                h["total"], after = str(val), True
                c = re.search(CUR_RE, s)
                h["currency"] = CUR.get(c.group(0), c.group(0)) if c else ""
            continue
        if after:
            notes.append(s)
            continue
        parts = re.split(r"\s{2,}", s)
        nums = []
        while len(parts) > 1 and money(parts[-1]) is not None:
            nums.insert(0, parts.pop())
        if nums:
            nums = nums[-3:]
            items.append({"file": fname, "invoice": h["number"], "vendor": h["vendor"], "n": len(items) + 1,
                          "description": " ".join(parts), "qty": str(money(nums[0])) if len(nums) == 3 else "",
                          "rate": str(money(nums[1])) if len(nums) == 3 else (str(money(nums[0])) if len(nums) == 2 else ""),
                          "amount": str(money(nums[-1]))})
        elif items:                          # wrapped description or a remark between lines
            items[-1]["description"] += " " + s
        else:
            notes.append(s)
    # remarks printed above the table also matter ("replaces invoice ...", "new bank details")
    known = r"(?i)^(invoice|date|due|bill(ed)? to|pay to|description)\b"
    top = []
    for l in body[1:]:
        if re.search(r"(?i)\b(description|item)\b.*\bamount\b", l):
            break
        if not re.match(known, l.strip()):
            top.append(l.strip())
    h["notes"] = " | ".join(top + notes)
    for k in ("number", "date", "total"):
        if not h[k]:
            warn.append(f"invoice {k} not found: open this file and read it by eye")
    if not items:
        warn.append("no line items read: open this file and read it by eye")
    return h, items


def parse_contract(text, fname):
    flat = re.sub(r"\s+", " ", text)
    m = re.search(r"(?i)between\s+(.+?)\s*(?:\(.*?\))?\s+and\s+(.+?)\s*(?:\(|\.\s|,\s)", flat)
    a, b = (m.group(1), m.group(2)) if m else ("", "")
    stem = re.split(r"[_\-. ]", os.path.basename(fname))[0]
    supplier = b
    if a and stem.lower() in a.lower() and stem.lower() not in b.lower():
        a, b, supplier = b, a, a
    if not supplier:
        m = re.search(r"((?:[A-Z][\w&.'-]*\s?)+?)\s+(?:charges|will charge|provides|agrees|shall)\b", flat)
        # keep the name only, not a document title printed in front of it
        supplier = m.group(1).strip() if m else stem
        at = supplier.lower().rfind(stem.lower())
        supplier = supplier[at:] if at >= 0 else stem
    m = re.search(r"(?i)runs?\s+from\s+(" + DATE_RE + r")\s+(?:to|until|through)\s+(" + DATE_RE + ")", flat)
    acct = re.search(r"(?i)account[^.]{0,40}?ending(?:\s+in)?\s*(\d{3,})", flat)
    row = {"file": fname, "supplier": supplier.strip(), "company": a.strip(),
           "start": str(parse_date(m.group(1)) or "") if m else "", "end": str(parse_date(m.group(2)) or "") if m else "",
           "account": acct.group(1)[-4:] if acct else "",
           "recurring": "yes" if re.search(r"(?i)\b(?:a|per|each|every)\s+month\b(?!'s)|\bmonthly\b|/\s?mo", flat) else "",
           "text": flat.strip()}
    terms = []
    pat = (r"(?P<money>" + CUR_RE + r"\s?[\d,]+(?:\.\d+)?)|(?P<pct>\d+(?:\.\d+)?\s?%)|(?P<date>" + DATE_RE +
           r")|(?P<num>(?<![\w.$])\d[\d,]*(?:\.\d+)?(?![\w%]))")
    for m in re.finditer(pat, flat):
        kind = m.lastgroup
        near = flat[max(0, m.start() - 70):m.end() + 70]
        v = m.group(0)
        if kind == "num":
            nxt = flat[m.end():m.end() + 25]
            before = flat[max(0, m.start() - 25):m.start()]
            if re.match(r"\.\s+[A-Z]", nxt) or re.search(r"(?i)ending(\s+in)?\s*$|section\s*$|amendment\s*$", before):
                continue
        c = re.match(CUR_RE, v)
        terms.append({"file": fname, "supplier": row["supplier"], "kind": kind,
                      "value": (parse_date(v) if kind == "date" else money(v.replace("%", ""))),
                      "currency": CUR.get(c.group(0), c.group(0)) if c else "", "context": near.strip()})
    return row, terms


def parse_email(path, fname):
    with open(path, "rb") as f:
        msg = email.message_from_binary_file(f, policy=email.policy.default)
    try:
        body = msg.get_body(preferencelist=("plain", "html"))
        body = body.get_content() if body else ""
    except Exception:
        body = str(msg.get_payload())
    d = parse_date(msg.get("Date", ""))
    return {"file": fname, "date": str(d or msg.get("Date", "")), "from": str(msg.get("From", "")),
            "reply_to": str(msg.get("Reply-To", "")), "to": str(msg.get("To", "")), "cc": str(msg.get("Cc", "")),
            "subject": str(msg.get("Subject", "")), "body": re.sub(r"\s+", " ", body).strip(),
            "attachments": ", ".join(a.get_filename() or "?" for a in msg.iter_attachments()) if msg.is_multipart() else ""}


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("folder")
    ap.add_argument("work")
    ap.add_argument("--month")
    ap.add_argument("--home", help="home currency, e.g. USD; normally worked out from the folder")
    a = ap.parse_args()
    tdir, xdir = os.path.join(a.work, "tables"), os.path.join(a.work, "text")
    for d in (tdir, xdir):
        shutil.rmtree(d, ignore_errors=True)
        os.makedirs(d)
    src = os.path.abspath(a.folder)
    if zipfile.is_zipfile(src):
        dest = os.path.join(os.path.abspath(a.work), "input")
        shutil.rmtree(dest, ignore_errors=True)
        with zipfile.ZipFile(src) as z:
            z.extractall(dest)               # extractall strips absolute paths and '..'
        src = dest
    root = src
    for base, _, files in os.walk(src):      # step into a wrapper folder if there is one
        if any(re.search(r"ledger|journal", f, re.I) for f in files):
            root = base
            break
    files = sorted(os.path.relpath(os.path.join(b, f), root) for b, _, fs in os.walk(root) for f in fs
                   if not f.startswith(".") and "__MACOSX" not in b)
    T = collections.defaultdict(list)
    man = {"root": root, "files": [], "warnings": []}
    for rel in files:
        path, warn = os.path.join(root, rel), []
        low, ext = rel.lower(), os.path.splitext(rel)[1].lower()
        folder = low.replace("\\", "/").split("/")[0] if os.sep in rel or "/" in rel else ""
        name = os.path.basename(low)
        rec = {"file": rel, "role": "", "rows": 0}
        try:
            if re.search(r"answer.?key|solution", name):
                rec["role"] = "answer key (not read)"
            elif ext in (".csv", ".tsv", ".xlsx", ".xlsm"):
                cols, rows = grid(path)
                role = next((r for r, p in ROLE_BY_NAME if re.search(p, name)), "")
                if role == "fx":
                    dcol = next((c for c in cols if "date" in c), cols[0])
                    for r in rows:
                        for c in cols:
                            if c != dcol and money(r.get(c)) is not None:
                                T["fx"].append({"line": r["line"], "date": str(parse_date(r[dcol]) or r[dcol]),
                                                "pair": c, "rate": str(money(r[c]))})
                elif role in COLS:
                    got = map_cols(role, cols, rows, warn)
                    for g in got:
                        g["file"] = rel
                    T[role] += got
                else:
                    role = "other table"
                    write_table(os.path.join(tdir, "extra_" + slug(os.path.splitext(name)[0]) + ".csv"), rows, ["line"] + cols)
                    warn.append("not one of the standard files: read tables/extra_*.csv and decide what it proves")
                rec["role"], rec["rows"] = role, len(rows)
                shutil.copy(path, os.path.join(xdir, slug(rel) + ".txt")) if ext in (".csv", ".tsv") else \
                    open(os.path.join(xdir, slug(rel) + ".txt"), "w").write("\n".join(",".join(str(v) for v in r.values()) for r in rows))
            else:
                text, how = any_text(path)
                with open(os.path.join(xdir, slug(rel) + ".txt"), "w", encoding="utf-8") as f:
                    f.write(text)
                if how != "text":
                    warn.append("read by OCR: check the figures by eye" if how == "ocr" else "could not be read")
                if folder.startswith("contract") or folder.startswith("agreement"):
                    row, terms = parse_contract(text, rel)
                    T["contracts"].append(row)
                    T["contract_terms"] += terms
                    rec["role"] = "contract"
                elif folder.startswith("invoice") or folder.startswith("bill"):
                    h, items = parse_invoice(text, rel, warn)
                    T["invoices"].append(h)
                    T["invoice_lines"] += items
                    rec["role"], rec["rows"] = "invoice", len(items)
                elif folder.startswith("email") or folder.startswith("mail") or ext == ".eml":
                    T["emails"].append(parse_email(path, rel))
                    rec["role"] = "email"
                elif re.search(r"policy|rules", name):
                    for i, l in enumerate(text.splitlines(), 1):
                        if l.strip():
                            T["policy"].append({"file": rel, "line": i, "text": l.strip()})
                    rec["role"] = "policy"
                else:
                    rec["role"] = "other document"
                    warn.append("not one of the standard files: read it in text/")
        except Exception as e:                # one bad file must not hide the rest
            rec["role"] = rec["role"] or "unread"
            warn.append(f"FAILED to read: {type(e).__name__}: {e}")
        rec["text"] = "text/" + slug(rel) + ".txt"
        rec["warnings"] = warn
        man["files"].append(rec)
        man["warnings"] += [f"{rel}: {w}" for w in warn]

    for role in ("bank", "ledger", "payouts", "customer_invoices", "invoices", "contracts", "policy"):
        if not T[role]:
            man["warnings"].append(f"NOTHING read for {role}: that part of the close cannot be done from this folder")
    votes = collections.Counter(r["date"][:7] for r in T["ledger"] + T["bank"] if parse_date(r["date"]))
    man["month"] = a.month or (votes.most_common(1)[0][0] if votes else "")
    man["month_votes"] = dict(votes)
    cur = collections.Counter(i["currency"] for i in T["invoices"] if i["currency"])
    quoted = collections.Counter(f["pair"].split("_")[-1].upper() for f in T["fx"])   # eur_usd is priced in USD
    man["home_currency"] = (a.home or (cur.most_common(1)[0][0] if cur else "") or (quoted.most_common(1)[0][0] if quoted else "USD")).upper()
    if cur and quoted and man["home_currency"] not in {x.upper() for f in T["fx"] for x in f["pair"].split("_")}:
        man["warnings"].append(f"home currency taken as {man['home_currency']}, which is not in the FX table: confirm, or rerun with --home")
    comp = collections.Counter(c["company"] for c in T["contracts"] if c["company"])
    comp.update(i["bill_to"] for i in T["invoices"] if i["bill_to"])
    man["company"] = comp.most_common(1)[0][0] if comp else ""

    # one spelling per party: contract name first, then ledger, then invoice
    names = []
    for n in ([c["supplier"] for c in T["contracts"]] + [l["party"] for l in T["ledger"]] +
              [i["vendor"] for i in T["invoices"]] + [c["customer"] for c in T["customer_invoices"]]):
        if n and tokens(n) not in [tokens(x) for x in names]:
            names.append(n)
    refs = {norm_ref(r) for r in [c["invoice"] for c in T["customer_invoices"]] + [i["number"] for i in T["invoices"]] +
            [l["reference"] for l in T["ledger"]] + [p["payout"] for p in T["payouts"]] if r}
    for b in T["bank"]:
        d = b["description"]
        m = re.search(r"(?i)(?:acct|account|a/c)\D{0,12}(\d{3,})", d)
        b["account"] = m.group(1)[-4:] if m else ""
        b["reference"] = next((w for w in d.split() if norm_ref(w) in refs), "")
        clean = re.sub(r"(?i)\b(?:acct|account|a/c)\D{0,12}\d+", " ", d)
        b["party"] = best_name(clean, names) or re.sub(
            r"(?i)^\s*(ach|wire|deposit|check|chk|card|pos|transfer|payment|debit|credit)\b", "", clean.replace(b["reference"], " ")).strip()
    for c in T["contracts"]:
        if len(tokens(c["supplier"])) == 1:   # contract gave only a short name
            c["supplier"] = next((n for n in names if tokens(n)[0] == tokens(c["supplier"])[0] and len(tokens(n)) > 1), c["supplier"])
    order = {"bank": "line date description party reference account amount balance",
             "ledger": "line date account party reference amount memo",
             "payouts": "line payout date gross transactions fees net", "customer_invoices": "line invoice customer date amount",
             "fx": "line date pair rate", "invoices": "file vendor number date due bill_to account currency subtotal total notes",
             "invoice_lines": "file invoice vendor n description qty rate amount",
             "contracts": "file supplier company start end account recurring text",
             "contract_terms": "file supplier kind value currency context",
             "emails": "file date from reply_to to cc subject body attachments", "policy": "file line text"}
    for t, cols in order.items():
        cols = cols.split()
        extra = [k for r in T[t] for k in r if k.startswith("extra_")]
        write_table(os.path.join(tdir, t + ".csv"), T[t], cols + sorted(set(extra)))
    save_json(os.path.join(a.work, "manifest.json"), man)
    print(f"{man['company']}  {man['month']}  {man['home_currency']}  {len(files)} files")
    for t in order:
        print(f"  {t:18}{len(T[t]):5} rows")
    print("Warnings:" if man["warnings"] else "No warnings.")
    for w in man["warnings"]:
        print("  !", w)


if __name__ == "__main__":
    sys.exit(main())
