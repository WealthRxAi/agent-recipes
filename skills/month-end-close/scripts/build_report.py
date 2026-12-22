#!/usr/bin/env python3
"""Write the close pack from the lead's final file.

  python3 build_report.py <work-dir>        reads close/final.json

Refuses to run while any finding fails validation or any lead is unanswered. Writes
close/close_report.md, close/findings.csv, close/adjusting_entries.csv, close/carry_forward.json
"""
import collections
import os
import re
import sys
from decimal import Decimal

from books_lib import load_json, money, q, read_table, save_json, write_table
from findings import coverage, validate
from run_checks import is_ap, is_ar, is_cash, is_income

GROUPS = [("Money to get back or stop", {"duplicate_invoice", "duplicate_payment", "overcharge", "above_cap", "missing_discount_or_credit", "tax_error", "fee_error", "charged_after_cancellation", "invoice_arithmetic"}),
          ("Payments that need explaining", {"unsupported_payment", "bank_detail_change", "approval_breach", "suspicious_party"}),
          ("Customer balances", {"customer_short_pay", "customer_overpay", "missing_deposit"}),
          ("Cost in the wrong month", {"prepaid", "cutoff", "missing_accrual"}),
          ("Ledger corrections", {"fx_error", "missing_entry", "wrong_amount", "wrong_account", "duplicate_posting", "other"})]


def m(v):
    return f"{q(v):,.2f}"


def balance_sheet(a, pl):
    return a not in pl and bool(re.search(r"(?i)receivable|payable|prepaid|accrued|cash|^bank$|bank account|deferred|suspense|clearing|refund|asset|deposit|inventory|liabilit", a))


def main(work):
    path = os.path.join(work, "close", "final.json")
    bad = validate(work, path, final=True)
    gap = coverage(work, path)
    if bad or gap:
        print("\n".join(bad + [f"unanswered lead {l['id']}: {l['check']} {', '.join(l['refs'])}" for l in gap]))
        sys.exit(f"Not built: {len(bad)} problem(s), {len(gap)} unanswered lead(s).")
    d, rec = load_json(path), load_json(os.path.join(work, "checks", "recon.json"))
    passes, man = load_json(os.path.join(work, "checks", "passes.json")), load_json(os.path.join(work, "manifest.json"))
    ledger = read_table(os.path.join(work, "tables", "ledger.csv"))
    F = sorted(d["findings"], key=lambda f: -money(f["impact"]))
    pl = collections.OrderedDict()
    for l in ledger:
        if not (is_ar(l["account"]) or is_ap(l["account"]) or is_cash(l["account"])):
            pl[l["account"]] = pl.get(l["account"], Decimal(0)) + money(l["amount"])
    adj, je, bs = collections.Counter(), [], collections.Counter()
    for f in F:
        for e in f.get("entries") or []:
            a = q(money(e["amount"]))
            je.append({"finding": f["id"], "debit": e["debit"], "credit": e["credit"], "amount": a, "memo": e.get("memo", ""), "party": f.get("party", ""), "refs": " ".join(f["refs"])})
            for acc, s in ((e["debit"], a), (e["credit"], -a)):
                if balance_sheet(acc, pl):
                    bs[acc] += s
                else:
                    adj[acc] += -s if is_income(acc) else s
    out = [f"# {d['company']}: {d['month']} month-end close", ""]
    inc = lambda t: sum((v for k, v in t.items() if is_income(k)), Decimal(0))
    cost = lambda t: sum((v for k, v in t.items() if not is_income(k)), Decimal(0))
    after = {k: pl.get(k, Decimal(0)) + adj.get(k, Decimal(0)) for k in list(pl) + [x for x in adj if x not in pl]}
    b = rec["bank"]
    # the gap counts as explained only if each unmatched line ended as a finding or a cleared timing item
    gaps = {l["id"] for l in load_json(os.path.join(work, "checks", "leads.json"))
            if l["check"] in ("bank line not in ledger", "ledger cash entry not in bank", "bank and ledger amounts differ")}
    ids = lambda xs: {i for x in xs for i in x.get("lead_ids", [])}
    by = [f["id"] for f in F if gaps & set(f.get("lead_ids", []))]
    loose = gaps - ids(F) - ids(d["cleared"])
    how = "NOT explained: see " + ", ".join(sorted(loose)) + "." if loose or not b["fully_explained"] else \
        "explained by " + (", ".join(by) or "timing items only") + (" and timing items cleared below." if by and gaps - ids(F) else ".")
    out += [f"**{len(F)} issues found.** Profit for the month moves from {m(inc(pl) - cost(pl))} to {m(inc(after) - cost(after))} once the proposed entries are posted, counting refunds claimed from suppliers as if they will be received. "
            + (f"The bank ends at {m(money(b['closing_bank']))} and the ledger at {m(money(b['closing_books']))}; the {m(abs(money(b['difference'])))} gap is "
               + how if b["closing_bank"] else ""), "",
            "Total impact and the change in profit differ on purpose: some issues only move cash or a customer balance, or need an answer before any entry.", ""]
    if d.get("open_questions"):
        out += ["**Needs an answer before sign-off:**", ""] + [f"- {x}" for x in d["open_questions"]] + [""]
    out += ["## Issues", "", "| # | Issue | Reference | Impact |", "|---|---|---|---:|"]
    out += [f"| {f['id']} | {f['issue'].replace('|', '/')} | {', '.join(f['refs'])} | {m(money(f['impact']))} |" for f in F] + [""]
    for title, types in GROUPS:
        g = [f for f in F if f["type"] in types]
        if not g:
            continue
        out += [f"## {title}: {m(sum(money(f['impact']) for f in g))}", ""]
        for f in g:
            out += [f"### {f['id']}. {f['issue']}", "", f"**{m(money(f['impact']))}** = `{f['math']}`", ""]
            for e in f["evidence"]:
                where = e["file"] + (f", {e['where']}" if e.get("where") else "")
                out.append(f"- {where}: " + (f"nothing there mentions \"{e['absent']}\"" if "absent" in e else f"\"{e['quote']}\""))
            out += [f"- Innocent explanations ruled out: {f['innocent_explanations_checked']}", f"- Do next: {f['fix']}", ""]
    out += ["## Profit and loss", "", "| Account | As booked | Adjustments | Adjusted |", "|---|---:|---:|---:|"]
    for k in sorted(after, key=lambda k: (not is_income(k), k)):
        out.append(f"| {k} | {m(pl.get(k, 0))} | {m(adj[k]) if adj.get(k) else ''} | {m(after[k])} |")
    out += [f"| **Profit** | **{m(inc(pl) - cost(pl))}** | **{m(inc(adj) - cost(adj))}** | **{m(inc(after) - cost(after))}** |", ""]
    out += ["## Proposed entries", "", "Nothing has been posted. Post these after approval.", "", "| Issue | Debit | Credit | Amount | Memo |", "|---|---|---|---:|---|"]
    out += [f"| {e['finding']} | {e['debit']} | {e['credit']} | {m(e['amount'])} | {e['memo']} |" for e in je] + [""]
    if b["closing_bank"]:
        out += ["## Bank reconciliation", "", "| | |", "|---|---:|"]
        for k in ("opening_balance", "bank_movement", "closing_bank", "closing_books", "difference", "bank_lines_not_in_ledger", "ledger_entries_not_in_bank", "amount_differences"):
            out.append(f"| {k.replace('_', ' ').capitalize()} | {m(money(b[k]))} |")
        out.append("")
    op = [r for r in rec["receivables"] if money(r["open"])]
    if op:
        out += ["## Open customer balances", "", "| Invoice | Customer | Invoiced | Received | Open |", "|---|---|---:|---:|---:|"]
        out += [f"| {r['invoice']} | {r['customer']} | {m(money(r['amount']))} | {m(money(r['received']))} | {m(money(r['open']))} |" for r in op] + [""]
    out += ["The ledger still carries these as receivable, so they need no entry unless one is listed above.", ""] if op else []
    out += ["## Looked wrong, is fine", ""] + [f"- {', '.join(c.get('refs') or c.get('lead_ids'))}: {c['why_ok']}" for c in d["cleared"] if c.get("report", True)] + [""]
    if d.get("dropped"):
        out += ["## Raised by a specialist, dropped on review", ""] + [f"- {', '.join(x.get('refs', []))}: {x['reason']}" for x in d["dropped"]] + [""]
    out += ["## What was tested", "", "| Check | Tested | Exceptions |", "|---|---:|---:|"] + [f"| {p['check']} | {p['tested']} | {p['exceptions']} |" for p in passes]
    out += ["", f"Files read: {len(man['files'])}. " + ("Reading problems: " + "; ".join(man["warnings"]) if man["warnings"] else "No reading problems."), ""]
    c = os.path.join(work, "close")
    open(os.path.join(c, "close_report.md"), "w", encoding="utf-8").write("\n".join(out))
    write_table(os.path.join(c, "findings.csv"), [{"id": f["id"], "type": f["type"], "party": f.get("party", ""), "refs": " ".join(f["refs"]), "issue": f["issue"], "impact": f["impact"], "math": f["math"], "fix": f["fix"]} for f in F],
                ["id", "type", "party", "refs", "issue", "impact", "math", "fix"])
    write_table(os.path.join(c, "adjusting_entries.csv"), je, ["finding", "debit", "credit", "amount", "memo", "party", "refs"])
    fwd = [{"text": f"{f['issue']} Entry: Dr {e['debit']} / Cr {e['credit']} {e['amount']}. Release, reverse or collect as it falls due.", "refs": f["refs"], "party": f.get("party", ""), "amount": e["amount"]}
           for f in F for e in f.get("entries") or [] if balance_sheet(e["debit"], pl) or balance_sheet(e["credit"], pl)]
    fwd += [{"text": f"{r['customer']} still owes {r['open']} on {r['invoice']}.", "refs": [r["invoice"]], "party": r["customer"], "amount": r["open"]} for r in op]
    save_json(os.path.join(c, "carry_forward.json"), fwd)
    print(f"Built close/close_report.md: {len(F)} issues, {len(je)} proposed entries.")


if __name__ == "__main__":
    main(sys.argv[1]) if len(sys.argv) == 2 else sys.exit(__doc__)
