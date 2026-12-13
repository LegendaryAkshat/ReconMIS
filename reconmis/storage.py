"""SQLite audit snapshot. Dates are ISO strings. All monetary columns use paise."""

import json
import sqlite3
from contextlib import closing

SCHEMA = """
PRAGMA foreign_keys=ON;
CREATE TABLE opening(as_of DATE PRIMARY KEY, bank INTEGER, tally INTEGER);
CREATE TABLE raw(source TEXT, id TEXT, line_order INTEGER, payload TEXT NOT NULL,
                 PRIMARY KEY(source,id));
CREATE TABLE parties(id TEXT PRIMARY KEY, name TEXT NOT NULL);
CREATE TABLE invoices(id TEXT PRIMARY KEY, posted DATE, kind TEXT, party TEXT REFERENCES parties,
                      reference TEXT, net INTEGER, gst INTEGER, gross INTEGER CHECK(gross=net+gst),
                      due DATE, tds_bps INTEGER, expected INTEGER);
CREATE TABLE vouchers(id TEXT PRIMARY KEY, day DATE, kind TEXT, party TEXT REFERENCES parties,
                      ledger TEXT, narration TEXT, cash INTEGER CHECK(cash<>0));
CREATE TABLE bank_lines(id TEXT PRIMARY KEY, day DATE, value_date DATE, party TEXT REFERENCES parties,
                        description TEXT, bank_ref TEXT, cash INTEGER CHECK(cash<>0), balance INTEGER);
CREATE TABLE links(match_id TEXT, left_source TEXT, left_id TEXT, right_source TEXT,
                   right_id TEXT, match_type TEXT, confidence REAL CHECK(confidence BETWEEN 0 AND 1),
                   reason TEXT NOT NULL, allocated INTEGER,
                   PRIMARY KEY(left_source,left_id,right_source,right_id),
                   FOREIGN KEY(left_source,left_id) REFERENCES raw(source,id),
                   FOREIGN KEY(right_source,right_id) REFERENCES raw(source,id));
CREATE TABLE exceptions(source TEXT, record_id TEXT, exception_type TEXT, note TEXT,
                        PRIMARY KEY(source,record_id), FOREIGN KEY(source,record_id) REFERENCES raw(source,id));
CREATE TABLE reports(month TEXT PRIMARY KEY, summary TEXT NOT NULL);
CREATE INDEX invoice_search ON invoices(party,reference,posted);
CREATE INDEX vouchers_search ON vouchers(party,cash,day);
CREATE INDEX bank_search ON bank_lines(party,cash,day);
CREATE INDEX links_reverse ON links(right_source,right_id);
CREATE INDEX links_group ON links(match_id);
"""


def persist(path, books, result, summary):
    with closing(sqlite3.connect(path)) as db, db:
        db.executescript(SCHEMA)
        db.execute(
            "INSERT INTO opening VALUES (?,?,?)",
            (books.start.isoformat(), books.bank_open, books.tally_open),
        )
        db.executemany(
            "INSERT INTO raw VALUES (?,?,?,?)",
            (
                (src, k, n, json.dumps(row, ensure_ascii=False))
                for n, ((src, k), row) in enumerate(books.raw.items())
            ),
        )
        db.executemany(
            "INSERT INTO parties VALUES (?,?)",
            {i.party: i.name for i in books.sap.values()}.items(),
        )
        db.executemany(
            "INSERT INTO invoices VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (
                (
                    i.id,
                    i.day.isoformat(),
                    i.kind,
                    i.party,
                    i.ref,
                    i.net,
                    i.gst,
                    i.gross,
                    i.due.isoformat(),
                    result.rates[i.party],
                    result.expected[i.id],
                )
                for i in books.sap.values()
            ),
        )
        db.executemany(
            "INSERT INTO vouchers VALUES (?,?,?,?,?,?,?)",
            (
                (
                    v.id,
                    v.day.isoformat(),
                    v.kind,
                    v.party or None,
                    v.ledger,
                    v.text,
                    v.cash,
                )
                for v in books.tally.values()
            ),
        )
        db.executemany(
            "INSERT INTO bank_lines VALUES (?,?,?,?,?,?,?,?)",
            (
                (
                    b.id,
                    b.day.isoformat(),
                    b.value_date.isoformat(),
                    b.party or None,
                    b.text,
                    b.bank_ref,
                    b.cash,
                    b.balance,
                )
                for b in books.bank.values()
            ),
        )
        db.executemany(
            "INSERT INTO links VALUES (?,?,?,?,?,?,?,?,?)",
            (
                tuple(row.values())
                + (
                    result.allocations.get((row["left_id"], row["right_id"]))
                    if row["left_source"] == "sap"
                    else None,
                )
                for row in result.links
            ),
        )
        db.executemany(
            "INSERT INTO exceptions VALUES (?,?,?,?)",
            (tuple(row.values()) for row in result.exceptions),
        )
        db.executemany(
            "INSERT INTO reports VALUES (?,?)",
            ((m, json.dumps(report)) for m, report in summary.items()),
        )
