"""Read a complete snapshot. Retain raw values alongside typed, validated rows."""

from __future__ import annotations

import csv
import json
import re
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from pathlib import Path

MONTHS = "jan feb mar apr may jun jul aug sep oct nov dec".split()
HEADERS = {
    "sap": "Posting Date,Document No,Document Type,Customer/Vendor ID,Customer/Vendor Name,Reference,Net Amount,GST Amount,Gross Amount,Due Date",
    "tally": "Date,Voucher Type,Voucher No,Party Ledger,Narration,Debit,Credit",
    "bank": "Txn Date,Value Date,Description,Ref / Cheque No,Debit,Credit,Balance,Txn ID",
}
FILENAMES = {
    "sap": "sap_invoices.csv",
    "tally": "tally_vouchers.csv",
    "bank": "bank_statement.csv",
}


def parse_date(value: str) -> date:
    if re.fullmatch(r"\d{4}-\d\d-\d\d", value):
        return date.fromisoformat(value)
    day, month, year = re.split(r"[-./]", value)
    m = MONTHS.index(month.lower()) + 1 if month.isalpha() else int(month)
    return date(int(year) + (2000 if len(year) == 2 else 0), m, int(day))


def paise(value) -> int:
    raw = str(value).strip()
    if not re.fullmatch(
        r"-?(?:\d+|\d{1,3}(?:,\d{3})+|\d{1,2}(?:,\d{2})+,\d{3})(?:\.\d{1,2})?", raw
    ):
        raise ValueError(f"Invalid rupee amount {raw!r}")
    return int(Decimal(raw.replace(",", "")) * 100)


def rupees(amount: int) -> str:
    return f"{Decimal(amount) / 100:.2f}"


@dataclass(frozen=True)
class Invoice:
    id: str
    day: date
    kind: str
    party: str
    name: str
    ref: str
    net: int
    gst: int
    gross: int
    due: date

    @property
    def incoming(self):
        return self.kind == "Sales"


@dataclass
class Movement:
    id: str
    day: date
    kind: str
    ledger: str
    text: str
    cash: int  # signed, from the account holder's perspective
    bank_ref: str = ""
    balance: int | None = None
    value_date: date | None = None
    party: str = ""
    purpose: str = ""
    refs: tuple[str, ...] = ()

    @property
    def amount(self):
        return abs(self.cash)

    @property
    def incoming(self):
        return self.cash > 0


@dataclass
class Books:
    start: date
    bank_open: int
    tally_open: int
    sap: dict[str, Invoice] = field(default_factory=dict)
    tally: dict[str, Movement] = field(default_factory=dict)
    bank: dict[str, Movement] = field(default_factory=dict)
    raw: dict[tuple[str, str], dict] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)


def parse_row(source, row):
    if source == "sap":
        inv = Invoice(
            row["Document No"],
            parse_date(row["Posting Date"]),
            row["Document Type"],
            row["Customer/Vendor ID"],
            row["Customer/Vendor Name"],
            row["Reference"].upper(),
            paise(row["Net Amount"]),
            paise(row["GST Amount"]),
            paise(row["Gross Amount"]),
            parse_date(row["Due Date"]),
        )
        if inv.kind not in ("Sales", "Purchase") or not inv.name or not inv.party:
            raise ValueError("Missing SAP party or invalid invoice type")
        if inv.net <= 0 or inv.gst < 0 or inv.net + inv.gst != inv.gross:
            raise ValueError("Check invoice net, GST and gross")
        return inv
    debit, credit = (paise(row[k] or 0) for k in ("Debit", "Credit"))
    if min(debit, credit) != 0 or max(debit, credit) <= 0:
        raise ValueError("Expected one positive debit or credit")
    if source == "tally":
        kind = row["Voucher Type"]
        if (
            kind not in ("Payment", "Receipt", "Journal")
            or (kind == "Receipt" and credit)
            or (kind == "Payment" and debit)
        ):
            raise ValueError("Invalid voucher type or direction")
        return Movement(
            row["Voucher No"],
            parse_date(row["Date"]),
            kind,
            row["Party Ledger"],
            row["Narration"],
            debit - credit,
        )
    return Movement(
        row["Txn ID"],
        parse_date(row["Txn Date"]),
        "Bank",
        "",
        row["Description"],
        credit - debit,
        row["Ref / Cheque No"],
        paise(row["Balance"]),
        parse_date(row["Value Date"]),
    )


def locate(folder: Path, source: str) -> Path:
    preferred = folder / FILENAMES[source]
    if preferred.is_file():
        return preferred
    candidates = []
    for path in sorted(folder.glob("*.csv")):
        with path.open(encoding="utf-8-sig", newline="") as f:
            if set(HEADERS[source].split(",")) <= set(next(csv.reader(f), [])):
                candidates.append(path)
    if len(candidates) != 1:
        raise ValueError(
            f"Expected {preferred} or one CSV with its headers, found {len(candidates)}"
        )
    return candidates[0]


def load(folder: Path) -> Books:
    op = json.loads(
        (folder / "opening_balances.json").read_text(encoding="utf-8-sig"),
        parse_float=Decimal,
    )
    books = Books(
        parse_date(op["as_of"]),
        paise(op["bank_statement_opening_balance"]),
        paise(op["tally_bank_ledger_opening_balance"]),
    )
    names = {}
    for source, headers in HEADERS.items():
        path = locate(folder, source)
        records = getattr(books, source)
        with path.open(encoding="utf-8-sig", newline="") as f:
            reader = csv.DictReader(f, strict=True)
            fields = reader.fieldnames or []
            if len(fields) != len(set(fields)) or not set(headers.split(",")) <= set(
                fields
            ):
                raise ValueError(
                    f"Check column headers in {path.name}. Expected {headers}"
                )
            for raw in reader:
                try:
                    if None in raw or None in raw.values():
                        raise ValueError("Wrong column count")
                    obj = parse_row(source, {k: v.strip() for k, v in raw.items()})
                    if not obj.id:
                        raise ValueError("Empty record ID")
                    if obj.id in records:
                        if records[obj.id] == obj:
                            continue
                        raise ValueError(f"Conflicting rows for {obj.id}")
                    if (
                        source == "sap"
                        and names.setdefault(obj.party, obj.name) != obj.name
                    ):
                        raise ValueError(f"Inconsistent master names for {obj.party}")
                    if source != "sap" and obj.day < books.start:
                        raise ValueError("Cash entry predates opening balance")
                    records[obj.id] = obj
                    books.raw[source, obj.id] = raw
                except (KeyError, ValueError) as e:
                    raise ValueError(f"{path.name} line {reader.line_num}: {e}") from e
        # Stable sort preserves statement ordering for same-day transactions.
        setattr(
            books, source, dict(sorted(records.items(), key=lambda pair: pair[1].day))
        )
    balance = books.bank_open
    for line in books.bank.values():
        if balance + line.cash != line.balance:
            books.warnings.append(
                f"Statement balance discontinuity at {line.id} of INR {rupees(line.balance - balance - line.cash)}"
            )
        balance = line.balance
    return books
