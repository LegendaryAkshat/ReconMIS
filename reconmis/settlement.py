"""TDS inference and bounded, positive-integer subset searches."""

from collections import Counter, defaultdict
from itertools import combinations

RATES = (0, 10, 100, 200, 500, 1000)  # basis points


def expected(invoice, bps):
    # Round the withholding to whole rupees, ties to even. No binary floats.
    whole, fraction = divmod(invoice.net * bps, 1_000_000)
    if fraction > 500_000 or (fraction == 500_000 and whole % 2):
        whole += 1
    return invoice.gross - whole * 100


def infer_rates(books):
    by_party = defaultdict(set)
    for voucher in books.tally.values():
        if voucher.party:
            by_party[voucher.party].add(voucher.amount)
    votes = defaultdict(Counter)
    for inv in books.sap.values():
        hits = [bps for bps in RATES if expected(inv, bps) in by_party[inv.party]]
        if len(hits) == 1:
            votes[inv.party][hits[0]] += 1
    rates = {}
    for inv in books.sap.values():
        ranked = votes[inv.party].most_common()
        # Cold-start prior, replaced as soon as an unambiguous single is seen.
        fallback = 200 if inv.incoming else 10
        rates[inv.party] = (
            ranked[0][0]
            if ranked and (len(ranked) == 1 or ranked[0][1] > ranked[1][1])
            else fallback
        )
    return rates


def subsets(items, target, limit=6, budget=50000, tolerance=0):
    """Yield exact sums, stopping explicitly if uniqueness cannot be established."""
    eligible = sorted(((k, a) for k, a in items if 0 < a < target), key=lambda x: x[1])
    for size in range(2, min(limit, len(eligible)) + 1):
        if sum(v for _, v in eligible[:size]) > target + tolerance:
            break
        if sum(v for _, v in eligible[-size:]) < target:
            continue
        for group in combinations(eligible, size):
            budget -= 1
            if budget < 0:
                raise OverflowError("Subset search budget exhausted")
            if target <= sum(v for _, v in group) <= target + tolerance:
                yield tuple(k for k, _ in group)
