"""CLO-42 · P3-3: write parsed Form 3/4/5 filings into Cloud SQL, idempotently.

    from ingestion.form4.load import load_filing
    res = load_filing(conn, parse_form4(xml, accession=acc), source="live",
                      accepted_at_utc=accepted, filing_date=None)

Rules (schema: cloudsql/sql/001_schema.sql, contract: docs/data_model.md):

* **One filing = one transaction.** Either the filing and all its rows are written, or nothing is.
  A deadlock / lock wait (MySQL 1213 / 1205, e.g. two joint filings that list the same owners in
  opposite order) is retried up to 3 times.
* **Re-running adds 0 rows.** An accession that is already in `filing` is skipped (`status ==
  "skipped"`). The only thing a skip may do is fill a public date that was still NULL: a filing that
  arrived first from the live feed (`accepted_at_utc` only) gets its `filing_date` when the data set
  backfills it. If two loaders race on the same accession, the loser gets error 1062 on
  `filing.PRIMARY` and is reported as skipped.
* **4/A (amendment) chains.** `amends_accession` points at the version a filing replaces: the first
  4/A at the original, the second 4/A at the first, and so on, so `filing_current` (view in
  001_schema.sql) keeps only the newest version. Versions are ordered by when they became public. When
  a 4/A names an original submission date, it is linked to the original filed exactly that day (or,
  for a live row that has only `accepted_at_utc`, within +-1 day: SEC acceptance time is US Eastern,
  the column is UTC). An original that is not in the database yet leaves the link NULL; whichever
  filing of the family arrives next re-links the family (`relink_family`), and `relink_all` can sweep
  the whole table after a backfill. The original row itself is never changed.
* **Registries.** `company` / `reporting_owner` are inserted if new. Live filings (newest) also update
  name / ticker (but never replace a name with the placeholder "?"); dataset back-fill rows never
  overwrite them with older values.
* **Public date.** `filing_date` or `accepted_at_utc` is required (schema CHECK): the backtest dates an
  event by when it became public. `accepted_at_utc` may be timezone-aware; it is converted to UTC.
"""
from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import date, datetime, timezone

import pymysql

from ingestion.form4.parser import Form4

DUP_KEY = 1062
RETRY_CODES = (1213, 1205)      # deadlock, lock wait timeout
ATTEMPTS = 3


@dataclass
class LoadResult:
    accession: str
    status: str                       # "inserted" | "skipped"
    amends_accession: str | None = None
    relinked: int = 0                 # other filings whose amends_accession changed because of this one
    filled_dates: bool = False        # a skipped filing got a public date it was missing


def _as_date(v) -> date | None:
    if v is None:
        return None
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    return date.fromisoformat(str(v)[:10])


def _utc_naive(v: datetime | None) -> datetime | None:
    """pymysql drops tzinfo, so a -05:00 time would be stored as if it were UTC. Convert first."""
    if v is None or v.tzinfo is None:
        return v
    return v.astimezone(timezone.utc).replace(tzinfo=None)


def _public_key(r: dict):
    """Sort key: when did this filing become public (date, then time of day if known, then accession)."""
    d = r["filing_date"] or (r["accepted_at_utc"].date() if r["accepted_at_utc"] else date.min)
    return (d, r["accepted_at_utc"] or datetime.min, r["accession"])


def _same_day(candidate: dict, orig_date: date) -> bool:
    """Does `candidate` (an original) match the original-submission date written on a 4/A?
    A known filing_date must match exactly; a live row that only has accepted_at_utc gets +-1 day."""
    if candidate["filing_date"] is not None:
        return candidate["filing_date"] == orig_date
    if candidate["accepted_at_utc"] is not None:
        return abs((candidate["accepted_at_utc"].date() - orig_date).days) <= 1
    return False


def _chain(rows: list[dict], base: str) -> dict[str, str | None]:
    """accession -> amends_accession for every 4/A of one (issuer, period, owner) family."""
    originals = sorted((r for r in rows if r["document_type"] == base), key=_public_key)
    amendments = sorted((r for r in rows if r["document_type"] == base + "/A"), key=_public_key)
    by_original: dict[str | None, list[dict]] = {}
    for a in amendments:
        doos = _as_date(a["date_of_original_submission"])
        if doos is not None:
            matches = [o for o in originals if _same_day(o, doos)]
        else:
            matches = [o for o in originals if _public_key(o) <= _public_key(a)]
        key = matches[-1]["accession"] if matches else None
        by_original.setdefault(key, []).append(a)
    out: dict[str, str | None] = {}
    for orig, amends in by_original.items():
        prev = orig                       # None: the original is not in the database (yet)
        for a in amends:
            out[a["accession"]] = prev
            prev = a["accession"]
    return out


def relink_family(cur, issuer_cik: str, period, base: str, owner_ciks: list[str]) -> int:
    """Recompute amends_accession for the 4/As of one family; return how many rows changed."""
    marks = ",".join(["%s"] * len(owner_ciks))
    cur.execute(
        "SELECT f.accession, f.document_type, f.filing_date, f.accepted_at_utc, f.date_of_original_submission,"
        " f.amends_accession FROM filing f WHERE f.issuer_cik = %s AND f.period_of_report <=> %s"
        " AND f.document_type IN (%s, %s)"
        f" AND EXISTS (SELECT 1 FROM filing_owner o WHERE o.accession = f.accession AND o.owner_cik IN ({marks}))",
        [issuer_cik, period, base, base + "/A", *owner_ciks])
    cols = ["accession", "document_type", "filing_date", "accepted_at_utc", "date_of_original_submission",
            "amends_accession"]
    rows = [dict(zip(cols, r)) for r in cur.fetchall()]
    want = _chain(rows, base)
    changed = 0
    for r in rows:
        if r["accession"] in want and want[r["accession"]] != r["amends_accession"]:
            cur.execute("UPDATE filing SET amends_accession = %s WHERE accession = %s",
                        (want[r["accession"]], r["accession"]))
            changed += 1
    return changed


def relink_all(conn) -> dict:
    """Sweep after a backfill: re-link every family that still has a 4/A without a link.
    Returns {"relinked": rows changed, "orphans_left": 4/As whose original is not in the database}."""
    cur = conn.cursor()
    conn.begin()
    cur.execute("SELECT DISTINCT a.issuer_cik, a.period_of_report, LEFT(a.document_type, 1), o.owner_cik"
                " FROM filing a JOIN filing_owner o ON o.accession = a.accession"
                " WHERE a.document_type LIKE '%/A' AND a.amends_accession IS NULL")
    fams: dict = {}
    for issuer, period, base, owner in cur.fetchall():
        fams.setdefault((issuer, period, base), []).append(owner)
    changed = sum(relink_family(cur, i, p, b, owners) for (i, p, b), owners in fams.items())
    cur.execute("SELECT COUNT(*) FROM filing WHERE document_type LIKE '%/A' AND amends_accession IS NULL")
    left = cur.fetchone()[0]
    conn.commit()
    return {"relinked": changed, "orphans_left": left}


def _upsert_company(cur, d: Form4, source: str):
    if source == "live":
        upd = ("ON DUPLICATE KEY UPDATE name = IF(new.name = '?', company.name, new.name),"
               " ticker = COALESCE(new.ticker, company.ticker)")
    else:
        upd = "ON DUPLICATE KEY UPDATE cik = company.cik"      # no-op: back-fill never overwrites
    cur.execute(f"INSERT INTO company (cik, name, ticker) VALUES (%s, %s, %s) AS new {upd}",
                (d.issuer_cik, d.issuer_name or "?", d.issuer_ticker))
    for o in sorted(d.owners, key=lambda o: o.cik):     # fixed order: fewer deadlocks between joint filings
        upd_o = ("ON DUPLICATE KEY UPDATE name = IF(new.name = '?', reporting_owner.name, new.name)"
                 if source == "live" else "ON DUPLICATE KEY UPDATE owner_cik = reporting_owner.owner_cik")
        cur.execute(f"INSERT INTO reporting_owner (owner_cik, name) VALUES (%s, %s) AS new {upd_o}",
                    (o.cik, o.name or "?"))


def _insert_filing(cur, d: Form4, source, filing_date, accepted_at_utc, source_file):
    cur.execute(
        "INSERT INTO filing (accession, document_type, issuer_cik, issuer_name_as_filed,"
        " issuer_ticker_as_filed, period_of_report, filing_date, accepted_at_utc,"
        " date_of_original_submission, aff10b5_one, not_subject_to_section16,"
        " schema_version, remarks, signature_name, signature_date, source, source_file)"
        " VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
        (d.accession, d.document_type, d.issuer_cik, d.issuer_name, d.issuer_ticker, d.period_of_report,
         filing_date, accepted_at_utc, d.date_of_original_submission, d.aff10b5_one,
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
            cur.execute("INSERT INTO transaction_line_footnote (accession, table_kind, is_holding, line_no,"
                        " footnote_id, field) VALUES (%s,%s,%s,%s,%s,%s)",
                        (d.accession, kind, r.is_holding, line_no, fid, field))


def _load_once(conn, d: Form4, source, filing_date, accepted_at_utc, source_file) -> LoadResult:
    cur = conn.cursor()
    cur.execute("SET time_zone = '+00:00'")  # timestamps are UTC (docs/data_model.md)
    conn.begin()
    base = d.document_type[:-2] if d.document_type.endswith("/A") else d.document_type
    owner_ciks = sorted({o.cik for o in d.owners})
    try:
        cur.execute("SELECT filing_date, accepted_at_utc FROM filing WHERE accession = %s FOR UPDATE", (d.accession,))
        row = cur.fetchone()
        if row:                                                   # already loaded: only fill missing dates
            filled = False
            if filing_date is not None and row[0] is None:
                cur.execute("UPDATE filing SET filing_date = %s WHERE accession = %s", (filing_date, d.accession))
                filled = True
            if accepted_at_utc is not None and row[1] is None:
                cur.execute("UPDATE filing SET accepted_at_utc = %s WHERE accession = %s",
                            (accepted_at_utc, d.accession))
                filled = True
            relinked = relink_family(cur, d.issuer_cik, d.period_of_report, base, owner_ciks) if filled else 0
            conn.commit()
            return LoadResult(d.accession, "skipped", relinked=relinked, filled_dates=filled)
        _upsert_company(cur, d, source)
        _insert_filing(cur, d, source, filing_date, accepted_at_utc, source_file)
        relinked = relink_family(cur, d.issuer_cik, d.period_of_report, base, owner_ciks)
        cur.execute("SELECT amends_accession FROM filing WHERE accession = %s", (d.accession,))
        amends = cur.fetchone()[0]
        conn.commit()
        return LoadResult(d.accession, "inserted", amends, relinked - (1 if amends else 0))
    except Exception:
        conn.rollback()
        raise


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
    accepted_at_utc = _utc_naive(accepted_at_utc)
    for attempt in range(ATTEMPTS):
        try:
            return _load_once(conn, d, source, filing_date, accepted_at_utc, source_file)
        except pymysql.err.IntegrityError as e:
            if e.args and e.args[0] == DUP_KEY and "filing.PRIMARY" in str(e):   # lost a race: already loaded
                return LoadResult(d.accession, "skipped")
            raise
        except pymysql.err.OperationalError as e:
            if e.args and e.args[0] in RETRY_CODES and attempt < ATTEMPTS - 1:
                time.sleep(0.2 * (attempt + 1))
                continue
            raise
    raise AssertionError("unreachable")
