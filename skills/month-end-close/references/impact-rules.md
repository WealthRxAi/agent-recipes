# Impact rules

One root cause is one finding. If a duplicate invoice was also paid, that is one finding, with the payment as evidence.
If one document has two separate errors (a wrong rate and a missed discount), that is two findings, and their amounts must not overlap.

| Situation | Impact |
|---|---|
| Duplicate invoice | Full total of the second copy |
| Same invoice paid twice | The extra payment |
| Price above contract | (billed price - contract price) x quantity, plus any percentage fee or tax charged on the excess |
| Above a cap without written approval | (quantity - cap) x price |
| Tier, discount or minimum misapplied | billed total - total repriced under the contract |
| Agreed credit not deducted | The credit |
| Tax on exempt goods | The tax on the exempt items only, not on taxable items on the same invoice |
| Card or processor fee | charged - (gross x rate + transactions x fixed fee), rounded to cents per payout |
| Foreign currency | absolute difference between booked and (foreign total x rate for the date the contract names) |
| Charged after cancellation | Charges for service after the notice period ends |
| No invoice or contract | The whole payment |
| Bank details changed without the required confirmation | Everything paid to, or requested for, the new account |
| Purchase over the approval limit, or split to stay under it | The combined purchase |
| Customer paid short or over | invoiced - received |
| Cost covering later months | cost x months after this one / total months covered. The part for this month stays an expense |
| Cost or sale for another month | The part belonging to the other month |
| Service delivered, not billed | The contract price for the month. If usage-based, the best supported estimate, marked as an estimate |
| Wrong amount booked | absolute difference between booked and correct |
| Posted twice, posted to the wrong account, or missing | The amount of the posting |

Usual entries (`Supplier refunds receivable`, `Prepaid expenses` and `Accrued expenses` can be new accounts):

- Overcharge, duplicate or fee error already booked: Dr Supplier refunds receivable, Cr the expense. If it is booked but not yet paid: Dr Accounts payable, Cr the expense.
- Second payment missing from the ledger: Dr Supplier refunds receivable, Cr Cash.
- Prepaid or next month's cost: Dr Prepaid expenses, Cr the expense.
- Accrual: Dr the expense, Cr Accrued expenses.
- Short payment that stays owed: no entry if the ledger still carries the balance; the fix is to reopen the invoice. If it was written off, reverse the write-off.
- Unsupported payment: no entry until someone explains it.
