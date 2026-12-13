# ReconMIS

Reconcile SAP invoices with Tally vouchers and bank transactions. A single run produces a monthly MIS, a searchable offline dashboard, source-level exceptions and a SQLite audit database.

**Python 3.11+ · No runtime dependencies · SQLite · Integer paise**

## Run from a checkout

Put the three exported CSVs and `opening_balances.json` directly in a private `data/` directory. Use the complete snapshot, including open invoices from before the first reporting month. From the repository root, run

```sh
python run --input data --output output
```

On Windows, `.\run.cmd --input data --output output` works with Python on PATH. On Linux or macOS, use `./run` or `python3 run`. To install a command on PATH in an active virtual environment, use `python -m pip install .` and then `run --input data --output output`. The checkout command needs no installation or network.

Open **`output/dashboard.html`** in a browser. Pick a month, inspect a flagged record, or search **Transaction trail** for an invoice reference, source ID, party or group. Search includes earlier invoices. **Cash bridge** lists the signed adjustments between the book balance and the statement.

### Input contract

| Preferred filename | Primary key | Semantics |
| --- | --- | --- |
| `sap_invoices.csv` | Document No | Net, GST, gross and due date. Posting date drives recognition. |
| `tally_vouchers.csv` | Voucher No | Debit increases cash. Credit decreases cash. |
| `bank_statement.csv` | Txn ID | Credit increases cash. Debit decreases cash. Preserve statement order within a day. |
| `opening_balances.json` | as_of | ISO start date, `bank_statement_opening_balance` and `tally_bank_ledger_opening_balance` in rupees. |

The loader accepts UTF-8 with or without a BOM. Renamed CSVs are detected by a unique header match. Keep ID columns as text. Dates can be ISO, day-first with dots or slashes, or day plus English month abbreviation and two-digit year. Indian and international comma groupings are supported. Invalid money, contradictory IDs and inconsistent invoice arithmetic fail before reports are published. Balance breaks appear in the dashboard and console.

### Output contract

| File | Contents |
| --- | --- |
| `matches.csv` | One SAP–Tally or Tally–bank pair per row, with a settlement group, rule confidence and explanation. |
| `exceptions.csv` | One actionable issue per affected record. |
| `mis_summary.json` | Month-keyed figures in rupees, including ranked vendors. |
| `standard_records.csv` | Optional normalized rows when a policy is supplied. |
| `bank_bridge.json` | Book balance, signed adjustments, closing bank balance and unexplained difference. |
| `dashboard.html` | Standalone report containing financial data. Keep it private. |
| `reconmis.sqlite3` | Source fields, typed ledgers, estimates, allocations, links, exceptions, reports and optional rule traces. |
| `manifest.json` | SHA-256 checksums for the published files and the optional policy fingerprint. |

Use a dedicated output folder with one writer. Close open exports before rerunning. The database is rebuilt from the full input so corrections replace stale records. A core-only rerun moves the previous bonus CSV into `history/`. Files are replaced individually, with the manifest last. After an interrupted publish, rerun before consuming results.

## How cash is traced

1. **Resolve identity.** Normalize company suffixes, common abbreviations and bank transfer prefixes. Compare trading names against SAP by direction, then check the other direction for a possible wrong-side posting. A weak score or a close tie leaves the party unresolved. Extract references only from same-party SAP candidates. A reference alone cannot close an invoice.
2. **Estimate deductions.** For each party, count unambiguous single-invoice settlements at 0, 0.1, 1, 2, 5 and 10 percent. With no unique winner, start with 2 percent for sales or 0.1 percent for purchases. Expected cash equals gross less TDS on net rounded to the nearest whole rupee, ties to even. These rates describe the settlement model for this dataset.
3. **Match the bank.** Check repeated vouchers within three days against bank evidence. Exclude the later duplicate from matching while retaining it in the book balance. Match a monthly journal to its same-purpose lines only when the total agrees. Prioritize shared invoice references when the same party makes several equal payments. Then accept mutually unique signed amounts for a party or purpose, from four days before to five days after posting, extended to twelve days after for cheques. An explicit cheque number must agree.
4. **Resolve batches and variances.** A unique sum of two to six open vouchers can explain one deposit. Limit each search to 50,000 combinations. Check small cash differences up to the lesser of ₹100 and 1%, and equal amounts posted to opposite sides. Report a discrepancy on Tally. For a short batch credit, flag the lowest voucher ID once and name all affected vouchers in the note.
5. **Allocate invoices.** Reserve exact references whose settlement amounts agree. Then try a unique adjusted amount, a unique same-party sum, or a corroborating bank amount for a mistyped voucher. Only posted invoices qualify. Pair two instalments up to 90 days apart. A remaining marked part payment can use a unique reference or a unique 30–70% fraction in ten-point increments within ₹50. Unresolved allocations go to review. Unpaid invoices stay open.
6. **Group and explain.** Connected records share one match ID. A link may coexist with an amount exception. Confidence describes rule strength and has no statistical calibration. Review cases remain unallocated. Group IDs are local to a snapshot.

### Month-end conventions

- Revenue and expenses use net posted amounts before GST. Top vendors are ranked by net purchases, with name as a tie-breaker.
- Outstanding balances carry earlier open items forward. Until cumulative accepted voucher allocations cover expected cash, the full invoice gross remains outstanding. Settlement follows voucher date. A confirmed bank correction uses expected settlement on that voucher date.
- Cash flow uses statement transaction dates. Closing cash is the final statement balance or the previous close for an empty month. Unreconciled lines are **that month's** bank entries with no voucher by that cutoff, summed in absolute value. The bridge separately carries unresolved timing and posting differences across months.
- At the data boundary, entries still awaiting clearance are reported as unmatched. A later full snapshot can resolve them. Rate learning and matching use the complete supplied history, so later evidence can revise an earlier allocation.

## English policy compiler

To run the local numbered-policy grammar with the supplied rules, use

```sh
python run --input data --output output --rules data/bonus/rules_sample.md --offline
```

For a new English policy, set **`OPENAI_API_KEY`** in the process environment and omit `--offline`. Optional `RECONMIS_MODEL` and `RECONMIS_API_BASE` select a chat-completions endpoint supporting structured outputs with `json_schema`. See [.env.example](.env.example). No dotenv file is loaded automatically. The request contains the policy text and field definitions. Ledger rows stay local. Only use a provider authorized to receive the policy.

```sh
run --input data --output output --rules policy.md
```

**Review before applying.** Add `--compile-only` to save a plan and stop. Inspect the printed JSON under `output/plans/`. Pass the reviewed file with `--plan PATH` alongside the same `--rules` file. A changed policy invalidates the cached plan. A normal run reuses the matching cached plan and processes every row locally.

The plan defines the SAP amount basis, reference templates, ordered category rules and cumulative flags. Each rule contains a label and a list of conditions that must all hold. The first matching category wins. Flags are deduplicated, sorted and joined with semicolons. An unresolved issue, unknown operator, invalid placeholder or identical predicates assigning different categories requires review. Model output cannot run Python or SQL. SQLite stores the applied plan and zero-based rule positions for each record.

Without a key, the limited local grammar supports the numbered format, quoted category labels, reference templates, numeric thresholds (including lakh and crore), bank and Tally debit or credit qualifiers, missing references, cheques, weekends, month end and multiple references. Use the model or a reviewed plan for other wording. Ambiguity checks cannot detect every semantic conflict. Inspect overlapping rules and novel vendor classifications.

## Verification

Check an output folder without any answer key. The audit verifies hashes, SQLite integrity, coverage of all cash entries, allocations, signed group differences, export counts, monthly accruals and the book-to-bank calculation. It returns a nonzero status on failure. Financial consistency alone cannot establish whether every pairing is correct.

```sh
python scripts/audit.py --output output
```

Run the synthetic tests with the Python standard library. They require no client files or credentials.

```sh
python -m unittest discover -s tests -v
```

The optional independent comparator uses an external key folder. It checks unordered source pairs, typed exceptions, exact MIS values and optional standard rows. It includes boundary bank links when either cash record falls in the evaluated month. Omit `--bonus` for the core comparison.

```sh
python scripts/evaluate.py --key data/answer_key_july --output output --bonus data/bonus/expected_july_standard_records.csv
```

## Synthetic October checks

`tests/october.py` generates fictional economic events and independently derives the expected links, exception types, MIS and standardized rows before checking the CLI. It uses a temporary directory, has no access requirement for client data and never reads the supplied key. The count controls randomly priced invoices. Additional cases include equal payments in reverse order, a three-part opening receivable, batches, a journal with an unbooked charge, an amount shortfall, a duplicate and a cheque.

```sh
python tests/october.py --seed 7341 --count 5000
```

The push workflow builds the Docker image and runs the synthetic checks with networking disabled. For a real model call, run **Live policy integration** manually from GitHub Actions. That workflow starts Ollama on the runner, loads Qwen3 4B Instruct, compiles an independent English policy, checks the output and verifies that the cached replay makes no additional requests. No repository secret is required. To use a different configured provider locally, run `python tests/october.py --live` with the environment variables described above. This sends only the synthetic policy and compiler instructions.

## Optional container

From a POSIX shell with Docker, create the output directory and run

```sh
docker build -t reconmis .
mkdir -p output
docker run --rm --user "$(id -u):$(id -g)" --read-only --network=none -v "$PWD/data:/input:ro" -v "$PWD/output:/output" reconmis --input /input --output /output
python tests/october.py --image reconmis
```

The image contains application files only. For system design and scaling, see [the one-page design note](docs/DESIGN.md). For a code walkthrough and modification exercises, see [the review guide](docs/REVIEW.md).
