"""A portable offline view. Escape embedded data before entering the HTML parser."""

import json
from pathlib import Path


def render(path, books, result, summary, checks):
    records = {}
    for source in ("sap", "tally", "bank"):
        for row in getattr(books, source).values():
            inv = source == "sap"
            records[source + ":" + row.id] = dict(
                id=row.id,
                source=source,
                day=row.day.isoformat(),
                party=row.party,
                title=(row.name + " · " + row.ref) if inv else row.ledger or row.text,
                text=row.kind if inv else row.text if row.ledger else row.bank_ref,
                amount=row.gross / 100 if inv else row.cash / 100,
                expected=result.expected[row.id] / 100 if inv else None,
            )
    payload = json.dumps(
        dict(
            summary=summary,
            bridge=checks,
            records=records,
            links=result.links,
            issues=result.exceptions,
            warnings=books.warnings,
        ),
        ensure_ascii=False,
        separators=(",", ":"),
    )
    template = Path(__file__).with_name("dashboard.html").read_text(encoding="utf8")
    path.write_text(
        template.replace("__PAYLOAD__", payload.replace("<", r"\u003c")),
        encoding="utf8",
        newline="\n",
    )
