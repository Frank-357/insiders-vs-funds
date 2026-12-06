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
  001_schema.sql) keeps only the newest version. A *family* is one issuer + report period + form type
  + the **exact same set of reporting owners**; amendments never link across families (a joint filing
  by A+B is not a version of A's own filing). Versions are ordered by when they became public. A 4/A
  names its original's submission date: an original with exactly that `filing_date` wins; only if
  there is none, a live original (no `filing_date`) whose `accepted_at_utc` falls on that day in New
  York time. Never "the latest candidate". An original that is not in the database yet leaves the link
  NULL; orphan 4/As are grouped by the original date they name, so they only chain to 4/As of the same
  missing original. Whichever filing of the family arrives next re-links it (`relink_family`), and
  `relink_all` sweeps the table after a backfill and reports `chain_health` (orphans, forks). The
  original row's `amends_accession` is never set (it stays NULL).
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
from zoneinfo import ZoneInfo   # Windows needs the `tzdata` package (requirements.txt)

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
    retries: int = 0                  # deadlock / lock wait retries before this result (0 .. ATTEMPTS - 1)
    lost_race: bool = False           # skipped because another loader inserted it first (error 1062)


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


EASTERN = ZoneInfo("America/New_York")   # EDGAR dates (filing date, original submission) are Eastern


def _public_date(r: dict) -> date | None:
    """The Eastern calendar day a filing became public: filing_date, else accepted_at_utc in New York time."""
    if r["filing_date"] is not None:
        return _as_date(r["filing_date"])
    if r["accepted_at_utc"] is not None:
        return r["accepted_at_utc"].replace(tzinfo=timezone.utc).astimezone(EASTERN).date()
    return None


def _public_key(r: dict):
    """Sort key: when did this filing become public (Eastern day, then time of day if known, then accession)."""
    return (_public_date(r) or date.min, r["accepted_at_utc"] or datetime.min, r["accession"])


def _original_for(a: dict, originals: list[dict]):
    """The original a 4/A amends, or None if it is not in the database (yet).

    The 4/A names its original's submission date. Exact matches win, never "the latest one":
    first an original whose filing_date is that day; only if there is none, a live original (no
    filing_date) whose accepted_at_utc falls on that day in New York time. Same-day duplicates (rare:
    two originals for the same owners, issuer and period filed the same day) go to the earliest.
    A 4/A without an original date amends the latest original that was public before it.
    """
    doos = _as_date(a["date_of_original_submission"])
    if doos is not None:
        exact = [o for o in originals if o["filing_date"] is not None and _as_date(o["filing_date"]) == doos]
        if not exact:
            exact = [o for o in originals if o["filing_date"] is None and _public_date(o) == doos]
        return min(exact, key=_public_key) if exact else None
    prior = [o for o in originals if _public_key(o) <= _public_key(a)]
    return max(prior, key=_public_key) if prior else None


def _chain(rows: list[dict], base: str) -> dict[str, str | None]:
    """accession -> amends_accession for the 4/As of one family.

    A family is one issuer + report period + form type + the exact same set of reporting owners
    (`relink_family` filters on that), so different people's amendments never link to each other.
    Within it, the 4/As of one original form a chain in public order: original <- 1st 4/A <- 2nd 4/A.
    4/As whose original is missing are grouped by the original date they name, so orphans that amend
    different originals do not chain to each other either.
    """
    originals = sorted((r for r in rows if r["document_type"] == base), key=_public_key)
    amendments = sorted((r for r in rows if r["document_type"] == base + "/A"), key=_public_key)
    buckets: dict[tuple, list[dict]] = {}
    for a in amendments:
        o = _original_for(a, originals)
        key = ("original", o["accession"]) if o else ("orphan", _as_date(a["date_of_original_submission"]))
        buckets.setdefault(key, []).append(a)
    out: dict[str, str | None] = {}
    for (kind, ref), amends in buckets.items():
        prev = ref if kind == "original" else None     # None: the original is not in the database (yet)
        for a in amends:
            out[a["accession"]] = prev
            prev = a["accession"]
    return out


OWNER_SET = ("(SELECT GROUP_CONCAT(o.owner_cik ORDER BY o.owner_cik SEPARATOR ',')"
             " FROM filing_owner o WHERE o.accession = f.accession)")


def relink_family(cur, issuer_cik: str, period, base: str, owner_ciks: list[str]) -> int:
    """Recompute amends_accession for one family (issuer, period, form, exact owner set).
    Returns how many rows changed. Runs inside the caller's transaction."""
    # One family at a time per issuer: the issuer row lock serializes this with concurrent inserts and
    # with a re-loaded filing that only fills a date, so two loaders cannot build forked chains.
    cur.execute("SELECT cik FROM company WHERE cik = %s FOR UPDATE", (issuer_cik,))
    cur.execute(
        "SELECT f.accession, f.document_type, f.filing_date, f.accepted_at_utc, f.date_of_original_submission,"
        f" f.amends_accession, {OWNER_SET} AS owners FROM filing f"
        " WHERE f.issuer_cik = %s AND f.period_of_report <=> %s AND f.document_type IN (%s, %s)",
        (issuer_cik, period, base, base + "/A"))
    cols = ["accession", "document_type", "filing_date", "accepted_at_utc", "date_of_original_submission",
            "amends_accession", "owners"]
    want_owners = ",".join(sorted(set(owner_ciks)))
    rows = [r for r in (dict(zip(cols, x)) for x in cur.fetchall()) if r["owners"] == want_owners]
    want = _chain(rows, base)
    changed = 0
    for r in rows:
        if r["accession"] in want and want[r["accession"]] != r["amends_accession"]:
            cur.execute("UPDATE filing SET amends_accession = %s WHERE accession = %s",
                        (want[r["accession"]], r["accession"]))
            changed += 1
    return changed


def chain_health(cur) -> dict:
    """Numbers for reconciliation (P8-3):
    orphan_chains   4/As with no link (their original is not in the database)
    orphans_left    every 4/A in such a chain (a 2nd 4/A of a missing original links to the 1st)
    forks           versions that two or more 4/As claim to replace (should be 0)"""
    cur.execute("SELECT COUNT(*) FROM filing WHERE document_type LIKE '%/A' AND amends_accession IS NULL")
    heads = cur.fetchone()[0]
    cur.execute("WITH RECURSIVE c AS (SELECT accession FROM filing"
                "  WHERE document_type LIKE '%/A' AND amends_accession IS NULL"
                " UNION ALL SELECT f.accession FROM filing f JOIN c ON f.amends_accession = c.accession)"
                " SELECT COUNT(*) FROM c")
    members = cur.fetchone()[0]
    cur.execute("SELECT COUNT(*) FROM (SELECT amends_accession FROM filing WHERE amends_accession IS NOT NULL"
                " GROUP BY amends_accession HAVING COUNT(*) > 1) x")
    forks = cur.fetchone()[0]
    return {"orphan_chains": heads, "orphans_left": members, "forks": forks}


def relink_all(conn) -> dict:
    """Sweep after a backfill: re-link every family that still has a 4/A without a link, one family
    per transaction (with the same deadlock retry as load_filing). Returns
    {"relinked": rows changed, **chain_health()}."""
    cur = conn.cursor()
    cur.execute("SET time_zone = '+00:00'")        # updated_at_utc is the sync watermark: keep it UTC
    conn.commit()
    cur.execute(f"SELECT DISTINCT f.issuer_cik, f.period_of_report, LEFT(f.document_type, 1), {OWNER_SET}"
                " FROM filing f WHERE f.document_type LIKE '%/A' AND f.amends_accession IS NULL")
    families = cur.fetchall()
    conn.commit()
    changed = 0
    for issuer, period, base, owners in families:
        for attempt in range(ATTEMPTS):
            try:
                conn.begin()
                changed += relink_family(cur, issuer, period, base, (owners or "").split(","))
                conn.commit()
                break
            except pymysql.err.OperationalError as e:
                conn.rollback()
                if e.args and e.args[0] in RETRY_CODES and attempt < ATTEMPTS - 1:
                    time.sleep(0.2 * (attempt + 1))
                    continue
                raise
            except Exception:
                conn.rollback()
                raise
    health = chain_health(cur)
    conn.commit()
    return {"relinked": changed, **health}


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
        # Lock order is always company -> filing (the insert path's upsert also takes the company row
        # first), so the "skip and fill a date" path cannot deadlock against an insert of the same issuer.
        cur.execute("SELECT cik FROM company WHERE cik = %s FOR UPDATE", (d.issuer_cik,))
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
            res = _load_once(conn, d, source, filing_date, accepted_at_utc, source_file)
            res.retries = attempt
            return res
        except pymysql.err.IntegrityError as e:
            if e.args and e.args[0] == DUP_KEY and "filing.PRIMARY" in str(e):   # lost a race: already loaded
                return LoadResult(d.accession, "skipped", retries=attempt, lost_race=True)
            raise
        except pymysql.err.OperationalError as e:
            if e.args and e.args[0] in RETRY_CODES and attempt < ATTEMPTS - 1:
                time.sleep(0.2 * (attempt + 1))
                continue
            raise
    raise AssertionError("unreachable")
