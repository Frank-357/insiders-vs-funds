"""CLO-42 · P3-3: write parsed Form 3/4/5 filings into Cloud SQL, idempotently.

    from ingestion.form4.load import load_filing
    res = load_filing(conn, parse_form4(xml, accession=acc), source="live",
                      accepted_at_utc=accepted, filing_date=None)

Rules (schema: cloudsql/sql/001_schema.sql, contract: docs/data_model.md):

* **One filing = one transaction.** Either the filing and all its rows are written, or nothing is.
* **Re-running adds 0 rows.** An accession that is already in `filing` is skipped untouched
  (`status == "skipped"`), so the same hour of feed can be loaded twice. If two loaders race on the
  same accession, the loser gets duplicate-key error 1062 and is reported as skipped too.
* **4/A (amendment).** The amendment row stores `amends_accession` (the original filing), written
  once when the amendment is loaded; the original row is never modified. The original is found by
  issuer + period of report + base form type + a shared reporting owner + (when known) the original
  submission date. If the original is not in the database yet, `amends_accession` stays NULL and the
  amendment is linked later, when the original arrives (`linked_amendments`).
* **Registries.** `company` / `reporting_owner` are inserted if new. Live filings (newest) also update
  name / ticker; dataset back-fill rows never overwrite them with older values.
* **Public date.** `filing_date` or `accepted_at_utc` is required (schema CHECK): the backtest dates an
  event by when it became public.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime

import pymysql

from ingestion.form4.parser import Form4

DUP_KEY = 1062


@dataclass
class LoadResult:
    accession: str
    status: str                  # "inserted" | "skipped"
    amends_accession: str | None = None
    linked_amendments: int = 0   # earlier orphan 4/As that this (original) filing was linked to


def _as_date(v) -> date | None:
    if v is None or isinstance(v, date) and not isinstance(v, datetime):
        return v
    if isinstance(v, datetime):
        return v.date()
    return date.fromisoformat(str(v)[:10])


def _owner_overlap(cur, accession_col: str, owner_ciks: list[str]) -> str:
    marks = ",".join(["%s"] * len(owner_ciks))
    return (f"EXISTS (SELECT 1 FROM filing_owner o WHERE o.accession = {accession_col} "
            f"AND o.owner_cik IN ({marks}))")


def find_original(cur, d: Form4, owner_ciks: list[str]) -> str | None:
    """The original filing (base form type) that amendment `d` replaces, if it is in the database."""
    base = d.document_type[:-2]
    orig_date = _as_date(d.date_of_original_submission)
    sql = ("SELECT f.accession FROM filing f WHERE f.issuer_cik = %s AND f.accession <> %s"
           " AND f.period_of_report <=> %s AND f.document_type = %s"
           " AND (%s IS NULL OR ABS(DATEDIFF(COALESCE(f.filing_date, DATE(f.accepted_at_utc)), %s)) <= 1)"
           " AND " + _owner_overlap(cur, "f.accession", owner_ciks) +
           " ORDER BY COALESCE(f.accepted_at_utc, f.filing_date) DESC, f.accession DESC LIMIT 1")
    cur.execute(sql, [d.issuer_cik, d.accession, d.period_of_report, base, orig_date, orig_date, *owner_ciks])
    row = cur.fetchone()
    return row[0] if row else None


def link_orphan_amendments(cur, d: Form4, owner_ciks: list[str], public_date: date) -> int:
    """`d` is an original filing: point earlier 4/As that were loaded before it at `d`."""
    sql = ("SELECT a.accession FROM filing a WHERE a.amends_accession IS NULL AND a.document_type = %s"
           " AND a.issuer_cik = %s AND a.period_of_report <=> %s"
           " AND (a.date_of_original_submission IS NULL"
           "      OR ABS(DATEDIFF(a.date_of_original_submission, %s)) <= 1)"
           " AND " + _owner_overlap(cur, "a.accession", owner_ciks))
    cur.execute(sql, [d.document_type + "/A", d.issuer_cik, d.period_of_report, public_date, *owner_ciks])
    accs = [r[0] for r in cur.fetchall()]
    for acc in accs:
        cur.execute("UPDATE filing SET amends_accession = %s WHERE accession = %s AND amends_accession IS NULL",
                    (d.accession, acc))
    return len(accs)


def load_filing(conn, d: Form4, *, source: str, filing_date=None, accepted_at_utc: datetime | None = None,
                source_file: str | None = None) -> LoadResult:
    """Write one parsed filing. `conn` is a pymysql connection (autocommit off)."""
    if not d.accession or not d.issuer_cik:
        raise ValueError(f"filing needs an accession and an issuer CIK (got {d.accession!r}, {d.issuer_cik!r})")
    if source not in ("dataset", "live"):
        raise ValueError("source must be 'dataset' or 'live'")
    if filing_date is None and accepted_at_utc is None:
        raise ValueError(f"{d.accession}: filing_date or accepted_at_utc is required (public date of the filing)")
    missing = [o.name for o in d.owners if not o.cik]
    if missing or not d.owners:
        raise ValueError(f"{d.accession}: every reporting owner needs a CIK (missing for {missing or 'no owners'})")
    owner_ciks = [o.cik for o in d.owners]
    public_date = _as_date(filing_date) or _as_date(accepted_at_utc)

    cur = conn.cursor()
    cur.execute("SET time_zone = '+00:00'")  # timestamps are UTC (docs/data_model.md)
    conn.begin()
    try:
        cur.execute("SELECT 1 FROM filing WHERE accession = %s", (d.accession,))
        if cur.fetchone():
            conn.rollback()
            return LoadResult(d.accession, "skipped")

        upd = "ON DUPLICATE KEY UPDATE name = new.name, ticker = COALESCE(new.ticker, company.ticker)" \
            if source == "live" else "ON DUPLICATE KEY UPDATE cik = company.cik"
        cur.execute(f"INSERT INTO company (cik, name, ticker) VALUES (%s, %s, %s) AS new {upd}",
                    (d.issuer_cik, d.issuer_name or "?", d.issuer_ticker))
        for o in d.owners:
            upd_o = "ON DUPLICATE KEY UPDATE name = new.name" if source == "live" \
                else "ON DUPLICATE KEY UPDATE owner_cik = reporting_owner.owner_cik"
            cur.execute(f"INSERT INTO reporting_owner (owner_cik, name) VALUES (%s, %s) AS new {upd_o}",
                        (o.cik, o.name or "?"))

        amends = find_original(cur, d, owner_ciks) if d.document_type.endswith("/A") else None
        cur.execute(
            "INSERT INTO filing (accession, document_type, issuer_cik, issuer_name_as_filed,"
            " issuer_ticker_as_filed, period_of_report, filing_date, accepted_at_utc,"
            " date_of_original_submission, amends_accession, aff10b5_one, not_subject_to_section16,"
            " schema_version, remarks, signature_name, signature_date, source, source_file)"
            " VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
            (d.accession, d.document_type, d.issuer_cik, d.issuer_name, d.issuer_ticker, d.period_of_report,
             filing_date, accepted_at_utc, d.date_of_original_submission, amends, d.aff10b5_one,
             d.not_subject_to_section16, d.schema_version, d.remarks, d.signature_name, d.signature_date,
             source, source_file))
        for o in d.owners:
            cur.execute(
                "INSERT INTO filing_owner (accession, owner_cik, owner_name_as_filed, is_director, is_officer,"
                " is_ten_percent_owner, is_other, officer_title, other_text) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                (d.accession, o.cik, o.name, o.is_director, o.is_officer, o.is_ten_percent_owner, o.is_other,
                 o.officer_title, o.other_text))
        for fid, text in d.footnotes.items():
            cur.execute("INSERT INTO footnote (accession, footnote_id, footnote_text) VALUES (%s,%s,%s)",
                        (d.accession, fid, text))
        counters: dict = {}
        for r in d.transactions + d.holdings:
            kind = "N" if r.table == "non_derivative" else "D"
            line_no = counters.get((kind, r.is_holding), 0)
            counters[(kind, r.is_holding)] = line_no + 1
            cur.execute(
                "INSERT INTO transaction_line (accession, table_kind, is_holding, line_no, security_title,"
                " transaction_date, deemed_execution_date, transaction_code, transaction_form_type,"
                " equity_swap_involved, transaction_timeliness, shares, price_per_share_usd, acquired_disposed,"
                " shares_owned_after, value_owned_after_usd, direct_indirect, nature_of_ownership,"
                " conversion_or_exercise_price_usd, exercise_date, expiration_date, underlying_security_title,"
                " underlying_shares) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                (d.accession, kind, r.is_holding, line_no, r.security_title, r.transaction_date,
                 r.deemed_execution_date, r.code, r.form_type, r.equity_swap, r.timeliness, r.shares, r.price,
                 r.acquired_disposed, r.shares_after, r.value_after, r.direct_indirect, r.nature_of_ownership,
                 r.conversion_or_exercise_price, r.exercise_date, r.expiration_date, r.underlying_title,
                 r.underlying_shares))
            for fid in r.footnote_ids:
                field = "price_per_share_usd" if fid in r.price_footnote_ids else "line"
                cur.execute("INSERT INTO transaction_line_footnote VALUES (%s,%s,%s,%s,%s,%s)",
                            (d.accession, kind, r.is_holding, line_no, fid, field))
        linked = 0 if d.document_type.endswith("/A") else link_orphan_amendments(cur, d, owner_ciks, public_date)
        conn.commit()
        return LoadResult(d.accession, "inserted", amends, linked)
    except pymysql.err.IntegrityError as e:
        conn.rollback()
        if e.args and e.args[0] == DUP_KEY and "filing.PRIMARY" in str(e):   # lost a race: someone else loaded it
            return LoadResult(d.accession, "skipped")
        raise
    except Exception:
        conn.rollback()
        raise
