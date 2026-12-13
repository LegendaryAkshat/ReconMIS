# ReconMIS database design

## One account, one snapshot

Each run validates a complete export in memory, computes links and monthly balances, and writes a fresh SQLite database in a staging directory. A source key is the pair of system and original ID. Identical rows collapse. Conflicting rows with the same key fail the run. A second voucher ID with the same economics remains visible for duplicate review.

| Tables | Purpose and access path |
| --- | --- |
| `opening`, `raw` | Opening balances and original field values, with input order. The composite source key anchors the audit trail. |
| `parties`, `invoices` | SAP master, invoice amounts, inferred TDS and expected cash. Index on party, reference and posting date for invoice lookup. |
| `vouchers`, `bank_lines` | Signed integer paise and ISO dates. Index on party, cash and date for exact amounts within a clearing window. |
| `links`, `exceptions` | Source foreign keys, unique edges, reasons and allocated cash. The primary key supports forward traversal. Reverse and group indexes support drill-down. One issue per source key. |
| `reports`, `rule_version`, `standard_records` | Monthly output and optional policy snapshot. Each standardized row points to its source, plan hash and matching rule positions. |

The reconciliation passes use in-memory indexes. SQL indexes serve downstream investigation. Publication replaces each file and writes a checksum manifest last. A single writer owns an output folder.

## 50 clients × 1 million records per month

Use immutable object storage for exports, a queue for ingestion and PostgreSQL partitioned by tenant and month. Include tenant, account and source in uniqueness constraints, enforce tenant isolation, and deduplicate deliveries by file digest. Bulk-load staging tables before merging changed keys.

Partition settlement work by account, party and direction. Carry forward open items, recent clearing windows and unsettled cheques across month boundaries. Recompute only affected groups and downstream balances after a late entry. Cap combination searches and queue ambiguous cases for review. Version rules, settlements and close snapshots so a correction can be replayed without overwriting an approved close.

Serve precomputed monthly totals and paginated evidence instead of embedding all rows in HTML. Monitor ingestion lag, unresolved balances, ambiguous groups and reconciliation time. Load-test month-end peaks and large parties before sizing workers. The proposed capacity still needs a production load test.
