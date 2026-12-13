"""Seeded, synthetic ledger generator and independent end-to-end assertions.

Run from the repository root. No client files, production code imports or API
keys are needed for the default checks. All money in the generator is paise.
"""

import argparse
import csv
import json
import os
import random
import subprocess
import sys
import tempfile
from collections import Counter
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FIRST = date(2026, 10, 1)
OPENING = 80_000_000
HEADERS = {
    "sap": "Posting Date,Document No,Document Type,Customer/Vendor ID,Customer/Vendor Name,Reference,Net Amount,GST Amount,Gross Amount,Due Date",
    "tally": "Date,Voucher Type,Voucher No,Party Ledger,Narration,Debit,Credit",
    "bank": "Txn Date,Value Date,Description,Ref / Cheque No,Debit,Credit,Balance,Txn ID",
}
FILES = {
    "sap": "sap_invoices.csv",
    "tally": "tally_vouchers.csv",
    "bank": "bank_statement.csv",
}
CUSTOMERS = [
    "Juniper Estates",
    "Willow Harbour",
    "Harrier Gardens",
    "Snowcap Studios",
    "Cobalt Estates",
    "Cobalt Hills",
]
VENDORS = [
    "Bluejay Steel",
    "Pinecone Hardware",
    "Aster Cement",
    "Brookside Tiles",
    "Moonglow Cables",
    "Rosewood Paint",
]
LOCAL_POLICY = """1. One record each. Use the business date.
2. Direction. Follow the cash direction.
3. Amount. For SAP take the net amount.
4. Party. Keep the matching master ID.
5. Category. Sales invoices are "Billings". Money received from customers is "Recovery".
- "Supplies": cement, steel, paint and hardware.
- Bank charges are "Fees".
6. Reference. Customer invoices: AR# followed by the number.
Vendor bills: prefix-number. Separate them with "|".
7. Flags.
- "large" when the amount is at least 75,000.
- "combined" for multiple references.
- "offday" for weekend records.
- "paper" for cheque payments.
"""
LIVE_POLICY = """Use SAP gross amounts. For customer and vendor references keep the raw SAP
reference unchanged. Separate multiple references with a vertical bar (|).
For every record whose direction is in, set the category to "Inflow".
For every record whose direction is out, set the category to "Outflow".
Apply a flag "approval" when amount is greater than or equal to 85000 rupees.
Apply a flag "cutoff" when the transaction date is the last day of a month.
These are the only two flags. There are no exceptions to these rules."""


def money(n):
    return f"{Decimal(n) / 100:.2f}"


def write_csv(path, fields, rows):
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(fields.split(","))
        w.writerows(rows)


class October:
    def __init__(self, seed):
        self.rng = random.Random(seed)
        self.rows = {s: [] for s in FILES}
        self.standard = {}
        self.pairs = set()
        self.issues = set()
        self.sales = 0
        self.purchases = Counter()
        self.open = Counter()
        self.unbooked = []
        self.flow = 0

    def record(self, src, day, pid, cash, refs, net=None, cheque=False):
        rid = f"SIM-{src}-{len(self.rows[src]) + 1:06d}"
        self.standard[src, rid] = (day, pid, cash, refs, net, cheque)
        return rid

    def invoice(self, party, net_rupees, day=FIRST, remains_open=False):
        sale = party in CUSTOMERS
        pid = ("C" if sale else "V") + str((CUSTOMERS + VENDORS).index(party))
        number = str(50001 + len(self.rows["sap"]))
        ref = "INV-" + number if sale else f"BL/{number}/26-27"
        net = net_rupees * 100
        gst = net_rupees * 18
        gross = net + gst
        tds = round(Decimal(net_rupees) / (50 if sale else 1000)) * 100
        sign = 1 if sale else -1
        rid = self.record("sap", day, pid, sign * gross, [ref], net)
        self.rows["sap"].append(
            [
                day.strftime("%d.%m.%Y"),
                rid,
                "Sales" if sale else "Purchase",
                pid,
                party,
                ref,
                money(net),
                money(gst),
                money(gross),
                (day + timedelta(days=30)).isoformat(),
            ]
        )
        if day >= FIRST:
            if sale:
                self.sales += net
            else:
                self.purchases[party] += net
        if remains_open:
            self.open[sign] += gross
        return rid, pid, ref, sign * (gross - tds)

    def book(
        self, day, name, cash, docs=(), text=None, refs=None, issue=None, cheque=False
    ):
        mentions = [d[2] for d in docs] if refs is None else refs
        rid = self.record(
            "tally", day, docs[0][1] if docs else "", cash, mentions, cheque=cheque
        )
        kind = ("Receipt" if cash > 0 else "Payment") if docs else "Journal"
        self.rows["tally"].append(
            [
                day.isoformat(),
                kind,
                rid,
                name,
                text or ", ".join(mentions),
                money(cash) if cash > 0 else "",
                money(-cash) if cash < 0 else "",
            ]
        )
        if issue:
            self.issues.add(("tally", rid, issue))
        if issue != "duplicate":
            self.pairs.update(("sap", d[0], "tally", rid) for d in docs)
        return rid

    def bank(self, day, name, cash, vouchers, refs=(), cheque="", suffix=""):
        pid = self.standard["tally", vouchers[0]][1] if vouchers else ""
        rid = self.record("bank", day, pid, cash, refs, cheque=bool(cheque))
        rail = (
            f"CHQ PAID-{cheque}-"
            if cheque
            else ("NEFT CR-XYZ-" if cash > 0 else "NEFT DR-XYZ-")
        )
        desc = rail + name.upper() + " " + " ".join(refs) + suffix
        self.rows["bank"].append(
            [
                day,
                day,
                desc.strip(),
                cheque,
                money(-cash) if cash < 0 else "",
                money(cash) if cash > 0 else "",
                None,
                rid,
            ]
        )
        self.flow += cash
        self.pairs.update(("tally", v, "bank", rid) for v in vouchers)
        if not vouchers:
            self.issues.add(("bank", rid, "unmatched"))
            self.unbooked.append(abs(cash))

    def generate(self, count):
        # The builder knows the economic event before writing any of its legs.
        for n in range(count):
            name = (CUSTOMERS + VENDORS)[n % 12]
            day = FIRST + timedelta(days=self.rng.randrange(28))
            price = self.rng.randint(11000, 650000)
            if n < 2:
                price = [75000, 85000][n]
            doc = self.invoice(name, price, day, remains_open=n % 31 == 30)
            if n % 31 == 30:
                continue
            cash = doc[3]
            refs = [] if n % 4 == 2 else [doc[2]]
            v = self.book(
                day,
                name,
                cash,
                [doc],
                text="Wire received" if not refs else None,
                refs=refs,
            )
            self.bank(day + timedelta(days=n % 3), name, cash, [v], refs)
        self.edge_cases()

    def edge_cases(self):
        d = FIRST + timedelta(days=29)
        name = CUSTOMERS[0]
        # Same party, same amount and date, reversed statement order.
        twin = []
        for _ in range(2):
            doc = self.invoice(name, 87001)
            v = self.book(d, name, doc[3], [doc])
            twin.append((v, doc))
        for v, doc in reversed(twin):
            self.bank(d, name, doc[3], [v], [doc[2]])
        # Two equal invoices. Only the bank names the paid one.
        name = CUSTOMERS[1]
        self.invoice(name, 98007, remains_open=True)
        paid = self.invoice(name, 98007)
        v = self.book(d, name, paid[3], [paid], text="Account transfer", refs=[])
        self.bank(d, name, paid[3], [v], [paid[2]], suffix=" LESS TDS")
        # Three partial receipts finish a pre-period invoice on the last day.
        name = CUSTOMERS[2]
        doc = self.invoice(name, 263500, FIRST - timedelta(days=9))
        for offset, amount in enumerate((6300123, 8900789, doc[3] - 15200912)):
            day = d + timedelta(days=offset - 1)
            v = self.book(day, name, amount, [doc], "Part payment " + doc[2])
            self.bank(day, name, amount, [v])
        # A batched deposit and a combined purchase voucher.
        name = CUSTOMERS[3]
        docs = [self.invoice(name, price) for price in (34567, 89412, 51763)]
        vs = [self.book(d, name, i[3], [i]) for i in docs]
        self.bank(d, name, sum(i[3] for i in docs), vs, [i[2] for i in docs])
        name = VENDORS[0]
        docs = [self.invoice(name, n) for n in (37128, 42670)]
        total = sum(i[3] for i in docs)
        v = self.book(d, name, total, docs)
        self.bank(d, name, total, [v])
        # Duplicate, charge shortfall, and a cheque cleared after posting.
        name = VENDORS[2]
        doc = self.invoice(name, 36017)
        v = self.book(d, name, doc[3], [doc])
        self.book(d + timedelta(days=1), name, doc[3], [doc], issue="duplicate")
        self.bank(d, name, doc[3], [v])
        name = CUSTOMERS[0]
        doc = self.invoice(name, 145931)
        v = self.book(d, name, doc[3], [doc], issue="amount_mismatch")
        self.bank(d, name, doc[3] - 1925, [v])
        name = VENDORS[3]
        doc = self.invoice(name, 60500)
        v = self.book(
            d - timedelta(days=7),
            name,
            doc[3],
            [doc],
            "Cheque no. 076510 " + doc[2],
            cheque=True,
        )
        self.bank(d, name, doc[3], [v], cheque="076510")
        # The monthly journal excludes one irregular line.
        v = self.book(d, "Bank charges", -4350, text="Monthly fees")
        for fee in (2100, 2250):
            self.bank(d, "Bank charges", -fee, [v])
        self.bank(d, "Bank charges", -18325, [])

    def save(self, folder, live):
        folder.mkdir(parents=True)
        balance = OPENING
        for row in sorted(self.rows["bank"], key=lambda r: r[0]):
            balance += self.standard["bank", row[-1]][2]
            row[6] = money(balance)
        for src, filename in FILES.items():
            write_csv(folder / filename, HEADERS[src], self.rows[src])
        op = dict(
            as_of=FIRST.isoformat(),
            bank_statement_opening_balance=OPENING // 100,
            tally_bank_ledger_opening_balance=OPENING // 100,
        )
        (folder / "opening_balances.json").write_text(json.dumps(op))
        (folder / "policy.md").write_text(
            LIVE_POLICY if live else LOCAL_POLICY, encoding="utf8"
        )

    def summary(self):
        return dict(
            revenue=self.sales / 100,
            expenses=sum(self.purchases.values()) / 100,
            net_cash_flow=self.flow / 100,
            closing_bank_balance=(OPENING + self.flow) / 100,
            receivables_outstanding=self.open[1] / 100,
            payables_outstanding=self.open[-1] / 100,
            unreconciled_count=len(self.unbooked),
            unreconciled_amount=sum(self.unbooked) / 100,
            top_5_vendors=[
                dict(vendor=name, net_amount=amount / 100)
                for name, amount in sorted(
                    self.purchases.items(), key=lambda x: (-x[1], x[0])
                )[:5]
            ],
        )

    def answers(self, live):
        for (src, rid), (day, pid, cash, refs, net, cheque) in self.standard.items():
            amount = abs(cash) if live else net or abs(cash)
            if live:
                labels = {"approval": amount >= 8500000, "cutoff": day.day == 31}
                category = "Inflow" if cash > 0 else "Outflow"
                formatted = refs
            else:
                labels = {
                    "large": amount >= 7500000,
                    "offday": day.isoweekday() >= 6,
                    "paper": cheque,
                    "combined": len(refs) > 1,
                }
                category = (
                    "Fees"
                    if not pid
                    else "Supplies"
                    if cash < 0
                    else "Billings"
                    if src == "sap"
                    else "Recovery"
                )
                formatted = [
                    ref.replace("INV-", "AR#")
                    if cash > 0
                    else "BL-" + ref.split("/")[1]
                    for ref in refs
                ]
            yield dict(
                source=src,
                source_id=rid,
                txn_date=day.isoformat(),
                party_id=pid,
                direction="in" if cash > 0 else "out",
                amount=money(amount),
                category=category,
                reference="|".join(sorted(formatted)),
                flags=";".join(sorted(k for k, v in labels.items() if v)),
            )

    def verify(self, output, live, core=False):
        def read(name):
            with (output / name).open(encoding="utf-8-sig", newline="") as f:
                return list(csv.DictReader(f))

        def keys(rows, fields):
            return Counter(
                tuple(row[field] for field in fields.split()) for row in rows
            )

        def compare(label, actual, wanted):
            missing = wanted - actual
            extra = actual - wanted
            print(
                f"{label}: {sum((actual & wanted).values())}/{sum(wanted.values())} correct, {sum(extra.values())} extra",
                flush=True,
            )
            if missing or extra:
                errors.append(
                    f"{label}: missing {list(missing)[:4]}, extra {list(extra)[:4]}"
                )

        errors = []
        compare(
            "Links",
            keys(read("matches.csv"), "left_source left_id right_source right_id"),
            Counter(self.pairs),
        )
        compare(
            "Exceptions",
            keys(read("exceptions.csv"), "source record_id exception_type"),
            Counter(self.issues),
        )
        actual = json.loads((output / "mis_summary.json").read_text())["2026-10"]
        if actual != self.summary():
            errors.append(
                "MIS differences "
                + str(
                    {
                        k: (actual.get(k), v)
                        for k, v in self.summary().items()
                        if actual.get(k) != v
                    }
                )
            )
        if not core:
            fields = "source source_id txn_date party_id direction amount category reference flags"
            compare(
                "Standard rows",
                keys(read("standard_records.csv"), fields),
                keys(self.answers(live), fields),
            )
        if errors:
            raise AssertionError("\n".join(errors))
        print("October MIS exact, including vendor order.")


def exercise(root, count, seed, image=None, live=False):
    source = root / "input"
    output = root / "out"
    output.mkdir(parents=True)
    case = October(seed)
    case.generate(count)
    case.save(source, live)
    if image:
        # On Linux, give the host user ownership of the plan cache and exports.
        owner = ["--user", f"{os.getuid()}:{os.getgid()}"] if os.name == "posix" else []
        cmd = [
            "docker",
            "run",
            "--rm",
            *owner,
            "--network=none",
            "--read-only",
            "-v",
            f"{source}:/input:ro",
            "-v",
            f"{output}:/output",
            image,
            "--input",
            "/input",
            "--output",
            "/output",
        ]
        rules = "/input/policy.md"
    else:
        cmd = [
            sys.executable,
            str(ROOT / "run"),
            "--input",
            str(source),
            "--output",
            str(output),
        ]
        rules = str(source / "policy.md")
    if not live:
        subprocess.run(cmd, check=True)
        case.verify(output, live, core=True)
    elif not os.environ.get("OPENAI_API_KEY"):
        raise ValueError(
            "Live mode requires a configured model endpoint and OPENAI_API_KEY"
        )
    cmd += ["--rules", rules] + ([] if live else ["--offline"])
    try:
        subprocess.run(cmd, check=True)
        case.verify(output, live)
    finally:
        if live:
            for file in (output / "plans").glob("*.json"):
                print(
                    "Synthetic policy result",
                    json.loads(file.read_text(encoding="utf8"))["plan"],
                    flush=True,
                )
    before = (output / "standard_records.csv").read_bytes()
    subprocess.run(cmd, check=True)
    if before != (output / "standard_records.csv").read_bytes():
        raise AssertionError("Rule replay changed standard records")
    subprocess.run(
        [sys.executable, str(ROOT / "scripts/audit.py"), "--output", str(output)],
        check=True,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--count", type=int, default=1200)
    parser.add_argument("--seed", type=int, default=971)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--image", help="Test a built Docker image")
    mode.add_argument(
        "--live",
        action="store_true",
        help="Send the synthetic policy to the configured model",
    )
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        exercise(Path(tmp), args.count, args.seed, args.image, args.live)
