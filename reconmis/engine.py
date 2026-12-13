"""Reconciliation passes. Only accepted edges consume an open item."""

from collections import defaultdict
from dataclasses import dataclass, field
from itertools import chain

from .identity import Directory, cheque
from .ledger import Books, rupees
from .settlement import expected, infer_rates, subsets


@dataclass
class Result:
    rates: dict
    expected: dict
    allocations: dict = field(default_factory=dict)
    links: list = field(default_factory=list)
    exceptions: list = field(default_factory=list)


class Engine:
    def __init__(self, books: Books):
        self.books = books
        directory = Directory(books.sap.values())
        for m in chain(books.tally.values(), books.bank.values()):
            directory.annotate(m)
        rates = infer_rates(books)
        self.result = Result(
            rates, {i.id: expected(i, rates[i.party]) for i in books.sap.values()}
        )
        self.flags = {}
        self.bank_used = set()
        self.bank_for = defaultdict(list)
        self.duplicates = set()
        self.disputed_batches = defaultdict(set)
        self.index = defaultdict(list)
        self.bank_amounts = defaultdict(list)
        for b in books.bank.values():
            if b.party or b.purpose:
                self.index[b.party, b.purpose].append(b)
                self.bank_amounts[b.party, b.purpose, b.cash].append(b)

    def flag(self, source, key, issue, note):
        self.flags.setdefault(
            (source, key),
            dict(source=source, record_id=key, exception_type=issue, note=note),
        )

    def link(self, left_source, left_id, right_id, reason, confidence=1.0):
        self.result.links.append(
            dict(
                match_id="",
                left_source=left_source,
                left_id=left_id,
                right_source="tally" if left_source == "sap" else "bank",
                right_id=right_id,
                match_type="exact" if confidence == 1 else "fuzzy",
                confidence=confidence,
                reason=reason,
            )
        )

    def bank_link(self, v, b, reason, confidence=1.0):
        self.bank_used.add(b.id)
        self.bank_for[v.id].append(b)
        self.link("tally", v.id, b.id, reason, confidence)

    def candidates(self, v, cash=None):
        pool = (
            self.index[v.party, v.purpose]
            if cash is None
            else self.bank_amounts.get((v.party, v.purpose, cash), ())
        )
        number = cheque(v)
        for b in pool:
            if b.id in self.bank_used or not -4 <= (b.day - v.day).days <= (
                12 if number or cheque(b) else 5
            ):
                continue
            if number and cheque(b) != number:
                continue
            yield b

    def deduplicate(self):
        prior = defaultdict(list)
        for v in self.books.tally.values():
            key = (v.ledger.casefold(), v.cash, v.text.casefold().strip())
            recent = [p for p in prior[key] if (v.day - p.day).days <= 3]
            # Two equal instalments can form a single confirmed bank deposit.
            combined = recent and any(self.candidates(v, 2 * v.cash))
            if (
                recent
                and not combined
                and sum(1 for _ in self.candidates(v, v.cash)) <= len(recent)
            ):
                self.duplicates.add(v.id)
                self.flag(
                    "tally",
                    v.id,
                    "duplicate",
                    f"Same ledger, narration and amount as {recent[0].id}. Check before reversing the later entry.",
                )
            else:
                prior[key].append(v)

    def journals(self):
        for v in self.books.tally.values():
            if v.kind != "Journal" or not v.purpose:
                continue
            lines = [
                b
                for b in self.index[v.party, v.purpose]
                if b.id not in self.bank_used
                and b.incoming == v.incoming
                and b.day.replace(day=1) == v.day.replace(day=1)
            ]
            excess = sum(b.amount for b in lines) - v.amount
            if excess > 0:
                # A sporadic unbooked fee may appear alongside regular charges.
                omitted = [b for b in lines if b.amount == excess]
                if len(omitted) == 1:
                    lines.remove(omitted[0])
                else:
                    regular = [
                        b
                        for b in lines
                        if b.text.upper().startswith(
                            ("NEFT ", "RTGS ", "SMS ", "IMPS ")
                        )
                    ]
                    if sum(b.amount for b in regular) == v.amount:
                        lines = regular
            if lines and sum(b.amount for b in lines) == v.amount:
                for b in lines:
                    self.bank_link(
                        v,
                        b,
                        f"Monthly {v.purpose} journal totals INR {rupees(v.amount)} across {len(lines)} statement lines",
                        0.97 if len(lines) > 1 else 1,
                    )

    def singles(self, vouchers, allow_difference=False, require_reference=False):
        choices = defaultdict(list)
        owners = defaultdict(list)
        for v in vouchers:
            if self.bank_for[v.id]:
                continue
            for b in self.candidates(v, None if allow_difference else v.cash):
                if require_reference and not set(v.refs).intersection(b.refs):
                    continue
                if b.cash == v.cash or (
                    allow_difference
                    and (
                        abs(v.cash - b.cash) <= min(10000, v.amount // 100)
                        or (v.party and b.cash == -v.cash)
                    )
                ):
                    choices[v.id].append(b)
                    owners[b.id].append(v.id)
        for vid, lines in choices.items():
            if len(lines) != 1 or len(owners[lines[0].id]) != 1:
                continue
            b = lines[0]
            v = self.books.tally[vid]
            gap = (b.day - v.day).days
            why = f"{v.party or v.purpose}, bank date {gap:+d} days"
            if v.cash == b.cash:
                self.bank_link(
                    v,
                    b,
                    why
                    + ", equal signed amounts"
                    + (", shared invoice reference" if require_reference else "")
                    + (f", cheque {cheque(v)}" if cheque(v) else ""),
                )
            else:
                direction = "Opposite directions. " if b.incoming != v.incoming else ""
                note = f"{direction}Book INR {rupees(v.cash)} vs {b.id} INR {rupees(b.cash)}. Verify difference of INR {rupees(abs(v.cash - b.cash))}."
                self.bank_link(v, b, why + ". " + note, 0.85)
                self.flag("tally", vid, "amount_mismatch", note)

    def batches(self, vouchers):
        pools = defaultdict(list)
        for v in vouchers:
            if not self.bank_for[v.id]:
                for b in self.candidates(v):
                    if b.incoming == v.incoming and b.amount > v.amount:
                        pools[b.id].append((v.id, v.amount))
        plans = {}
        for bid, pool in pools.items():
            b = self.books.bank[bid]
            try:
                solutions = list(subsets(pool, b.amount))
                if not solutions and b.incoming:
                    solutions = list(
                        subsets(pool, b.amount, tolerance=min(10000, b.amount // 100))
                    )
            except OverflowError:
                for vid, _ in pool:
                    self.disputed_batches[vid].add(bid)
                continue
            if len(solutions) == 1:
                plans[bid] = solutions[0]
            elif solutions:
                for group in solutions:
                    for vid in group:
                        self.disputed_batches[vid].add(bid)
        counts = defaultdict(int)
        for group in plans.values():
            for k in group:
                counts[k] += 1
        for bid, group in plans.items():
            if all(counts[k] == 1 for k in group):
                b = self.books.bank[bid]
                total = sum(self.books.tally[k].amount for k in group)
                reason = f"{b.party or b.purpose}: {len(group)} vouchers total INR {rupees(total)} within clearing window"
                if total != b.amount:
                    reason += f". Bank credit short by INR {rupees(total - b.amount)}"
                    self.flag(
                        "tally",
                        min(group),
                        "amount_mismatch",
                        f"{b.id} covers {', '.join(sorted(group))}. {reason}. Verify charges for the batch.",
                    )
                for vid in group:
                    self.bank_link(
                        self.books.tally[vid],
                        b,
                        reason,
                        0.95 if total == b.amount else 0.85,
                    )
            else:
                for vid in group:
                    self.disputed_batches[vid].add(bid)

    def bank_pass(self):
        self.deduplicate()
        self.journals()
        active = [
            v
            for v in self.books.tally.values()
            if v.id not in self.duplicates and not self.bank_for[v.id]
        ]
        self.singles(active, require_reference=True)
        self.singles(active)
        self.batches(active)
        self.singles(active, allow_difference=True)
        ambiguous = set()
        for v in active:
            if self.bank_for[v.id]:
                continue
            candidates = [
                b.id
                for b in self.candidates(v)
                if b.cash == v.cash or b.id in self.disputed_batches[v.id]
            ]
            if candidates:
                ambiguous.update(candidates)
                self.flag(
                    "tally",
                    v.id,
                    "needs_review",
                    f"Ambiguous bank allocation. Check {', '.join(candidates)}.",
                )
            else:
                self.flag(
                    "tally",
                    v.id,
                    "unmatched",
                    "Verify cheque clearance on the next statement."
                    if cheque(v)
                    else "No corresponding bank line. Check dates, ledger and amount.",
                )
        for b in self.books.bank.values():
            if b.id not in self.bank_used:
                if b.id in ambiguous:
                    self.flag(
                        "bank",
                        b.id,
                        "needs_review",
                        "Multiple possible allocations. Confirm voucher ID.",
                    )
                else:
                    self.flag(
                        "bank",
                        b.id,
                        "unmatched",
                        "Bank charge outside journal. Check whether to book it."
                        if b.purpose == "charges"
                        else "No corresponding voucher. Check bank reference and posting date.",
                    )

    def invoice_pass(self):
        invoices = defaultdict(list)
        vouchers = defaultdict(list)
        for i in self.books.sap.values():
            invoices[i.party].append(i)
        for v in self.books.tally.values():
            if v.party and v.id not in self.duplicates:
                vouchers[v.party].append(v)
        for party, rows in vouchers.items():
            self.allocate_party(invoices[party], rows)

    def allocate_party(self, invoices, vouchers):
        remaining = {i.id: self.result.expected[i.id] for i in invoices}
        by_reference = defaultdict(list)
        by_amount = defaultdict(list)
        for invoice in invoices:
            by_reference[invoice.ref].append(invoice)
            by_amount[remaining[invoice.id]].append(invoice)
        done = set()
        rates = self.result.rates

        def eligible(v, pool=invoices):
            return [
                i
                for i in pool
                if i.day <= v.day
                and remaining[i.id] > 0
                and (
                    i.incoming == v.incoming
                    or any(b.incoming == i.incoming for b in self.bank_for[v.id])
                )
            ]

        def bank_refs(v):
            lines = self.bank_for[v.id]
            # Do not assign the references of a whole batch to one voucher.
            if len(lines) == 1 and lines[0].cash == v.cash:
                return lines[0].refs
            return ()

        def allocate(v, items, why, confidence, partial=False):
            for i in items:
                amount = v.amount if partial else remaining[i.id]
                remaining[i.id] -= amount
                self.result.allocations[i.id, v.id] = amount
                self.link(
                    "sap",
                    i.id,
                    v.id,
                    f"{i.party} {i.ref}, TDS {rates[i.party] / 100:g}%, INR {rupees(amount)}. {why}",
                    confidence,
                )
            done.add(v.id)

        # Reserve the strongest evidence before considering reference-free sums.
        for v in vouchers:
            items = eligible(v, (i for ref in v.refs for i in by_reference[ref]))
            if items and sum(remaining[i.id] for i in items) == v.amount:
                allocate(v, items, "Voucher references and settlement total agree", 1)
        for v in vouchers:
            if v.id in done:
                continue
            # Only whole invoices have been consumed at this point.
            same = eligible(v, by_amount.get(v.amount, ()))
            if len(same) > 1:
                confirmed = [i for i in same if i.ref in bank_refs(v)]
                if len(confirmed) == 1:
                    allocate(
                        v,
                        confirmed,
                        "Statement reference resolves equal invoice settlements",
                        0.97,
                    )
                    continue
            if len(same) == 1:
                allocate(
                    v, same, "Unique party and net settlement on or after posting", 0.96
                )
            elif not same and "part payment" not in v.text.lower():
                items = eligible(v)
                try:
                    options = list(
                        subsets(((i.id, remaining[i.id]) for i in items), v.amount)
                    )
                except OverflowError:
                    self.flag(
                        "tally",
                        v.id,
                        "needs_review",
                        "Too many open combinations. Request allocation detail.",
                    )
                    continue
                if len(options) == 1:
                    group = [self.books.sap[k] for k in options[0]]
                    allocate(
                        v, group, f"Unique sum of {len(group)} open invoices", 0.93
                    )
                elif not options and len(self.bank_for[v.id]) == 1:
                    b = self.bank_for[v.id][0]
                    corrected = [i for i in items if remaining[i.id] == b.amount]
                    if len(corrected) == 1 and b.amount != v.amount:
                        allocate(
                            v,
                            corrected,
                            "Statement confirms expected settlement. Verify voucher difference",
                            0.90,
                        )

        # Pair instalments before interpreting a single partial receipt.
        for v in vouchers:
            if v.id in done:
                continue
            pairs = [
                (i, w)
                for i in eligible(v)
                for w in vouchers
                if w.id not in done
                and w.id != v.id
                and w.day >= v.day
                and (w.day - v.day).days <= 90
                and w.incoming == v.incoming
                and v.amount + w.amount == remaining[i.id]
            ]
            if len(pairs) == 1:
                i, w = pairs[0]
                for part in (v, w):
                    allocate(
                        part,
                        [i],
                        f"Instalments {v.id} and {w.id} total expected settlement",
                        0.97,
                        True,
                    )
        for v in vouchers:
            if v.id in done:
                continue
            items = eligible(v)
            refs = set(v.refs)
            refs.update(bank_refs(v))
            candidates = [
                i for i in items if i.ref in refs and v.amount <= remaining[i.id]
            ]
            if len(candidates) == 1 and remaining[candidates[0].id] == v.amount:
                allocate(
                    v,
                    candidates,
                    "Reference and final outstanding instalment agree",
                    0.97,
                )
                continue
            partial = "part" in v.text.lower() or any(
                "PART" in b.text.upper() for b in self.bank_for[v.id]
            )
            if not candidates and partial:
                # Common instalment fractions, first payment rounded to INR 100.
                candidates = [
                    i
                    for i in items
                    if any(
                        abs(remaining[i.id] * p - 100 * v.amount) <= 500000
                        for p in (30, 40, 50, 60, 70)
                    )
                ]
            if len(candidates) == 1 and (
                partial or v.amount * 100 < remaining[candidates[0].id] * 99
            ):
                allocate(
                    v,
                    candidates,
                    "Part payment. Keep full gross outstanding until covered",
                    0.85,
                    True,
                )
            else:
                self.flag(
                    "tally",
                    v.id,
                    "needs_review",
                    "No unique invoice allocation. Verify remittance advice and TDS.",
                )

    def run(self):
        self.bank_pass()
        self.invoice_pass()
        self.result.links.sort(
            key=lambda r: (r["left_source"], r["left_id"], r["right_id"])
        )
        assign_groups(self.result.links)
        self.result.exceptions = [self.flags[key] for key in sorted(self.flags)]
        return self.result


def assign_groups(links):
    """One group per connected component, including splits and batched deposits."""
    parent = {}

    def root(node):
        parent.setdefault(node, node)
        while node != parent[node]:
            parent[node] = parent[parent[node]]
            node = parent[node]
        return node

    for row in links:
        left = root((row["left_source"], row["left_id"]))
        right = root((row["right_source"], row["right_id"]))
        parent[left] = right
    ids = {}
    for row in links:
        key = root((row["left_source"], row["left_id"]))
        row["match_id"] = ids.setdefault(key, f"M{len(ids) + 1:05d}")
