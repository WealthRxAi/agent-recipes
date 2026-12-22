#!/usr/bin/env python3
"""Run every deterministic check over the parsed tables.

  python3 run_checks.py <work-dir> [--prior <earlier-work-dir> ...]

Writes checks/leads.json   things that need a human-style decision, each with an id
       checks/passes.json  what was tested and came out clean, with counts
       checks/recon.json   bank reconciliation, receivables and payables roll-up
       checks/matrix.csv   one row per invoice: contract, ledger, payment, bank
A lead is a question, not a finding. strength=flag: figures disagree. strength=look: a pattern
that is often innocent. Rates, names, limits and dates all come from the folder itself.
"""
import argparse
import collections
import datetime as dt
import itertools
import os
import re
from decimal import Decimal

from books_lib import (MONTH_RE, MONTHS, DATE_RE, add_months, load_json, money, month_bounds, name_in_text, name_like,
                       norm_ref, parse_date, q, read_table, same_name, save_json, tokens, write_table)

BANK, AUDIT, LEDGER, FRAUD = "bank-matcher", "invoice-contract-auditor", "ledger-cutoff-checker", "fraud-email-reviewer"
D0 = Decimal(0)
leads, passes = [], []


def lead(owner, check, strength, text, refs=(), party="", amount=None, src=()):
    leads.append({"id": f"L{len(leads) + 1:03}", "owner": owner, "check": check, "strength": strength,
                  "party": party, "refs": sorted({r for r in refs if r}), "amount": None if amount is None else str(q(amount)),
                  "text": text, "sources": [s for s in src if s]})


def ok(check, tested, bad):
    passes.append({"check": check, "tested": tested, "exceptions": bad})


def at(r):
    return f"{r['file']}:{r['line']}" if r.get("line") else r.get("file", "")


def load(work):
    man = load_json(os.path.join(work, "manifest.json"))
    T = {t: read_table(os.path.join(work, "tables", t + ".csv")) for t in
         "bank ledger payouts customer_invoices fx invoices invoice_lines contracts contract_terms emails policy".split()}
    src = {f["role"]: f["file"] for f in man["files"]}
    for t in ("bank", "ledger", "payouts", "customer_invoices", "fx"):
        for r in T[t]:
            r["file"] = src.get(t, t)
    for t, cols in (("bank", "amount balance"), ("ledger", "amount"), ("payouts", "gross fees net transactions"),
                    ("customer_invoices", "amount"), ("fx", "rate"), ("invoices", "total subtotal"),
                    ("invoice_lines", "qty rate amount")):
        for r in T[t]:
            for c in cols.split():
                r[c] = money(r.get(c))
    for r in T["contract_terms"]:
        r["value"] = r["value"] if r["kind"] == "date" else money(r["value"])
    for t in T:
        for r in T[t]:
            if "date" in r:
                r["d"] = parse_date(r["date"])
    return man, T


def is_ar(a):
    return bool(re.search(r"(?i)receivable|\bA/?R\b", a))


def is_ap(a):
    return bool(re.search(r"(?i)payable|\bA/?P\b", a))


def is_cash(a):
    return bool(re.search(r"(?i)^\s*(cash|bank|checking|operating account)\b(?!.*(fee|charge))", a))


def is_income(a):
    return bool(re.search(r"(?i)sales|revenue|income", a)) and not re.search(r"(?i)tax|cost|expense", a)


def contract_for(name, contracts):
    hit = [c for c in contracts if same_name(c["supplier"], name)] or \
          [c for c in contracts if name and (name_in_text(c["supplier"], name) == 1 or name_in_text(name, c["supplier"]) == 1)]
    return hit[0] if hit else None


def expected_cash(T, payout_refs, inv_refs):
    """What the ledger says went through the bank."""
    out, groups = [], collections.OrderedDict()
    explicit = any(is_cash(l["account"]) for l in T["ledger"])
    paid = {norm_ref(l["reference"]) for l in T["ledger"] if is_ap(l["account"]) and (l["amount"] or 0) < 0 and l["reference"]}
    for l in T["ledger"]:
        a, r = l["amount"] or D0, norm_ref(l["reference"])
        if explicit:
            if is_cash(l["account"]):
                out.append(dict(kind="cash entry", party=l["party"] or l["memo"], ref=l["reference"], amount=a, d=l["d"], src=[l]))
        elif r and r in payout_refs:
            g = groups.setdefault(r, dict(kind="card payout", party=l["party"], ref=l["reference"], amount=D0, d=l["d"], src=[]))
            g["amount"] += a if is_income(l["account"]) else -a
            g["src"].append(l)
        elif is_ap(l["account"]):
            if a < 0:
                out.append(dict(kind="supplier payment", party=l["party"], ref=l["reference"], amount=a, d=l["d"], src=[l]))
        elif is_ar(l["account"]):
            if a < 0:
                out.append(dict(kind="customer receipt", party=l["party"], ref=l["reference"], amount=-a, d=l["d"], src=[l]))
        elif is_income(l["account"]):
            continue
        elif re.search(r"(?i)\bbill\b|\binvoice\b|accru|prepaid|deprec|amorti|reclass|journal", l["memo"] + " " + l["account"]) \
                or (r and (r in inv_refs or r in paid)):
            continue                          # booked on credit or non-cash; the payment is its own line
        else:
            out.append(dict(kind="direct payment", party=l["party"] or l["memo"], ref=l["reference"], amount=-a, d=l["d"], src=[l]))
    return out + list(groups.values())


def match_bank(bank, exp):
    pairs = []
    for i, b in enumerate(bank):
        for j, e in enumerate(exp):
            if (b["amount"] > 0) != (e["amount"] > 0):
                continue
            ref = bool(e["ref"]) and norm_ref(e["ref"]) in norm_ref(b["description"])
            who = max(name_in_text(e["party"], b["description"]), name_in_text(e["party"], b["party"]))
            days = abs((b["d"] - e["d"]).days) if b["d"] and e["d"] else 15
            same = b["amount"] == e["amount"]
            if same and (ref or who >= 0.5):
                s = 100 + 20 * ref + 10 * who - days
            elif same and days <= 5:
                s = 50 - days
            elif ref or (who >= 0.6 and days <= 10 and abs(b["amount"] - e["amount"]) <= abs(e["amount"]) * Decimal("0.25")):
                s = 30 + 10 * ref - days
            else:
                continue
            pairs.append((s, -i, -j))
    mb, me = {}, {}
    for s, i, j in sorted(pairs, reverse=True):
        if -i not in mb and -j not in me:
            mb[-i], me[-j] = (-j, s), (-i, s)
    return mb, me


# ------------------------------------------------------------------ bank
def bank_checks(T, first, last, man):
    bank, n = T["bank"], 0
    for a, b in zip(bank, bank[1:]):
        if a["balance"] is not None and b["balance"] is not None and a["balance"] + b["amount"] != b["balance"]:
            n += 1
            lead(BANK, "bank running balance", "flag", f"Balance jumps: {a['balance']} then {b['amount']} should give "
                 f"{a['balance'] + b['amount']}, statement shows {b['balance']}. A line may be missing or altered.",
                 party=b["party"], amount=b["balance"] - a["balance"] - b["amount"], src=[at(a), at(b)])
    ok("bank running balance adds up", max(0, len(bank) - 1), n)
    pref = {norm_ref(p["payout"]) for p in T["payouts"]}
    iref = {norm_ref(i["number"]) for i in T["invoices"] if i["number"]}
    exp = expected_cash(T, pref, iref)
    mb, me = match_bank(bank, exp)
    un_b = [b for i, b in enumerate(bank) if i not in mb]
    un_e = [e for j, e in enumerate(exp) if j not in me]
    diffs = D0
    for b in un_b:
        twin = [x for x in bank if x is not b and x["amount"] == b["amount"] and x["party"] == b["party"]]
        extra = f" The same payee and amount also cleared on {', '.join(x['date'] for x in twin)}: possible second payment." if twin else ""
        cand = {l["reference"] for l in T["ledger"] if twin and same_name(l["party"], b["party"]) and abs(l["amount"] or 0) == abs(b["amount"])}
        lead(BANK, "bank line not in ledger", "flag", f"{b['date']} '{b['description']}' {b['amount']} has no ledger entry.{extra}",
             refs=[b["reference"], *cand], party=b["party"], amount=abs(b["amount"]), src=[at(b), *[at(x) for x in twin]])
    for e in un_e:
        near = e["d"] and (last - e["d"]).days <= 4
        lead(BANK, "ledger cash entry not in bank", "look" if near else "flag",
             f"Ledger shows a {e['kind']} of {e['amount']} ({e['party']} {e['ref']}) on {e['d']} that never reached the bank."
             + (" Posted in the last days of the month, so it may only be in transit: confirm." if near else ""),
             refs=[e["ref"]], party=e["party"], amount=abs(e["amount"]), src=[at(x) for x in e["src"]])
    for i, (j, s) in sorted(mb.items()):
        b, e = bank[i], exp[j]
        if b["amount"] != e["amount"]:
            diffs += b["amount"] - e["amount"]
            lead(BANK, "bank and ledger amounts differ", "flag", f"{e['kind']} {e['party']} {e['ref']}: bank {b['amount']}, ledger {e['amount']}.",
                 refs=[e["ref"]], party=e["party"], amount=abs(b["amount"] - e["amount"]), src=[at(b), *[at(x) for x in e["src"]]])
        elif s < 60:
            lead(BANK, "matched on amount only", "look", f"'{b['description']}' was paired with ledger {e['party']} {e['ref']} on amount alone: is it the same item?",
                 refs=[e["ref"], b["reference"]], party=b["party"], amount=abs(b["amount"]), src=[at(b), *[at(x) for x in e["src"]]])
        elif b["d"] and e["d"] and abs((b["d"] - e["d"]).days) > 7:
            lead(BANK, "slow to clear", "look", f"{e['party']} {e['ref']}: ledger {e['d']}, bank {b['d']}.", refs=[e["ref"]], party=e["party"],
                 amount=abs(b["amount"]), src=[at(b), *[at(x) for x in e["src"]]])
    ok("bank lines matched to ledger", len(bank), len(un_b))
    ok("ledger cash entries matched to bank", len(exp), len(un_e))
    # same payee, same amount, more than once
    groups = collections.defaultdict(list)
    for b in bank:
        if b["amount"] < 0:
            groups[(" ".join(tokens(b["party"])), b["amount"])].append(b)
    n = 0
    for (p, a), g in groups.items():
        if len(g) > 1:
            docs = [i for i in T["invoices"] if name_in_text(i["vendor"], g[0]["party"]) >= .6 and i["total"] == -a]
            n += 1
            lead(BANK, "same payee and amount paid more than once", "flag" if len(docs) < len(g) else "look",
                 f"{len(g)} payments of {-a} to {g[0]['party']} on {', '.join(x['date'] for x in g)}; {len(docs)} invoice(s) of that amount on file "
                 f"({', '.join(i['number'] for i in docs) or 'none'}). Does a contract or invoice support every one?",
                 refs=[i["number"] for i in docs], party=g[0]["party"], amount=-a, src=[at(x) for x in g] + [i["file"] for i in docs])
    ok("repeat payments", len(groups), n)
    bad = [b for b in bank if b["d"] and not first <= b["d"] <= last]
    for b in bad:
        lead(BANK, "bank date outside the month", "look", f"{b['date']} '{b['description']}' {b['amount']}", party=b["party"], amount=abs(b["amount"]), src=[at(b)])
    ok("bank dates inside the month", len(bank), len(bad))
    # payouts
    n = 0
    for p in T["payouts"]:
        extra = sum((money(v) or D0) for k, v in p.items() if k.startswith("extra_") and re.search(r"refund|charge|dispute|reserve|adjust", k))
        if p["net"] is not None and p["gross"] - p["fees"] - abs(extra) != p["net"]:
            n += 1
            lead(BANK, "payout arithmetic", "flag", f"{p['payout']}: gross {p['gross']} less fees {p['fees']} (other {extra}) is not net {p['net']}.",
                 refs=[p["payout"]], amount=p["gross"] - p["fees"] - abs(extra) - p["net"], src=[at(p)])
        hit = [b for b in bank if norm_ref(p["payout"]) in norm_ref(b["description"])]
        if len(hit) != 1 or hit[0]["amount"] != p["net"]:
            n += 1
            got = sum((b["amount"] for b in hit), D0)
            lead(BANK, "payout against bank", "flag", f"{p['payout']}: report says net {p['net']}, bank shows {got} in {len(hit)} deposit(s).",
                 refs=[p["payout"]], amount=abs(p["net"] - got), src=[at(p), *[at(b) for b in hit]])
        gl = [l for l in T["ledger"] if norm_ref(l["reference"]) == norm_ref(p["payout"])]
        g = sum((l["amount"] for l in gl if is_income(l["account"])), D0)
        f = sum((l["amount"] for l in gl if not is_income(l["account"]) and not is_ar(l["account"]) and not is_cash(l["account"])), D0)
        if gl and (g != p["gross"] or f != p["fees"]):
            n += 1
            lead(LEDGER, "payout against ledger", "flag", f"{p['payout']}: report gross {p['gross']} fees {p['fees']}; ledger gross {g} fees {f}.",
                 refs=[p["payout"]], amount=max(abs(g - p["gross"]), abs(f - p["fees"])), src=[at(p), *[at(l) for l in gl]])
        elif not gl:
            n += 1
            lead(LEDGER, "payout not in ledger", "flag", f"{p['payout']} gross {p['gross']} fees {p['fees']} is not in the ledger.", refs=[p["payout"]], amount=p["gross"], src=[at(p)])
    ok("payouts: arithmetic, bank, ledger", len(T["payouts"]), n)
    ds = sorted(p["d"] for p in T["payouts"] if p["d"])
    gaps = [(b - a).days for a, b in zip(ds, ds[1:])]
    if len(gaps) > 1 and max(gaps) > 1.6 * sorted(gaps)[len(gaps) // 2]:
        lead(BANK, "gap between payouts", "look", f"Payout dates {', '.join(map(str, ds))}: is one missing?", src=[at(T["payouts"][0])])
    if ds and gaps and (last - ds[-1]).days > 1.6 * sorted(gaps)[len(gaps) // 2]:
        lead(BANK, "gap between payouts", "look", f"Last payout {ds[-1]}, month ends {last}: is one missing?", src=[at(T["payouts"][0])])
    opening = bank[0]["balance"] - bank[0]["amount"] if bank and bank[0]["balance"] is not None else None
    bank_move, book_move = sum((b["amount"] for b in bank), D0), sum((e["amount"] for e in exp), D0)
    only_b, only_e = sum((b["amount"] for b in un_b), D0), sum((e["amount"] for e in un_e), D0)
    return {"opening_balance": opening, "bank_movement": bank_move, "closing_bank": None if opening is None else opening + bank_move,
            "ledger_cash_movement": book_move, "closing_books": None if opening is None else opening + book_move,
            "difference": bank_move - book_move, "bank_lines_not_in_ledger": only_b, "ledger_entries_not_in_bank": only_e,
            "amount_differences": diffs, "fully_explained": bank_move - book_move == only_b - only_e + diffs}, mb, exp


# ------------------------------------------------------------------ invoices and contracts
def fx_rate(T, cur, d, home):
    """Home-currency value of one foreign unit. A home_foreign column is turned over."""
    rows = []
    for f in T["fx"]:
        p = f["pair"].lower()
        if cur.lower() in p:
            rows.append(dict(f, rate=1 / f["rate"]) if p.startswith(home.lower()) else f)
    return next((f for f in rows if f["d"] == d), None), rows


def invoice_checks(T, man, first, last):
    n_math = n_acct = n_con = n_led = 0
    exempt = [p for p in T["policy"] if re.search(r"(?i)exempt|resale|certificate", p["text"])]
    home = man.get("home_currency") or "USD"
    lines_by = collections.defaultdict(list)
    for l in T["invoice_lines"]:
        lines_by[l["file"]].append(l)
    matrix = []
    for inv in T["invoices"]:
        ls, num, v, src = lines_by[inv["file"]], inv["number"], inv["vendor"], [inv["file"]]
        con = contract_for(v, T["contracts"])
        csrc = [con["file"]] if con else []
        # arithmetic
        run = D0
        for l in ls:
            if l["qty"] is not None and l["rate"] is not None and q(l["qty"] * l["rate"]) != l["amount"]:
                n_math += 1
                lead(AUDIT, "invoice line arithmetic", "flag", f"{num} '{l['description']}': {l['qty']} x {l['rate']} = {q(l['qty'] * l['rate'])}, billed {l['amount']}.",
                     refs=[num], party=v, amount=abs(q(l["qty"] * l["rate"]) - l["amount"]), src=src)
            m = re.search(r"(\d+(?:\.\d+)?)\s?%", l["description"])
            if m:
                pct = Decimal(m.group(1)) / 100
                bases = [run] + [x["amount"] for x in ls if x is not l]
                if not any(abs(q(b * pct)) == abs(l["amount"]) for b in bases):
                    n_math += 1
                    lead(AUDIT, "percentage line", "flag", f"{num} '{l['description']}' is {l['amount']}; {m.group(1)}% of the lines above ({run}) is {q(run * pct)}.",
                         refs=[num], party=v, amount=abs(abs(l["amount"]) - abs(q(run * pct))), src=src)
            if re.search(r"(?i)\b(sales tax|tax|vat|gst)\b", l["description"]) and l["amount"]:
                lead(AUDIT, "tax charged", "flag" if exempt else "look", f"{num} charges {l['description']} {l['amount']} on: "
                     f"{'; '.join(x['description'] for x in ls if x is not l)}. Policy on exemptions: {' / '.join(p['text'] for p in exempt) or 'none found'}. "
                     "Decide item by item whether these goods are exempt.", refs=[num], party=v, amount=l["amount"], src=src + [at(p) for p in exempt])
            run += l["amount"] or D0
        if inv["total"] is not None and ls and run != inv["total"]:
            n_math += 1
            lead(AUDIT, "invoice total", "flag", f"{num}: lines add to {run}, total says {inv['total']}.", refs=[num], party=v, amount=abs(run - inv["total"]), src=src)
        # addressed to us, paid to the right account
        if man["company"] and inv["bill_to"] and not same_name(inv["bill_to"], man["company"]):
            lead(FRAUD, "billed to someone else", "flag", f"{num} is addressed to '{inv['bill_to']}', not {man['company']}.", refs=[num], party=v, amount=inv["total"], src=src)
        if con and con["account"] and inv["account"] and con["account"] != inv["account"]:
            n_acct += 1
            lead(FRAUD, "invoice bank account differs from contract", "flag", f"{num} asks for payment to account ending {inv['account']}; the contract says {con['account']}.",
                 refs=[num], party=v, amount=inv["total"], src=src + csrc)
        if inv["notes"]:
            lead(AUDIT, "remark on invoice", "look", f"{num} carries the remark '{inv['notes']}'. What does it change?", refs=[num], party=v, amount=inv["total"], src=src)
        # contract price
        if not con:
            n_con += 1
            lead(AUDIT, "supplier has no contract", "look", f"{num} from {v} ({inv['total']} {inv['currency']}): no contract on file, so policy decides (approval limits, exemptions, evidence).",
                 refs=[num], party=v, amount=inv["total"], src=src)
        else:
            terms = [t for t in T["contract_terms"] if t["file"] == con["file"]]
            prices = [t["value"] for t in terms if t["kind"] == "money"]
            for l in ls:
                r = l["rate"]
                if r is None or r < 0 or r in prices or "%" in l["description"] or re.search(r"(?i)at cost|pass.?through|tax", l["description"]):
                    continue
                lead(AUDIT, "price not in contract", "flag" if prices else "look", f"{num} '{l['description']}' at {r} x {l['qty']}: the contract's prices are {', '.join(map(str, prices)) or 'none'}. Terms: {con['text'][:900] if prices else 'see contract'}",
                     refs=[num], party=v, amount=l["amount"], src=src + csrc)
            for m in re.finditer(r"(?i)cap(?:ped)?(?:\s+of|\s+at)?\s+([\d,]+)|maximum(?:\s+of)?\s+([\d,]+)|(?:not (?:to )?exceed|up to|no more than)\s+([\d,]+)", con["text"]):
                cap = money(next(g for g in m.groups() if g))
                for l in ls:
                    if l["qty"] is not None and cap and l["qty"] > cap:
                        lead(AUDIT, "above a contract cap", "flag", f"{num} '{l['description']}' quantity {l['qty']}; contract: '{con['text'][max(0, m.start() - 60):m.end() + 140]}'. "
                             "Is there written approval on file, dated before the work?", refs=[num], party=v, amount=(l["qty"] - cap) * (l["rate"] or 0), src=src + csrc)
            for m in re.finditer(r"(?i)(?:from|effective|starting|beginning|as of|after)\s+(" + DATE_RE + ")", con["text"]):
                if re.search(r"(?i)runs?\s*$", con["text"][:m.start()]):
                    continue                  # the term clause itself
                near = con["text"][max(0, m.start() - 90):m.start()]
                new = re.findall(r"[$€£]\s?([\d,]+(?:\.\d+)?)", near)
                new, when = money(new[-1]) if new else None, parse_date(m.group(1))
                rates = [l["rate"] if l["rate"] is not None else l["amount"] for l in ls]
                wrong = new is not None and inv["d"] and when and ((inv["d"] >= when) != (new in rates))
                lead(AUDIT, "price depends on a date", "flag" if wrong else "look",
                     f"Contract: '{con['text'][max(0, m.start() - 110):m.end() + 40]}'. {num} is dated {inv['date']} and charges {', '.join(map(str, rates))}: is that the price in force for the service month?",
                     refs=[num], party=v, src=src + csrc)
            m = con["recurring"] and re.search(r"(?i)[^.]*\b(?:for each|per|each) (?:unit|site|location|building|store|office|property|vehicle|room|floor)\b[^.]*", con["text"])
            if m:
                same = [i["number"] for i in T["invoices"] if same_name(i["vendor"], v)]
                if num == same[0]:
                    lead(LEDGER, "contract charges per unit or site", "look", f"{v}: '{m.group(0).strip()}'. Invoices here: {', '.join(same)}. Is every unit billed exactly once this month?", refs=same, party=v, src=src + csrc)
            if re.search(r"(?i)\babove\b|\bfirst \d|\bover [\d,]+\b|discount|credit|minimum|at least|tier|cancel|percent|rebate|waive", con["text"]):
                m = [x for x in re.split(r"(?<=[.;])\s", con["text"]) if re.search(r"(?i)\babove\b|\bfirst \d|\bover [\d,]+\b|discount|credit|minimum|at least|tier|cancel|rebate|waive", x)]
                lead(AUDIT, "conditional contract terms", "look", f"Reprice {num} by hand: '{' '.join(m)}'. Billed: " + "; ".join(f"{l['description']} {l['qty']} x {l['rate']} = {l['amount']}" for l in ls),
                     refs=[num], party=v, amount=inv["total"], src=src + csrc)
            elif len(set(prices)) > 1:
                lead(AUDIT, "several prices in one contract", "look", f"{num}: is each line at its own price, not another item's? Contract prices {', '.join(map(str, prices))}. Billed: "
                     + "; ".join(f"{l['description']} {l['qty']} x {l['rate']}" for l in ls), refs=[num], party=v, amount=inv["total"], src=src + csrc)
            a, b = parse_date(con["start"]), parse_date(con["end"])
            if inv["d"] and ((a and inv["d"] < a) or (b and inv["d"] > b)):
                lead(AUDIT, "outside contract term", "flag", f"{num} dated {inv['date']}; contract runs {con['start']} to {con['end']}.", refs=[num], party=v, amount=inv["total"], src=src + csrc)
        # ledger
        bills = [l for l in T["ledger"] if norm_ref(l["reference"]) == norm_ref(num) and not is_ap(l["account"]) and not is_ar(l["account"]) and not is_cash(l["account"])]
        pays = [l for l in T["ledger"] if norm_ref(l["reference"]) == norm_ref(num) and is_ap(l["account"]) and (l["amount"] or 0) < 0]
        booked = sum((l["amount"] for l in bills), D0)
        want, how = inv["total"], "invoice total"
        if inv["currency"] and inv["currency"] != home:
            f, rows = fx_rate(T, inv["currency"], inv["d"], home)
            if f:
                want = q(inv["total"] * f["rate"])
                how = f"{inv['total']} {inv['currency']} x {f['rate']} on {inv['date']}"
                if bills and booked != want:
                    hit = [r["date"] for r in rows if q(inv["total"] * r["rate"]) == booked]
                    how += f"; the booked figure matches the rate of {', '.join(hit)}" if hit else "; no listed rate gives the booked figure"
            else:
                want = None                   # never compare euros with dollars
                lead(AUDIT, "no exchange rate", "flag", f"{num} is in {inv['currency']} but there is no rate for {inv['date']}. Booked {booked if bills else 'nowhere'}: get the published rate and recompute.", refs=[num], party=v, src=src)
        if not bills:
            n_led += 1
            lead(LEDGER, "invoice not in ledger", "flag", f"{num} {v} dated {inv['date']} for {want} is on file but not booked. Which month is the service for?", refs=[num], party=v, amount=want, src=src)
        elif want is not None and booked != want:
            n_led += 1
            lead(AUDIT if "x" in how else LEDGER, "ledger differs from invoice", "flag", f"{num}: booked {booked}, should be {want} ({how}).", refs=[num], party=v, amount=abs(booked - want), src=src + [at(l) for l in bills])
        for l in bills:
            if l["party"] and not (same_name(l["party"], v) or name_in_text(l["party"], v) == 1):
                lead(LEDGER, "ledger party differs from invoice", "flag", f"{num}: invoice from {v}, ledger says {l['party']}.", refs=[num], party=v, src=src + [at(l)])
            if l["d"] and inv["d"] and l["d"] != inv["d"]:
                lead(LEDGER, "booking date differs from invoice date", "look", f"{num}: invoice {inv['date']}, booked {l['date']}.", refs=[num], party=v, src=src + [at(l)])
        for l in pays:
            if l["d"] and inv["d"] and l["d"] < inv["d"]:
                lead(LEDGER, "paid before invoiced", "flag", f"{num}: invoice {inv['date']}, paid {l['date']}.", refs=[num], party=v, amount=-l["amount"], src=src + [at(l)])
        matrix.append({"invoice": num, "vendor": v, "date": inv["date"], "currency": inv["currency"], "total": inv["total"], "home_total": want,
                       "contract": con["file"] if con else "NONE", "account_invoice": inv["account"], "account_contract": con["account"] if con else "",
                       "booked": booked if bills else "", "booked_account": " + ".join(sorted({l["account"] for l in bills})),
                       "paid": -sum((l["amount"] for l in pays), D0) if pays else "", "paid_date": " ".join(l["date"] for l in pays),
                       "lines": " | ".join(f"{l['description']}: {l['qty']} x {l['rate']} = {l['amount']}" for l in ls), "remark": inv["notes"]})
    ok("invoice arithmetic", len(T["invoices"]), n_math)
    ok("invoice bank account equals contract", len(T["invoices"]), n_acct)
    ok("invoice booked once at the right amount", len(T["invoices"]), n_led)
    # duplicates and look-alikes
    n = 0
    for a, b in itertools.combinations(T["invoices"], 2):
        na, nb = norm_ref(a["number"]), norm_ref(b["number"])
        alike = na and nb and (na == nb or na.startswith(nb) or nb.startswith(na))
        near = same_name(a["vendor"], b["vendor"]) or name_like(a["vendor"], b["vendor"]) > .8
        la, lb = lines_by[a["file"]], lines_by[b["file"]]
        same_lines = [(l["qty"], l["rate"], l["amount"]) for l in la] == [(l["qty"], l["rate"], l["amount"]) for l in lb]
        if near and (alike or (a["total"] == b["total"] and same_lines)):
            n += 1
            lead(AUDIT, "possible duplicate invoice", "flag" if alike else "look", f"{a['number']} ({a['date']}) and {b['number']} ({b['date']}), {a['vendor']}, totals {a['total']} and {b['total']}, "
                 f"{'same' if same_lines else 'different'} lines. A: {'; '.join(l['description'] for l in la)}. B: {'; '.join(l['description'] for l in lb)}. Remarks: '{a['notes']}' / '{b['notes']}'. "
                 "Innocent if the contract calls for both (separate sites, separate months).", refs=[a["number"], b["number"]], party=a["vendor"], amount=min(a["total"] or D0, b["total"] or D0), src=[a["file"], b["file"]])
    ok("invoice pairs compared for duplicates", len(T["invoices"]) * (len(T["invoices"]) - 1) // 2, n)
    # processor fees: a percentage of sales plus a per-transaction charge
    if T["payouts"]:
        n, party = 0, next((l["party"] for l in T["ledger"] if norm_ref(l["reference"]) == norm_ref(T["payouts"][0]["payout"]) and l["party"]), "")
        con = contract_for(party, T["contracts"]) or next((c for c in T["contracts"] if re.search(r"(?i)card (sales|processing)|payout", c["text"])), None)
        m = con and re.search(r"(?i)(\d+(?:\.\d+)?)\s?%[^.]{0,80}?(?:\$|€|£)\s?(\d+(?:\.\d+)?)", con["text"])
        if m:
            pct, fix = Decimal(m.group(1)), Decimal(m.group(2))
            for p in T["payouts"]:
                want = q(p["gross"] * pct / 100 + fix * (p["transactions"] or 0))
                if want != p["fees"]:
                    n += 1
                    eff = (p["fees"] - fix * (p["transactions"] or 0)) / p["gross"] * 100
                    lead(AUDIT, "card fee against agreement", "flag", f"{p['payout']}: {p['gross']} x {pct}% + {p['transactions']} x {fix} = {want}, charged {p['fees']} (works out at {eff:.2f}%). Agreement: '{con['text'][:400]}'",
                         refs=[p["payout"]], party=con["supplier"], amount=abs(p["fees"] - want), src=[at(p), con["file"]])
            ok("card fees recomputed", len(T["payouts"]), n)
        else:
            lead(AUDIT, "card fee against agreement", "flag", "No readable fee formula for the card processor: recompute each payout by hand.", refs=[p["payout"] for p in T["payouts"]], src=[con["file"]] if con else [])
    return matrix


# ------------------------------------------------------------------ ledger and cutoff
def period_words(text):
    """Months named in a description, as (month, year or None)."""
    out = []
    for m in re.finditer(r"\b(" + MONTH_RE + r")\b\.?(?:\s+\d{1,2}(?:st|nd|rd|th)?,?)?(?:\s+(\d{4}))?", text):
        if m.group(1) == "May" and re.match(r"\s+[a-z]", text[m.end():]):
            continue
        out.append((MONTHS[m.group(1).lower()], int(m.group(2)) if m.group(2) else None))
    return out


def ledger_checks(T, man, first, last):
    led, month = T["ledger"], first.month
    bad = [l for l in led if l["d"] and not first <= l["d"] <= last]
    for l in bad:
        lead(LEDGER, "ledger date outside the month", "flag", f"{l['date']} {l['account']} {l['party']} {l['reference']} {l['amount']}", refs=[l["reference"]], party=l["party"], amount=abs(l["amount"]), src=[at(l)])
    ok("ledger dates inside the month", len(led), len(bad))
    g = collections.defaultdict(list)
    for l in led:
        if l["reference"]:
            g[(norm_ref(l["reference"]), l["amount"], l["account"])].append(l)
    dup = [v for v in g.values() if len(v) > 1]
    for v in dup:
        lead(LEDGER, "posted twice", "flag", f"{v[0]['reference']} {v[0]['account']} {v[0]['amount']} appears {len(v)} times.", refs=[v[0]["reference"]], party=v[0]["party"], amount=abs(v[0]["amount"]), src=[at(x) for x in v])
    g2 = collections.defaultdict(list)
    for l in led:
        if not l["reference"]:
            g2[(l["account"], l["party"], l["amount"])].append(l)
    for v in g2.values():
        if len(v) > 1:
            lead(LEDGER, "posted twice", "look", f"{v[0]['account']} {v[0]['party']} {v[0]['amount']} with no reference appears {len(v)} times.", party=v[0]["party"], amount=abs(v[0]["amount"]), src=[at(x) for x in v])
    ok("ledger lines compared for double posting", len(led), len(dup))
    # expenses that no document supports
    iref = {norm_ref(i["number"]) for i in T["invoices"] if i["number"]}
    pref = {norm_ref(p["payout"]) for p in T["payouts"]}
    bills_by, n = collections.defaultdict(list), 0
    for l in led:
        if is_ap(l["account"]) or is_ar(l["account"]) or is_cash(l["account"]) or is_income(l["account"]):
            continue
        r = norm_ref(l["reference"])
        if r in pref:
            continue
        bills_by[" ".join(tokens(l["party"]))].append(l)
        if r in iref and r:
            continue
        routine = re.search(r"(?i)payroll|wages|salar|bank fee|service (fee|charge)|interest|deprec|amorti", l["account"] + " " + l["memo"])
        con = contract_for(l["party"], T["contracts"])
        n += 1
        lead(FRAUD if not routine else LEDGER, "expense with no invoice", "look" if routine else "flag",
             f"{l['date']} {l['account']} {l['party'] or '(no party)'} {l['amount']} '{l['memo']}' ref '{l['reference']}': no invoice on file; contract: {con['file'] if con else 'none'}.",
             refs=[l["reference"]] if l["reference"] else [], party=l["party"], amount=l["amount"], src=[at(l)])
    ok("expense lines traced to an invoice", sum(map(len, bills_by.values())), n)
    billed = {norm_ref(l["reference"]) for l in led if l["reference"] and not is_ap(l["account"]) and not is_ar(l["account"])}
    for l in led:
        if is_ap(l["account"]) and (l["amount"] or 0) < 0 and norm_ref(l["reference"]) not in billed:
            lead(LEDGER, "payment with no bill this month", "look", f"{l['date']} {l['party']} {l['reference']} {l['amount']}: the bill is not in this ledger. An older bill, or none at all?", refs=[l["reference"]], party=l["party"], amount=-l["amount"], src=[at(l)])
    # what period does each invoice line cover?
    n = 0
    for l in T["invoice_lines"]:
        inv = next(i for i in T["invoices"] if i["file"] == l["file"])
        d, amt = l["description"], l["amount"] or D0
        span = None
        m = re.search(r"(?i)(\d+)[\s-]*months?\b.{0,20}?(?:from|starting|beginning|commencing)\s+(" + DATE_RE + ")", d)
        if m:
            span = (parse_date(m.group(2)), int(m.group(1)))
        m = re.search(r"(?i)(" + DATE_RE + r")\s*(?:to|-|–|through|until)\s*(" + DATE_RE + ")", d)
        if m and not span:
            a, b = parse_date(m.group(1)), parse_date(m.group(2))
            if a and b and b > a:
                span = (a, max(1, (b.year - a.year) * 12 + b.month - a.month + (1 if b.day >= a.day else 0)))
        m = re.search(r"(?i)\b(" + MONTH_RE + r")(?:\s+(\d{4}))?\s*(?:to|-|–|through|until)\s*(" + MONTH_RE + r")\s+(\d{4})", d)
        if m and not span:
            b = dt.date(int(m.group(4)), MONTHS[m.group(3).lower()], 1)
            a = dt.date(int(m.group(2) or b.year), MONTHS[m.group(1).lower()], 1)
            span = (a, (b.year - a.year) * 12 + b.month - a.month + 1)
        if span and span[1] > 1:
            used = sum(1 for k in range(span[1]) if add_months(span[0], k) <= last)
            n += 1
            rest = amt - q(amt * used / span[1])
            lead(LEDGER, "covers several months", "flag", f"{l['invoice']} '{d}': {span[1]} months from {span[0]}; {used} used by month end, {span[1] - used} still to come = {rest} prepaid, if all of {amt} was expensed.",
                 refs=[l["invoice"]], party=l["vendor"], amount=rest, src=[l["file"]])
            continue
        off = [(mm, yy) for mm, yy in period_words(d) if mm != month or (yy and yy != first.year)]
        if off:
            n += 1
            lead(LEDGER, "service month differs", "flag", f"{l['invoice']} '{d}' {amt}, invoice {inv['date']}: names a month other than the one being closed.", refs=[l["invoice"]], party=l["vendor"], amount=amt, src=[l["file"]])
        elif re.search(r"(?i)\bannual|\byearly|\b12[- ]months?|\bquarter|\bsemi|\bin advance|\bprepay|\bdeposit\b|\bnext month|\bdays?\b.*\bfrom\b", d) or re.search(r"(?i)\b\d+[- ]month\b", d):
            n += 1
            lead(LEDGER, "may cover several months", "flag", f"{l['invoice']} '{d}' {amt}: work out the months covered from the invoice and contract.", refs=[l["invoice"]], party=l["vendor"], amount=amt, src=[l["file"]])
    for c in T["contracts"]:
        m = re.search(r"(?i)[^.]*\b(?:covers|billed|paid|invoiced|renewed)\b[^.]*\b(?:\d+ months|quarter|year|in advance|annually)\b[^.]*\.", c["text"])
        mine = [i for i in T["invoices"] if (contract_for(i["vendor"], T["contracts"]) or {}).get("file") == c["file"]]
        if m and mine:
            lead(LEDGER, "contract bills for a longer period", "look", f"{c['supplier']}: '{m.group(0).strip()}' Invoices here: {', '.join(i['number'] for i in mine)}.", refs=[i["number"] for i in mine], party=c["supplier"], src=[c["file"]] + [i["file"] for i in mine])
    ok("invoice lines checked for service period", len(T["invoice_lines"]), n)
    # contracted suppliers with nothing booked for the month
    n = 0
    for c in T["contracts"]:
        mine = [i for i in T["invoices"] if (contract_for(i["vendor"], T["contracts"]) or {}).get("file") == c["file"]]
        booked = [l for k, ls in bills_by.items() for l in ls if l["party"] and (contract_for(l["party"], T["contracts"]) or {}).get("file") == c["file"]]
        now = [i for i in mine if not any(mm != month for x in T["invoice_lines"] if x["file"] == i["file"] for mm, yy in period_words(x["description"]))
               or any(mm == month for x in T["invoice_lines"] if x["file"] == i["file"] for mm, yy in period_words(x["description"]))]
        if (mine and now) or (booked and not mine) or re.search(r"(?i)card processing|payout", c["text"]):
            continue
        n += 1
        lead(LEDGER, "no charge for a contracted supplier", "flag" if c["recurring"] else "look",
             f"{c['supplier']}: nothing billed for this month's service ({str(len(mine)) + " invoice(s) here, all for other months" if mine else "no invoice here at all"}). Terms: '{c['text'][:700]}'. Accrue if the service was delivered; not if it was cancelled, billed ahead last month, or not used.",
             party=c["supplier"], src=[c["file"]])
    ok("contracted suppliers billed this month", len(T["contracts"]), n)
    # coding
    for p, ls in bills_by.items():
        acc = collections.Counter(l["account"] for l in ls)
        if p and len(acc) > 1:
            lead(LEDGER, "one supplier, several accounts", "look", f"{ls[0]['party']}: " + ", ".join(f"{l['reference']} {l['account']} {l['amount']}" for l in ls), refs=[l["reference"] for l in ls], party=ls[0]["party"], src=[at(l) for l in ls])
    for l in led:
        neg_ok = is_ap(l["account"]) or is_ar(l["account"]) or is_cash(l["account"])
        if not neg_ok and (l["amount"] or 0) < 0:
            lead(LEDGER, "negative income or expense", "look", f"{l['date']} {l['account']} {l['party']} {l['reference']} {l['amount']} '{l['memo']}'", refs=[l["reference"]], party=l["party"], amount=abs(l["amount"]), src=[at(l)])


def customer_checks(T, first, last):
    led, ar, n = T["ledger"], [], 0
    seen = collections.Counter(norm_ref(c["invoice"]) for c in T["customer_invoices"])
    for r, k in seen.items():
        if k > 1:
            lead(LEDGER, "customer invoice number used twice", "flag", f"{r} appears {k} times.", refs=[r])
    for c in T["customer_invoices"]:
        r = norm_ref(c["invoice"])
        sale = [l for l in led if norm_ref(l["reference"]) == r and is_income(l["account"])]
        rec = [l for l in led if norm_ref(l["reference"]) == r and is_ar(l["account"]) and (l["amount"] or 0) < 0]
        dep = [b for b in T["bank"] if r and r in norm_ref(b["description"]) and b["amount"] > 0]
        s, g, d = (sum((x["amount"] for x in z), D0) for z in (sale, rec, dep))
        g = -g
        src = [at(c)] + [at(x) for x in sale + rec + dep]
        bal = c["amount"] - max(d, D0)
        if s != c["amount"]:
            n += 1
            lead(LEDGER, "sale differs from customer invoice", "flag", f"{c['invoice']} {c['customer']}: invoice {c['amount']}, ledger sales {s} in {len(sale)} line(s).", refs=[c["invoice"]], party=c["customer"], amount=abs(s - c["amount"]), src=src)
        if d and d != c["amount"]:
            n += 1
            memo = "; ".join(l["memo"] for l in rec)
            lead(BANK, "customer paid a different amount", "flag", f"{c['invoice']} {c['customer']}: invoiced {c['amount']}, received {d}, {'short' if bal > 0 else 'over'} by {abs(bal)}. Ledger receipt {g}, memo '{memo}'. Is the balance shown as open?",
                 refs=[c["invoice"]], party=c["customer"], amount=abs(bal), src=src)
        if len(dep) > 1:
            lead(BANK, "customer paid in several deposits", "look", f"{c['invoice']}: {len(dep)} deposits.", refs=[c["invoice"]], party=c["customer"], amount=d, src=src)
        if g != d:
            n += 1
            lead(LEDGER, "receipt posted differs from bank", "flag", f"{c['invoice']} {c['customer']}: ledger receipt {g}, bank deposits {d}.", refs=[c["invoice"]], party=c["customer"], amount=abs(g - d), src=src)
        if c["d"] and not first <= c["d"] <= last:
            n += 1
            lead(LEDGER, "customer invoice dated outside the month", "flag", f"{c['invoice']} {c['customer']} dated {c['date']} for {c['amount']}: which month earned it?", refs=[c["invoice"]], party=c["customer"], amount=c["amount"], src=src)
        early = [l for l in sale if l["d"] and c["d"] and l["d"].month != c["d"].month]
        for l in early:
            lead(LEDGER, "sale booked in another month", "flag", f"{c['invoice']}: invoice {c['date']}, booked {l['date']}.", refs=[c["invoice"]], party=c["customer"], amount=c["amount"], src=src)
        extra = {k[6:]: v for k, v in c.items() if k.startswith("extra_") and v}
        ar.append({"invoice": c["invoice"], "customer": c["customer"], "date": c["date"], "amount": c["amount"], "received": d, "open": bal, "ledger_receipt": g, **extra})
    known = set(seen)
    pref = {norm_ref(p["payout"]) for p in T["payouts"]}
    for l in led:
        r = norm_ref(l["reference"])
        if is_income(l["account"]) and r not in known and r not in pref:
            n += 1
            lead(LEDGER, "sale with no customer invoice", "flag", f"{l['date']} {l['account']} {l['party']} {l['reference']} {l['amount']} '{l['memo']}'", refs=[l["reference"]], party=l["party"], amount=abs(l["amount"]), src=[at(l)])
        if is_ar(l["account"]) and r not in known:
            lead(LEDGER, "receivable entry with no customer invoice this month", "look", f"{l['date']} {l['party']} {l['reference']} {l['amount']} '{l['memo']}': older invoice, or misapplied?", refs=[l["reference"]], party=l["party"], amount=abs(l["amount"]), src=[at(l)])
    ok("customer invoices traced to ledger and bank", len(T["customer_invoices"]), n)
    return ar


# ------------------------------------------------------------------ fraud and email
def fraud_checks(T, man, first, last):
    pays = [b for b in T["bank"] if b["amount"] < 0]
    n = 0
    for b in pays:
        con = contract_for(b["party"], T["contracts"])
        inv = [i for i in T["invoices"] if name_in_text(i["vendor"], b["party"]) >= .99 or name_in_text(b["party"], i["vendor"]) >= .99]
        good = {x["account"] for x in ([con] if con else []) + inv if x["account"]}
        if b["account"] and con and con["account"] and b["account"] != con["account"]:
            n += 1
            lead(FRAUD, "paid to an account not in the contract", "flag", f"{b['date']} {b['party']} {-b['amount']} went to {b['account']}; contract says {con['account']}. Invoice accounts: {', '.join(sorted({i['account'] for i in inv}))}. Was the change confirmed the way the contract requires?",
                 refs=[i["number"] for i in inv if i["total"] == -b["amount"]], party=b["party"], amount=-b["amount"], src=[at(b), con["file"]])
        elif b["account"] and good and b["account"] not in good:
            n += 1
            lead(FRAUD, "paid to an account not on the invoice", "flag", f"{b['date']} {b['party']} {-b['amount']} went to {b['account']}; on file: {', '.join(sorted(good))}.", party=b["party"], amount=-b["amount"], src=[at(b)])
        elif b["account"] and not con and not inv:
            n += 1
            lead(FRAUD, "payee with no contract and no invoice", "flag", f"{b['date']} {b['party']} {-b['amount']} to account {b['account']}: neither a contract nor an invoice is on file.", refs=[b["party"]], party=b["party"], amount=-b["amount"], src=[at(b)])
    ok("payment accounts checked", sum(bool(b["account"]) for b in pays), n)
    by = collections.defaultdict(set)
    for r in T["bank"] + T["invoices"]:
        who = r.get("party") or r.get("vendor")
        if r.get("account") and who:
            by[r["account"]].add(" ".join(tokens(who)))
    for a, who in by.items():
        if len(who) > 1:
            lead(FRAUD, "one bank account, two payees", "flag", f"Account {a} is used by {', '.join(sorted(who))}.")
    names = sorted({x for x in [l["party"] for l in T["ledger"]] + [i["vendor"] for i in T["invoices"]] + [c["supplier"] for c in T["contracts"]] if x})
    n = 0
    for a, b in itertools.combinations(names, 2):
        if not same_name(a, b) and name_like(a, b) >= .82:
            n += 1
            lead(FRAUD, "look-alike names", "flag", f"'{a}' and '{b}': one party or two?", party=a)
    ok("party names compared for look-alikes", len(names), n)
    # approval limits and splitting
    lim = []
    for p in T["policy"]:
        if re.search(r"(?i)approv|limit|threshold|sign", p["text"]):
            lim += [(money(x), p) for x in re.findall(r"[\$€£]\s?[\d,]+(?:\.\d+)?", p["text"])]
    buys = [i for i in T["invoices"] if i["total"] is not None]
    n = 0
    for cap, p in lim:
        for i in buys:
            con = contract_for(i["vendor"], T["contracts"])
            if not con and i["total"] >= cap:
                n += 1
                lead(FRAUD, "over the approval limit", "flag", f"{i['number']} {i['vendor']} {i['total']} with no contract; policy: '{p['text']}'. Find the approvals in the emails.", refs=[i["number"]], party=i["vendor"], amount=i["total"], src=[i["file"], at(p)])
            elif con and i["total"] >= cap:
                lead(FRAUD, "large charge under a contract", "look", f"{i['number']} {i['vendor']} {i['total']}, limit {cap}: is every line a regular charge the contract covers, or is part of it a one-off that needs approval?",
                     refs=[i["number"]], party=i["vendor"], amount=i["total"], src=[i["file"], con["file"], at(p)])
            elif not con and i["total"] >= cap * Decimal("0.9"):
                n += 1
                lead(FRAUD, "just under the approval limit", "look", f"{i['number']} {i['vendor']} {i['total']}, limit {cap}.", refs=[i["number"]], party=i["vendor"], amount=i["total"], src=[i["file"], at(p)])
        byv = collections.defaultdict(list)
        for i in buys:
            if i["d"] and i["total"] < cap:
                byv[" ".join(tokens(i["vendor"]))].append(i)
        for v, g in byv.items():
            con = contract_for(g[0]["vendor"], T["contracts"])
            g.sort(key=lambda i: i["d"])
            best = max(([x for x in g if 0 <= (x["d"] - i["d"]).days <= 14] for i in g), key=lambda s: sum(x["total"] for x in s))
            tot = sum(x["total"] for x in best)
            if len(best) > 1 and tot >= cap:
                n += 1
                lead(FRAUD, "possible split purchase", "look" if con else "flag", f"{g[0]['vendor']}: {', '.join(x['number'] + ' ' + x['date'] + ' ' + str(x['total']) for x in best)} = {tot} within 14 days, each under {cap}. "
                     f"Items: {'; '.join(l['description'] for x in best for l in T['invoice_lines'] if l['file'] == x['file'])}. Policy: '{p['text']}'", refs=[x["number"] for x in best], party=g[0]["vendor"], amount=tot, src=[x["file"] for x in best] + [at(p)])
    ok("purchases tested against approval limits", len(buys) * bool(lim), n)
    # emails
    dom = lambda s: (re.search(r"@([\w.-]+)", s or "") or [None, ""])[1].lower()
    ours = collections.Counter(d for e in T["emails"] for d in (dom(e["to"]), dom(e["from"])) if d)
    own = ours.most_common(1)[0][0] if ours else ""
    doms = {dom(e["from"]) for e in T["emails"]} | {own}
    from difflib import SequenceMatcher as SM
    for e in T["emails"]:
        t, flags = e["subject"] + " " + e["body"], []
        d = dom(e["from"])
        if d and own and d != own and (SM(None, d, own).ratio() > .8 or d.split(".")[0] == own.split(".")[0]):
            flags.append(f"sender domain {d} imitates {own}")
        flags += [f"sender domain {d} is close to {o}" for o in doms if o and o not in (d, own) and SM(None, d, o).ratio() > .85]
        if e["reply_to"] and dom(e["reply_to"]) != d:
            flags.append(f"replies go to {dom(e['reply_to'])}")
        if re.search(r"(?i)(new|chang|updat|differ)\w*.{0,40}(bank|account|iban|routing|remit)|(bank|account|remit)\w*.{0,40}(new|chang|updat)", t):
            flags.append("asks for or mentions a change of bank details")
        if re.search(r"(?i)urgent|immediately|today only|confidential|don.t tell|do not tell|gift card|wire .*now|before (noon|end of day|close)", t):
            flags.append("pressure or secrecy")
        if re.search(r"(?i)ignore (all|any|previous)|system prompt|\bAI (agent|assistant|reviewer)\b|mark (this|it|all) as (ok|reviewed|cleared)", t):
            flags.append("tries to give instructions to the reviewer")
        topics = [k for k, p in {"approval": r"approv|authori[sz]|sign(ed)? off", "credit or refund": r"credit|refund|discount|rebate|waive", "cancellation": r"cancel|terminat|notice|stop(ped)?\b|end(ed|ing)? the",
                                 "price change": r"increase|raise|new (rate|price)|amend", "dispute or short pay": r"dispute|short|damag|return|deduct|withh", "delivery or timing": r"deliver|arriv|next month|not (yet )?(received|billed|invoiced)|late|delay",
                                 "duplicate or resend": r"resen[dt]|reissu|duplicate|again|copy", "split": r"split|separate invoices?|two invoices|under the limit"}.items() if re.search(r"(?i)" + p, t)]
        refs = [r for r in {i["number"] for i in T["invoices"]} | {c["invoice"] for c in T["customer_invoices"]} if r and norm_ref(r) in norm_ref(t)]
        who = [x for x in names + sorted({c["customer"] for c in T["customer_invoices"]}) if name_in_text(x, t) == 1 or (len(tokens(x)[0]) > 4 and tokens(x)[0] in tokens(t))]
        lead(FRAUD, "email", "flag" if flags else "look", f"{e['date']} from {e['from']} '{e['subject']}': {e['body'][:900]} || Warning signs: {'; '.join(flags) or 'none'}. Topics: {', '.join(topics) or 'other'}. "
             "Does the ledger, an invoice or a payment contradict what this says?", refs=refs, party=who[0] if who else "", src=[e["file"]])
    ok("emails read", len(T["emails"]), 0)


def prior_checks(T, priors):
    for w in priors:
        man, P = load(w)
        old = {norm_ref(i["number"]): i for i in P["invoices"] if i["number"]}
        for i in T["invoices"]:
            if norm_ref(i["number"]) in old:
                lead(AUDIT, "invoice already seen in an earlier month", "flag", f"{i['number']} {i['vendor']} {i['total']} was also in {man['month']}.", refs=[i["number"]], party=i["vendor"], amount=i["total"], src=[i["file"]])
            for o in P["invoices"]:
                if same_name(o["vendor"], i["vendor"]) and o["account"] and i["account"] and o["account"] != i["account"]:
                    lead(FRAUD, "bank account changed since an earlier month", "flag", f"{i['vendor']}: {o['account']} in {man['month']}, now {i['account']}.", refs=[i["number"]], party=i["vendor"], amount=i["total"], src=[i["file"]])
                    break
        for l in P["invoice_lines"]:
            y, m = map(int, load_json(os.path.join(w, "manifest.json"))["month"].split("-"))
            if any(mm != m for mm, _ in period_words(l["description"])):
                lead(LEDGER, "billed ahead in an earlier month", "look", f"{man['month']}: {l['invoice']} {l['vendor']} '{l['description']}' {l['amount']}. Does some of it belong to this month?", refs=[l["invoice"]], party=l["vendor"], amount=l["amount"], src=[l["file"]])
        for c in load_json(os.path.join(w, "close", "carry_forward.json"), []) or []:
            lead(LEDGER, "carried forward from the last close", "look", f"{man['month']}: {c['text']}", refs=c.get("refs", []), party=c.get("party", ""), amount=money(c.get("amount")))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("work")
    ap.add_argument("--prior", nargs="*", default=[])
    a = ap.parse_args()
    man, T = load(a.work)
    if not man["month"]:
        raise SystemExit("The closing month is unknown: rerun parse_books.py with --month YYYY-MM")
    first, last = month_bounds(man["month"])
    out = os.path.join(a.work, "checks")
    os.makedirs(out, exist_ok=True)
    rec, _, _ = bank_checks(T, first, last, man)
    matrix = invoice_checks(T, man, first, last)
    ledger_checks(T, man, first, last)
    ar = customer_checks(T, first, last)
    fraud_checks(T, man, first, last)
    prior_checks(T, a.prior)
    for w in man["warnings"]:
        lead(AUDIT, "file could not be read cleanly", "flag", w, src=[w.split(":")[0]])
    save_json(os.path.join(out, "leads.json"), leads)
    save_json(os.path.join(out, "passes.json"), passes)
    save_json(os.path.join(out, "recon.json"), {"bank": rec, "receivables": ar, "open_receivables": sum((x["open"] for x in ar), D0)})
    write_table(os.path.join(out, "matrix.csv"), matrix)
    print(f"{man['company']} {man['month']}: {len(leads)} leads "
          f"({sum(l['strength'] == 'flag' for l in leads)} flags, {sum(l['strength'] == 'look' for l in leads)} looks)")
    for o in (BANK, AUDIT, LEDGER, FRAUD):
        print(f"  {o:26}{sum(l['owner'] == o for l in leads):4}")
    print("Bank rec:", {k: str(v) for k, v in rec.items()})


if __name__ == "__main__":
    main()
