"""Resolve aliases against this snapshot's master, independently of monetary matching."""

import re
from collections import defaultdict
from difflib import SequenceMatcher
from functools import lru_cache

from .ledger import Movement

PURPOSES = [
    ("charges", r"\b(?:CHGS?|CHARGES?|FEES? INCL GST)\b"),
    ("interest", r"\b(?:INTEREST|FD INT)\b"),
    ("rent", r"\bRENT\b"),
    ("salary", r"\b(?:SALAR(?:Y|IES)|BULK SAL)\b"),
    ("loan", r"\b(?:EMI|LOAN)\b"),
    ("pf", r"\b(?:PF|ESI|EPFO)\b"),
    ("gst", r"\bGST\b"),
    ("tds", r"\b(?:TDS|CBDT|ITNS281)\b"),
]
CHEQUE = re.compile(r"\b(?:CHQ|CHEQUE|CLG)\s*(?:(?:NO\.?|PAID|CR|DR)[ -]*)?(\d+)", re.I)


def cheque(m: Movement) -> str:
    hit = CHEQUE.search(m.text)
    return hit[1] if hit else ""


def words(name):
    name = (
        name.lower()
        .replace("ready mix concrete", "rmc")
        .replace("road lines", "roadlines")
        .replace("earth works", "earthworks")
        .replace("sai krupa", "saikrupa")
    )
    return [
        w
        for w in re.findall("[a-z]+", name)
        if w
        not in {"sri", "shri", "and", "pvt", "private", "limited", "ltd", "llp", "p"}
    ]


def similarity(a, b):
    return SequenceMatcher(None, a, b).ratio()


def score(alias, master):
    if not alias or not master:
        return 0
    a, b = "".join(alias), "".join(master)
    if a == b:
        return 1
    if min(len(a), len(b)) >= 6 and (a.startswith(b) or b.startswith(a)):
        return 0.97
    # Missing middle words, trading suffixes or abbreviations.
    first = similarity(alias[0], master[0])
    if first < 0.72:
        return 0
    other = max((similarity(x, y) for x in alias[1:] for y in master[1:]), default=0)
    return max(similarity(a, b), 0.68 * first + 0.32 * other)


def reference_tokens(ref):
    hit = re.fullmatch(r"([A-Z]+)[/-]?(\d+)(?:/(\d{2}-\d{2}))?", ref)
    return hit.groups() if hit else (ref, "", None)


class Directory:
    def __init__(self, invoices):
        self.master = {}
        self.resolve = lru_cache(maxsize=4096)(self._resolve)
        self.numbers = defaultdict(list)
        for i in invoices:
            self.master[i.party] = i.incoming, words(i.name)
            prefix, number, fy = reference_tokens(i.ref)
            if number:
                self.numbers[i.party, number].append((prefix, fy, i.ref))

    def _resolve(self, alias, incoming):
        key = words(alias)
        ranked = sorted(
            (
                (score(key, name), pid)
                for pid, (side, name) in self.master.items()
                if side == incoming
            ),
            reverse=True,
        )
        if (
            ranked
            and ranked[0][0] >= 0.75
            and (len(ranked) == 1 or ranked[0][0] - ranked[1][0] > 0.035)
        ):
            return ranked[0][1]
        return ""

    def references(self, party, text):
        """Accept shorthand and bare bill numbers, never correct a mistyped reference here."""
        found = set()
        text = CHEQUE.sub(" ", text.upper())
        for hit in re.finditer(r"(?<!\d)(\d+)(?:/(\d{2}-\d{2}))?(?!\d)", text):
            number, year = hit.groups()
            choices = self.numbers.get((party, number), [])
            if not choices:
                continue
            preceding = text[: hit.start()]
            label = re.search(r"([A-Z]+)[/-]?$", preceding)
            prefix = label[1] if label else ""
            valid = [
                ref
                for p, fy, ref in choices
                if (not prefix or prefix == p) and (not year or fy == year)
            ]
            if len(valid) > 1:
                valid = [v for v in valid if v in text]
            if len(valid) == 1:
                found.add(valid[0])
        return tuple(sorted(found))

    def annotate(self, m):
        is_bank = m.kind == "Bank"
        # Do not treat "TDS deducted" in customer narrations as a tax deposit.
        purpose_text = (m.text if is_bank else m.ledger).upper()
        if is_bank:
            # Withholding annotations describe settlement terms, not a tax deposit.
            purpose_text = re.sub(
                r"\b(?:(?:LESS|NET OF|AFTER) TDS|TDS (?:DEDUCTED|WITHHELD))\b",
                "",
                purpose_text,
            )
        m.purpose = next(
            (label for label, regex in PURPOSES if re.search(regex, purpose_text)), ""
        )
        if m.purpose:
            return
        alias = m.ledger
        if is_bank:
            alias = re.sub(
                r"^(?:RTGS|NEFT|IMPS|CHQ|CLG)\s+(?:PAID|CR|DR)-\w+-",
                "",
                purpose_text,
                flags=re.I,
            )
            alias = re.split(r"\s+(?=\S*\d)", alias)[0]
        m.party = self.resolve(alias, m.incoming) or self.resolve(alias, not m.incoming)
        if m.party:
            m.refs = self.references(m.party, " ".join((m.ledger, m.text, m.bank_ref)))
