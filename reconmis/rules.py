"""Validated declarative transformations. Plans contain data only, never executable code."""

import json
import re
import sqlite3
from collections import defaultdict
from contextlib import closing
from decimal import Decimal

from .identity import cheque, reference_tokens
from .ledger import rupees

HEADER = "source,source_id,txn_date,party_id,direction,amount,category,reference,flags"
STRINGS = {
    "source",
    "source_id",
    "kind",
    "direction",
    "party_id",
    "party_name",
    "activity",
    "text",
    "reference",
    "category",
    "exception",
    "txn_date",
    "weekday",
    "instrument",
}
NUMBERS = {"amount", "reference_count", "day", "month"}
BOOLEANS = {
    "has_party",
    "has_reference",
    "cheque",
    "weekend",
    "month_end",
    "partial",
    "matched",
    "duplicate",
}
FIELDS = STRINGS | NUMBERS | BOOLEANS
OPERATORS = {
    "=",
    "!=",
    "in",
    "contains",
    "starts_with",
    "ends_with",
    "contains_any",
    ">",
    ">=",
    "<",
    "<=",
}
ACTIVITIES = "sale collection materials contractor equipment professional logistics salary tds pf gst rent loan interest charges unknown"


def validate(plan):
    def require(ok, message):
        if not ok:
            raise ValueError("Rule review required. " + message)

    require(
        isinstance(plan, dict)
        and set(plan)
        == {
            "sap_amount",
            "customer",
            "vendor",
            "separator",
            "categories",
            "flags",
            "issues",
        },
        "Unexpected plan keys",
    )
    require(plan["issues"] == [], str(plan["issues"]))
    require(plan["sap_amount"] in ("gross", "net"), "Invalid amount basis")
    for key in ("customer", "vendor", "separator"):
        value = plan[key]
        require(
            isinstance(value, str) and len(value) < 100 and "\n" not in value,
            "Invalid format",
        )
        rest = re.sub(r"\{(?:prefix|number|year|raw)\}", "", value)
        require(
            "{" not in rest
            and "}" not in rest
            and not value.startswith(("=", "+", "@")),
            "Only simple reference placeholders are supported",
        )
    for section in ("categories", "flags"):
        entries = plan[section]
        require(isinstance(entries, list) and len(entries) <= 200, "Invalid rules list")
        seen = {}
        for entry in entries:
            require(
                isinstance(entry, dict) and set(entry) == {"label", "when"},
                "Expected label and when",
            )
            label, conditions = entry["label"], entry["when"]
            require(
                isinstance(label, str)
                and 0 < len(label) <= 100
                and not label.startswith(("=", "+", "-", "@"))
                and ";" not in label,
                "Invalid label",
            )
            require(
                isinstance(conditions, list) and len(conditions) <= 16,
                "Invalid conditions",
            )
            equality = {}
            for condition in conditions:
                require(
                    isinstance(condition, list) and len(condition) == 3,
                    "Conditions use [field, operator, value]",
                )
                field, op, value = condition
                require(
                    isinstance(field, str)
                    and field in FIELDS
                    and isinstance(op, str)
                    and op in OPERATORS,
                    f"Unknown field or operator in {condition}",
                )
                require(
                    field != "category" or section == "flags",
                    "Categories cannot depend on categories",
                )
                require(
                    op in ("=", "!=", "in")
                    or (
                        field in STRINGS
                        and op
                        in ("contains", "starts_with", "ends_with", "contains_any")
                    )
                    or (field in NUMBERS and op in (">", ">=", "<", "<=")),
                    "Unsupported comparison",
                )
                values = value if op in ("in", "contains_any") else [value]
                types = (
                    (int, float)
                    if field in NUMBERS
                    else (bool,)
                    if field in BOOLEANS
                    else (str,)
                )
                require(
                    isinstance(values, list)
                    and 0 < len(values) <= 200
                    and all(type(v) in types for v in values),
                    f"Wrong type in {condition}",
                )
                if field == "txn_date":
                    require(
                        all(re.fullmatch(r"[0-9-]+", v) for v in values),
                        "Date comparisons require ISO date text or a supported calendar condition",
                    )
                if op == "=":
                    require(
                        equality.setdefault(field, value) == value,
                        "Conflicting equality tests",
                    )
            signature = tuple(sorted(json.dumps(c, sort_keys=True) for c in conditions))
            if section == "categories":
                require(
                    seen.setdefault(signature, label) == label,
                    "Conflicting categories for identical conditions",
                )
    return plan


def applies(condition, facts):
    field, op, want = condition
    actual = facts[field]
    if field in NUMBERS:
        if op == "in":
            return actual in [Decimal(str(n)) for n in want]
        want = Decimal(str(want))
        return {
            "=": actual == want,
            "!=": actual != want,
            "<": actual < want,
            "<=": actual <= want,
            ">": actual > want,
            ">=": actual >= want,
        }[op]
    if field in STRINGS:
        actual = actual.casefold()
        want = (
            [w.casefold() for w in want] if isinstance(want, list) else want.casefold()
        )
    if op == "in":
        return actual in want
    if op == "contains_any":
        return any(term in actual for term in want)
    if op == "contains":
        return want in actual
    if op == "starts_with":
        return actual.startswith(want)
    if op == "ends_with":
        return actual.endswith(want)
    return actual == want if op == "=" else actual != want


def activity(name):
    """Coarse industry terms are facts available to any categorisation plan."""
    for key, terms in [
        ("contractor", "labour|contractor|shuttering|bending|fabrication|earthworks"),
        ("equipment", "crane|earthmover|transit mixer|scaffold|equipment hire"),
        ("professional", "consult|architect|survey|security|testing|laborator"),
        ("logistics", "roadline|transport|diesel|fuel|logistic"),
        (
            "materials",
            "hardware|cement|steel|sand|aggregate|concrete|brick|electric|cable|plumb|paint|tile|glass|timber|granite|waterproof",
        ),
    ]:
        if re.search(terms, name, re.I):
            return key
    return "unknown"


def format_ref(ref, template, years=None):
    prefix, n, year = reference_tokens(ref)
    if not n:
        return ref if template else ""
    if not year and years and len(years) == 1:
        year = next(iter(years))
    return template.format(prefix=prefix, number=n, year=year or "", raw=ref).rstrip(
        "/-"
    )


def execute(books, result, plan):
    import calendar

    master = {i.party: i for i in books.sap.values()}
    years = defaultdict(set)
    for i in books.sap.values():
        prefix, _, year = reference_tokens(i.ref)
        if year:
            years[i.party, prefix].add(year)
    exceptions = {
        (r["source"], r["record_id"]): r["exception_type"] for r in result.exceptions
    }
    matched = {
        (r[side + "_source"], r[side + "_id"])
        for r in result.links
        for side in ("left", "right")
    }
    for source in ("sap", "tally", "bank"):
        for r in getattr(books, source).values():
            sap = source == "sap"
            party = master.get(r.party)
            name = party.name if party else ""
            customer = bool(party and party.incoming)
            business = ("sale" if sap else "collection") if customer else activity(name)
            if not sap and r.purpose:
                business = r.purpose
            amount = getattr(r, plan["sap_amount"]) if sap else r.amount
            refs = ([r.ref] if r.ref else []) if sap else r.refs
            template = "customer" if customer else "vendor"
            formatted = sorted(
                set(
                    filter(
                        None,
                        (
                            format_ref(
                                ref,
                                plan[template],
                                years[r.party, reference_tokens(ref)[0]],
                            )
                            for ref in refs
                        ),
                    )
                )
            )
            text = (
                name + " " + r.ref if sap else " ".join([r.ledger, r.text, r.bank_ref])
            )
            is_cheque = not sap and bool(cheque(r))
            mode = re.search(r"\b(RTGS|NEFT|IMPS|ECS|UPI)\b", text, re.I)
            issue = exceptions.get((source, r.id), "")
            facts = dict(
                source=source,
                source_id=r.id,
                txn_date=r.day.isoformat(),
                kind=r.kind,
                party_id=r.party,
                party_name=name,
                direction="in" if r.incoming else "out",
                amount=Decimal(rupees(amount)),
                activity=business,
                text=text,
                reference=plan["separator"].join(formatted),
                category="",
                reference_count=len(formatted),
                has_reference=bool(formatted),
                has_party=bool(r.party),
                cheque=is_cheque,
                day=r.day.day,
                month=r.day.month,
                month_end=r.day.day == calendar.monthrange(r.day.year, r.day.month)[1],
                weekend=r.day.weekday() >= 5,
                weekday=calendar.day_name[r.day.weekday()],
                instrument="cheque" if is_cheque else mode[1].upper() if mode else "",
                exception=issue,
                duplicate=issue == "duplicate",
                matched=(source, r.id) in matched,
                partial=bool(re.search(r"\bpart(?:ial)?\b", text, re.I)),
            )
            trace = {
                "amount": plan["sap_amount"] if sap else "cash",
                "reference": template,
                "category": None,
                "flags": [],
            }
            flags = set()
            for section in ("categories", "flags"):
                for idx, rule in enumerate(plan[section]):
                    if all(applies(c, facts) for c in rule["when"]):
                        if section == "categories":
                            facts["category"] = rule["label"]
                            trace["category"] = idx
                            break
                        flags.add(rule["label"])
                        trace["flags"].append(idx)
            facts["flags"] = ";".join(sorted(flags))
            yield {k: str(facts[k]) for k in HEADER.split(",")}, trace


def store_records(db_path, version, plan, records):
    with closing(sqlite3.connect(db_path)) as db, db:
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("CREATE TABLE rule_version(hash TEXT PRIMARY KEY, plan TEXT)")
        db.execute("INSERT INTO rule_version VALUES (?,?)", (version, json.dumps(plan)))
        db.execute("""CREATE TABLE standard_records(source TEXT, source_id TEXT, txn_date DATE,
            party_id TEXT, direction TEXT, amount TEXT, category TEXT, reference TEXT, flags TEXT,
            version TEXT REFERENCES rule_version, trace TEXT, PRIMARY KEY(source,source_id),
            FOREIGN KEY(source,source_id) REFERENCES raw(source,id))""")
        db.executemany(
            "INSERT INTO standard_records VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (
                tuple(row.values()) + (version, json.dumps(trace))
                for row, trace in records
            ),
        )
