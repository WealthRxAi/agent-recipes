# Free skill: month-end-close

A reusable skill for Claude that checks a company's month-end books. One lead agent plans, four specialists work side by side (bank, invoices and contracts, ledger, email fraud), and scripts do the math.

It comes from the SalStack Labs video **Opus 5.6 vs Sonnet 5.6: I Hid 129 Mistakes in 12 Companies**.

## Get it

- **Claude app:** download [`month-end-close.zip`](month-end-close.zip) and upload it as a skill.
- **Claude Code:** copy the [`month-end-close`](month-end-close) folder into `~/.claude/skills/`.

Then give Claude a month folder and say: *"Use the month-end-close skill on this folder."* The expected files are listed at the top of [`SKILL.md`](month-end-close/SKILL.md).

## What the test showed

Twelve invented companies, 491 files, 129 planted mistakes, one run per setup:

| Setup | Found | False alarms |
|---|---|---|
| Opus 5.6, one prompt | 124 | 0 |
| Sonnet 5.6, one prompt | 124 | 0 |
| Sonnet 5.6 running this skill | 129 | 0 |

Opus 5.6 was not tested with the skill, so this shows what the skill adds, not which model is stronger. The skill run took longer than Sonnet alone and used more tokens.

## Before you rely on it

Work on a copy of your files and have a person check every finding. The skill proposes entries; it never posts, pays or emails. Your real books will differ from the test. This is not accounting advice.

MIT licensed, like the rest of this repo.
