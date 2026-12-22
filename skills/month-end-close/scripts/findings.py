#!/usr/bin/env python3
"""Check, combine and score findings files.

  python3 findings.py validate <work> <file.json>   schema, refs, quotes, math
  python3 findings.py merge    <work>               findings/*.json -> close/draft.json
  python3 findings.py coverage <work> <file.json>   every lead must be a finding or cleared with a reason
  python3 findings.py score    <file.json> <key.json>   practice months only, after the review is final

validate opens the source behind every quote and recomputes every math expression, so a
finding that passes is at least built on words and numbers that are really there.
"""
import collections
import glob
import os
import sys
from decimal import Decimal

from books_lib import load_json, money, norm_ref, q, read_table, save_json, squash, tokens
from calc import evaluate

TYPES = {"duplicate_invoice", "duplicate_payment", "overcharge", "above_cap", "missing_discount_or_credit", "tax_error", "fee_error",
         "fx_error", "charged_after_cancellation", "unsupported_payment", "bank_detail_change", "approval_breach", "suspicious_party",
         "customer_short_pay", "customer_overpay", "prepaid", "cutoff", "missing_accrual", "missing_entry", "wrong_amount", "wrong_account",
         "duplicate_posting", "missing_deposit", "invoice_arithmetic", "other"}


def texts(work):
    man = load_json(os.path.join(work, "manifest.json"))
    out = {}
    for f in man["files"]:
        p = os.path.join(work, f.get("text") or "")
        out[f["file"]] = open(p, encoding="utf-8", errors="replace").read() if f.get("text") and os.path.exists(p) else ""
    return out


def known_refs(work):
    t = lambda n: read_table(os.path.join(work, "tables", n + ".csv"))
    refs = {norm_ref(x) for n, c in (("invoices", "number"), ("ledger", "reference"), ("payouts", "payout"), ("customer_invoices", "invoice"),
                                     ("ledger", "party"), ("bank", "party"), ("contracts", "supplier"), ("invoices", "vendor")) for x in (r[c] for r in t(n)) if x}
    return refs | {norm_ref(f) for f in texts(work)}


def problems(f, src, refs, final=False):
    bad, w = [], f.get("id") or f.get("issue", "?")[:40]
    say = lambda m: bad.append(f"{w}: {m}")
    for k in ("id", "type", "issue", "refs", "impact", "math", "evidence", "innocent_explanations_checked", "fix"):
        if f.get(k) in (None, "", []):
            say(f"'{k}' is missing")
    if f.get("type") not in TYPES:
        say(f"type '{f.get('type')}' is not in the list")
    for r in f.get("refs") or []:
        if norm_ref(r) not in refs:
            say(f"ref '{r}' is not in any table; use an invoice, payout or ledger reference, or the party name")
    try:
        v = q(evaluate(f["math"]))
        if v != q(money(f["impact"])):
            say(f"math gives {v}, impact says {f['impact']}")
    except Exception as e:
        say(f"math '{f.get('math')}' cannot be computed ({e})")
    for e in f.get("evidence") or []:
        name = e.get("file", "")
        if "absent" in e:
            group = [t for n, t in src.items() if n.startswith(name)]
            if not name or (name not in src and not name.endswith("/")):
                say(f"absence check needs a folder ('invoices/') or a file, got '{name}'")
            elif any(squash(e["absent"]) in squash(t) for t in group):
                say(f"'{e['absent']}' is claimed absent from {name} but is there")
        elif name not in src:
            say(f"evidence file '{name}' does not exist")
        elif len(squash(e.get("quote", ""))) < 4 or squash(e["quote"]) not in squash(src[name]):
            say(f"quote not found in {name}: '{e.get('quote', '')[:70]}'")
    for x in f.get("entries") or []:
        if not (x.get("debit") and x.get("credit")) or money(x.get("amount")) is None or money(x["amount"]) <= 0:
            say("each entry needs debit, credit and a positive amount")
    if final:
        r = f.get("review") or {}
        if not r.get("reopened"):
            say("the lead has not recorded what was reopened (review.reopened)")
        if r.get("verdict") not in ("confirmed", "corrected"):
            say("review.verdict must be 'confirmed' or 'corrected'; a false alarm goes to 'dropped'")
    return bad


def validate(work, path, final=False):
    data, src, refs, bad = load_json(path), texts(work), known_refs(work), []
    ids = collections.Counter(f.get("id") for f in data.get("findings", []))
    bad += [f"id {i} used {n} times" for i, n in ids.items() if n > 1]
    for f in data.get("findings", []):
        bad += problems(f, src, refs, final)
    for c in data.get("cleared", []):
        if not c.get("why_ok") or not (c.get("refs") or c.get("lead_ids")):
            bad.append(f"cleared item {c.get('refs')} needs why_ok and refs or lead_ids")
    return bad


def same_issue(a, b):
    ra, rb = ({norm_ref(r) for r in x["refs"]} for x in (a, b))
    who = tokens(a.get("party", "")) == tokens(b.get("party", "")) and a.get("party")
    return money(a["impact"]) == money(b["impact"]) and bool(ra & rb or who)


def merge(work):
    groups, cleared, quest, cover = [], [], [], {}
    for p in sorted(glob.glob(os.path.join(work, "findings", "*.json"))):
        d = load_json(p)
        who = d.get("agent") or os.path.basename(p)[:-5]
        cover[who] = d.get("coverage", {})
        cleared += [dict(c, by=who) for c in d.get("cleared", [])]
        quest += d.get("open_questions", [])
        for f in d.get("findings", []):
            f = dict(f, by=who)
            g = next((g for g in groups if same_issue(g[0], f)), None)
            g.append(f) if g else groups.append([f])
    groups.sort(key=lambda g: -money(g[0]["impact"]))
    out = []
    for n, g in enumerate(groups, 1):
        g.sort(key=lambda f: -len(f["evidence"]))
        f = dict(g[0], id=f"F{n:02}")
        f["lead_ids"] = sorted({i for x in g for i in x.get("lead_ids", [])})
        f["also_reported"] = [{k: x.get(k) for k in ("by", "type", "issue", "impact", "math", "refs")} for x in g[1:]]
        f["review"] = {"verdict": "", "reopened": "", "note": ""}
        out.append(f)
    tidy = {}                                 # one entry per innocent item, however many cleared it
    for c in cleared:
        k = tuple(sorted(norm_ref(r) for r in c.get("refs") or [])) or tuple(c.get("lead_ids", []))
        t = tidy.setdefault(k, dict(c, lead_ids=[], by=[], other_reasons=[]))
        t["lead_ids"] = sorted(set(t["lead_ids"]) | set(c.get("lead_ids", [])))
        t["by"] = sorted(set(t["by"]) | {c["by"]})
        if c["why_ok"] != t["why_ok"]:
            t["other_reasons"].append(c["why_ok"])
        if c.get("report", True):
            t["report"] = True
    cleared = list(tidy.values())
    man = load_json(os.path.join(work, "manifest.json"))
    os.makedirs(os.path.join(work, "close"), exist_ok=True)
    save_json(os.path.join(work, "close", "draft.json"), {"company": man["company"], "month": man["month"], "findings": out, "cleared": cleared,
                                                         "dropped": [], "open_questions": quest, "coverage": cover})
    print(f"{len(out)} distinct findings, {len(cleared)} cleared items -> close/draft.json")
    for f in out:
        print(f"  {f['id']} {f['type']:24}{f['impact']:>12}  {','.join(f['refs'])}  [{f['by']}{' +' + str(len(f['also_reported'])) if f['also_reported'] else ''}]")
    for i, a in enumerate(out):
        for b in out[i + 1:]:
            if {norm_ref(r) for r in a["refs"]} & {norm_ref(r) for r in b["refs"]}:
                print(f"  ! {a['id']} and {b['id']} share a document: two separate errors, or one error with two amounts? Settle it.")
    leads = {i: f["id"] for f in out for i in f["lead_ids"]}
    for c in cleared:
        hit = [f"{i} ({leads[i]})" for i in c.get("lead_ids", []) if i in leads]
        if hit:
            print(f"  ! {', '.join(c['by'])} cleared {', '.join(hit)}, which another specialist reported: '{c['why_ok'][:120]}'")


def coverage(work, path):
    d, leads = load_json(path), load_json(os.path.join(work, "checks", "leads.json"))
    done = {i for k in ("findings", "cleared", "dropped") for x in d.get(k, []) for i in x.get("lead_ids", [])}
    return [l for l in leads if l["id"] not in done]


def score(path, key):
    got, want = list(load_json(path)["findings"]), load_json(key)
    hits, left = 0, list(got)
    for w in want["issues"]:
        refs = {norm_ref(r) for r in w["refs"]}
        c = [f for f in left if refs & {norm_ref(r) for r in f["refs"] + [f.get("party", "")]}]
        c.sort(key=lambda f: abs(money(f["impact"]) - money(w["impact"])))
        if c and abs(money(c[0]["impact"]) - money(w["impact"])) <= Decimal("0.01"):
            hits += 1
            left.remove(c[0])
            print(f"  match   {w['impact']:>10}  {w['issue']}")
        else:
            print(f"  {'AMOUNT' if c else 'MISSED'}  {w['impact']:>10}  {w['issue']}" + (f"  (we said {c[0]['impact']})" if c else ""))
            if c:
                left.remove(c[0])
    for f in left:
        print(f"  EXTRA   {f['impact']:>10}  {f['issue']}")
    print(f"{hits} of {len(want['issues'])} matched on item and amount, {len(left)} extra")
    return hits == len(want["issues"]) and not left


if __name__ == "__main__":
    a = sys.argv[1:]
    if len(a) == 3 and a[0] == "validate":
        bad = validate(a[1], a[2], final=os.path.basename(a[2]) == "final.json")
        print("\n".join(bad) or "All findings pass.")
        sys.exit(bool(bad))
    elif len(a) == 2 and a[0] == "merge":
        merge(a[1])
    elif len(a) == 3 and a[0] == "coverage":
        gap = coverage(a[1], a[2])
        for l in gap:
            print(f"{l['id']} [{l['owner']}] {l['strength']} {l['check']}: {l['text'][:220]}")
        print(f"{len(gap)} leads still have no answer" if gap else "Every lead is answered.")
        sys.exit(bool(gap))
    elif len(a) == 3 and a[0] == "score":
        sys.exit(not score(a[1], a[2]))
    else:
        sys.exit(__doc__)
