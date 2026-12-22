# Findings format

Each specialist writes one file, `<work>/findings/<agent-name>.json`. The lead's `close/final.json`
has the same shape plus `dropped` and a filled `review` on every finding.

```json
{
  "agent": "invoice-contract-auditor",
  "findings": [
    {
      "id": "A1",
      "type": "overcharge",
      "party": "Acme Freight",
      "refs": ["AF-201"],
      "issue": "Acme billed pallets at $9.50, contract says $8.00",
      "impact": "180.00",
      "math": "(9.50 - 8.00) * 120",
      "evidence": [
        {"file": "invoices/Acme_AF-201.pdf", "where": "line 1", "quote": "Pallets 120 9.50 1,140.00"},
        {"file": "contracts/Acme_agreement.pdf", "where": "section 2", "quote": "Pallets are $8.00 each"}
      ],
      "innocent_explanations_checked": "No amendment in the contract, no email agreeing a new price, invoice date is inside the term.",
      "fix": "Ask Acme for a $180.00 credit note.",
      "entries": [{"debit": "Supplier refunds receivable", "credit": "Freight", "amount": "180.00", "memo": "Overcharge on AF-201"}],
      "lead_ids": ["L012"]
    }
  ],
  "cleared": [
    {"refs": ["AF-201", "AF-202"], "looks_like": "duplicate invoice", "why_ok": "Contract calls for one invoice per warehouse; 201 is North, 202 is South.", "lead_ids": ["L014"]}
  ],
  "open_questions": ["Only what a person must answer because no file can."],
  "coverage": {"invoices repriced": 19, "invoices in folder": 19}
}
```

Rules, and why they exist:

- **issue**: one plain sentence naming the party or document, what happened, and what it should have been. It is the line the owner reads.
- **refs**: the document numbers exactly as printed. For a duplicate give both, for a split give every part. With no document, use the party name.
- **impact**: the dollars at stake in the home currency, to the cent. Take the rule from `impact-rules.md`, so two people get the same figure.
- **math**: an expression `calc.py` can run, no commas. It must equal `impact`. Raw figures go in, not a pre-computed answer.
- **evidence.file**: the path as listed in `manifest.json`. Cite both sides: what was charged or booked, and the rule or record it breaks.
- **evidence.quote**: copied from the file's text in `text/`. Spacing does not matter, words and digits do. `findings.py validate` looks it up.
- **Proving an absence**: `{"file": "invoices/", "absent": "Acme"}`. The validator searches every file under that folder.
- **innocent_explanations_checked**: what would make this fine, and where you looked for it. If you cannot fill this in, you have not finished checking.
- **entries**: proposed journal entries. Use the ledger's own account names for income and expense. Leave the list empty when only a status or a document is missing. Do not post anything.
- **lead_ids**: every lead from `checks/leads.json` this item answers. A lead can be answered by several items.
- **cleared**: a lead with an innocent answer, or anything else a reader would trip over. Say what proves it is fine. For a line with no document or party (payroll, bank fee) give `lead_ids` and leave `refs` empty. Add `"report": false` for routine clears that need no line in the report.

Types: `duplicate_invoice`, `duplicate_payment`, `overcharge`, `above_cap`, `missing_discount_or_credit`, `tax_error`, `fee_error`,
`fx_error`, `charged_after_cancellation`, `unsupported_payment`, `bank_detail_change`, `approval_breach`, `suspicious_party`,
`customer_short_pay`, `customer_overpay`, `prepaid`, `cutoff`, `missing_accrual`, `missing_entry`, `wrong_amount`, `wrong_account`,
`duplicate_posting`, `missing_deposit`, `invoice_arithmetic`, `other`.
