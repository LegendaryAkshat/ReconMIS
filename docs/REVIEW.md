# Walkthrough and live changes

## Trace one payment

1. Run the CLI and open the dashboard. Pick a month. Explain why the posting date, voucher date and bank date answer different questions.
2. In **Transaction trail**, search an invoice reference. Read the invoice gross, expected cash, voucher and settlement evidence. Follow both links in the same group.
3. Open **Exceptions**, filter to amount differences and inspect a voucher. A plausible link can coexist with a difference. The original entries stay unchanged.
4. Open **Cash bridge**. Start from the book balance and add signed differences to reach the statement. A zero residual validates the arithmetic. Pair accuracy needs an independent key or supporting documents.

## Code map

| Question | Inspect | What to explain |
| --- | --- | --- |
| What prevents duplicate imports? | `ledger.load`, `storage.persist` | Validate by source ID and publish a complete replacement snapshot. A separate business duplicate has a distinct ID. |
| Why integer paise? | `ledger.paise`, `settlement.expected` | Parse decimal text once. Round the withholding to rupees before subtraction. Retain paise for matching and accumulation. |
| Why trust a name? | `identity.Directory` | A name narrows the pool. Date, direction, settled amount, cheque and reference evidence decide the link. |
| How are groups built? | `engine.Engine.batches`, `assign_groups` | Search bounded same-party sums. Join each accepted edge into a connected component. Never sum the same bank line once per edge. |
| How do part payments affect MIS? | `mis.report` | Carry gross until cumulative allocations cover expected settlement. Recompute by voucher month. |
| What can the model change? | `compiler.compile_rules`, `rules.validate`, `rules.execute` | A typed plan controls classification, formatting and flags. The deterministic core remains independent. |

## Three practice changes

**1. Change an approval threshold.** Copy the policy to a private file. Edit the threshold and run with `--compile-only --offline`. Compare the new plan's numeric condition and hash. Rerun with `--rules` and compare standard-record flags. Core links and MIS should stay identical.

**2. Change the cheque window.** Find the date comparison in `Engine.candidates`. First add a test for a cheque clearing exactly on the proposed boundary and one a day later. Use matching cheque numbers, then try different numbers. A date change alone must never override a conflicting number.

**3. Investigate a near miss.** Use a synthetic case with two equally plausible invoices. Confirm it produces `needs_review`, add the correct reference, then check the allocation and outstanding balance. Do this in a test fixture so the supplied files remain intact.

## Inspect the database

Use a SQLite client on `output/reconmis.sqlite3`. Bind `:record_id` to a voucher ID to see every edge in its settlement.

```sql
SELECT match_id, left_source, left_id, right_source, right_id, reason
FROM links
WHERE match_id IN (
  SELECT match_id FROM links
  WHERE (left_source = 'tally' AND left_id = :record_id)
     OR (right_source = 'tally' AND right_id = :record_id)
)
ORDER BY left_source, left_id, right_id;
```

After a bonus run, inspect the policy responsible for a record.

```sql
SELECT s.source, s.source_id, s.category, s.flags, s.trace, p.plan
FROM standard_records AS s
JOIN rule_version AS p ON p.hash = s.version
WHERE s.source = :source AND s.source_id = :record_id;
```

## Limits worth discussing

- With sparse history, an inferred rate can be wrong. A client-supplied effective-dated TDS master would supersede the prior.
- Common names, repeated amounts and large batches may need remittance advice. Preserving uncertainty keeps the review trail honest.
- The first matching category wins. Review overlapping conditions and test new policy language before relying on it.
- An offline HTML snapshot works for one small account. Protect it like the source ledger. For multi-tenant access, move evidence behind authenticated, paginated queries.
