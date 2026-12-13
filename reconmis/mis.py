"""Accruals by posting date, payments by voucher date, cash by transaction date."""

from collections import Counter, defaultdict
from datetime import date


def month(day):
    return day.isoformat()[:7]


def months(books):
    current = books.start.replace(day=1)
    last = max(
        [current]
        + [
            r.day
            for table in (books.sap, books.tally, books.bank)
            for r in table.values()
        ]
    )
    while current <= last:
        yield month(current)
        current = date(
            current.year + int(current.month == 12), current.month % 12 + 1, 1
        )


def report(books, result):
    invoices = defaultdict(list)
    bank = defaultdict(list)
    payments = defaultdict(list)
    linked_at = {}
    outstanding = Counter()
    settled = Counter()
    closing = books.bank_open
    for inv in books.sap.values():
        if inv.day < books.start:
            outstanding[inv.kind] += inv.gross
        else:
            invoices[month(inv.day)].append(inv)
    for b in books.bank.values():
        bank[month(b.day)].append(b)
    for (doc, vid), amount in result.allocations.items():
        payments[month(books.tally[vid].day)].append((doc, amount))
    for row in result.links:
        if row["right_source"] == "bank":
            key = row["right_id"]
            stamp = month(books.tally[row["left_id"]].day)
            linked_at[key] = min(stamp, linked_at.get(key, stamp))
    summary = {}
    for m in months(books):
        totals = Counter()
        vendors = Counter()
        for inv in invoices[m]:
            totals[inv.kind] += inv.net
            outstanding[inv.kind] += inv.gross
            if not inv.incoming:
                vendors[inv.name] += inv.net
        for doc, amount in payments[m]:
            settled[doc] += amount
            if settled[doc] > result.expected[doc]:
                raise ValueError(f"Over-allocation to {doc}")
            if settled[doc] == result.expected[doc]:
                inv = books.sap[doc]
                outstanding[inv.kind] -= inv.gross
        lines = bank[m]
        if lines:
            closing = lines[-1].balance
        missing = [b for b in lines if b.id not in linked_at or linked_at[b.id] > m]
        summary[m] = dict(
            revenue=totals["Sales"] / 100,
            expenses=totals["Purchase"] / 100,
            net_cash_flow=sum(b.cash for b in lines) / 100,
            closing_bank_balance=closing / 100,
            receivables_outstanding=outstanding["Sales"] / 100,
            payables_outstanding=outstanding["Purchase"] / 100,
            top_5_vendors=[
                dict(vendor=k, net_amount=v / 100)
                for k, v in sorted(vendors.items(), key=lambda p: (-p[1], p[0]))[:5]
            ],
            unreconciled_count=len(missing),
            unreconciled_amount=sum(b.amount for b in missing) / 100,
        )
    return summary


def bridge(books, result, summary):
    """Cash-only components prevent double counting of batched deposits and journals."""
    by_tally = {}
    by_bank = {}
    for row in result.links:
        if row["right_source"] == "bank":
            by_tally[row["left_id"]] = by_bank[row["right_id"]] = row["match_id"]
    changes = defaultdict(list)
    for source, index, table in (
        ("tally", by_tally, books.tally),
        ("bank", by_bank, books.bank),
    ):
        for r in table.values():
            changes[month(r.day)].append(
                (source, index.get(r.id, source + "-" + r.id), r)
            )
    book = books.tally_open
    statement = books.bank_open
    gap = Counter(opening=books.bank_open - books.tally_open)
    members = defaultdict(list)
    out = {}
    for m in summary:
        for source, group, r in changes[m]:
            members[group].append(r.id)
            if source == "tally":
                book += r.cash
                gap[group] -= r.cash
            else:
                statement = r.balance
                gap[group] += r.cash
        out[m] = dict(
            book=book / 100,
            bank=statement / 100,
            adjustments=[
                dict(group=g, records=members[g].copy(), amount=a / 100)
                for g, a in sorted(gap.items())
                if a
            ],
            unexplained=(statement - book - sum(gap.values())) / 100,
        )
    return out
