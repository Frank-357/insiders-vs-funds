"""CLO-46: apply cloudsql/sql/001_schema.sql to a database and prove it works.

Run against a *scratch* database, never `ops` (it drops and recreates tables):

    cloud-sql-proxy --gcloud-auth <CLOUDSQL_INSTANCE> &
    CLOUDSQL_DB=ops_schema_ci CLOUDSQL_USER=... CLOUDSQL_PASSWORD=... python cloudsql/check_schema.py

Checks:
  1. DDL applies cleanly, and a second apply is a no-op (IF NOT EXISTS).
  2. Constraints reject bad rows: duplicate PK, missing FK, CHECKs (CIK / CUSIP /
     accession format, A/D, document type, holding line with a code).
  3. The 22 real Form 4 fixtures (ingestion/tests/fixtures/form4) load through
     ingestion.form4.parser into the schema, and loading them again adds 0 rows.
Exit code 1 if anything fails.
"""
import os
import re
import sys
from pathlib import Path

import pymysql

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from ingestion.form4.parser import parse_form4  # noqa: E402

DDL = ROOT / "cloudsql" / "sql" / "001_schema.sql"
FIXTURES = ROOT / "ingestion" / "tests" / "fixtures" / "form4"
TABLES = ["transaction_line_footnote", "footnote", "transaction_line", "filing_owner", "filing",
          "id_map", "security", "reporting_owner", "company"]
FAILS = []


def check(name, ok, detail=""):
    print(("PASS " if ok else "FAIL ") + name + (f"  ({detail})" if detail else ""))
    if not ok:
        FAILS.append(name)


def statements(sql: str):
    """Split the DDL file into statements. Drops '-- ' comments (whole-line and trailing)
    first, so a ';' inside a comment can never cut a statement in half."""
    body = "\n".join(re.sub(r"(^|\s)--(\s.*)?$", "", line) for line in sql.splitlines())
    return [s.strip() for s in body.split(";") if s.strip()]


def rejects(cur, sql, args=None):
    try:
        cur.execute(sql, args)
    except pymysql.err.MySQLError as e:
        return True, e.args[0]
    return False, None


def load_filing(cur, path):
    """Minimal loader for the check (the real one is P3-3): parser output -> tables."""
    d = parse_form4(path.read_bytes(), accession=path.stem)
    cur.execute("INSERT IGNORE INTO company (cik, name, ticker) VALUES (%s,%s,%s)",
                (d.issuer_cik, d.issuer_name or "?", d.issuer_ticker))
    cur.execute(
        "INSERT IGNORE INTO filing (accession, document_type, issuer_cik, issuer_name_as_filed,"
        " issuer_ticker_as_filed, period_of_report, date_of_original_submission, aff10b5_one,"
        " not_subject_to_section16, schema_version, remarks, signature_name, signature_date, source)"
        " VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,'live')",
        (d.accession, d.document_type, d.issuer_cik, d.issuer_name, d.issuer_ticker, d.period_of_report,
         d.date_of_original_submission, d.aff10b5_one, d.not_subject_to_section16, d.schema_version,
         d.remarks, d.signature_name, d.signature_date))
    for o in d.owners:
        cur.execute("INSERT IGNORE INTO reporting_owner (owner_cik, name) VALUES (%s,%s)", (o.cik, o.name or "?"))
        cur.execute(
            "INSERT IGNORE INTO filing_owner (accession, owner_cik, owner_name_as_filed, is_director, is_officer,"
            " is_ten_percent_owner, is_other, officer_title, other_text) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)",
            (d.accession, o.cik, o.name, o.is_director, o.is_officer, o.is_ten_percent_owner, o.is_other,
             o.officer_title, o.other_text))
    for fid, text in d.footnotes.items():
        cur.execute("INSERT IGNORE INTO footnote (accession, footnote_id, footnote_text) VALUES (%s,%s,%s)",
                    (d.accession, fid, text))
    counters = {}
    for r in d.transactions + d.holdings:
        kind = "N" if r.table == "non_derivative" else "D"
        key = (kind, r.is_holding)
        line_no = counters.get(key, 0)
        counters[key] = line_no + 1
        cur.execute(
            "INSERT IGNORE INTO transaction_line (accession, table_kind, is_holding, line_no, security_title,"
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
            cur.execute("INSERT IGNORE INTO transaction_line_footnote VALUES (%s,%s,%s,%s,%s,%s)",
                        (d.accession, kind, r.is_holding, line_no, fid, field))
    return len(d.transactions), len(d.holdings)


def counts(cur):
    out = {}
    for t in TABLES:
        cur.execute(f"SELECT COUNT(*) FROM {t}")
        out[t] = cur.fetchone()[0]
    return out


def main():
    db = os.environ.get("CLOUDSQL_DB", "")
    if db in ("", "ops"):
        sys.exit("Refusing to run against 'ops': set CLOUDSQL_DB to a scratch database.")
    conn = pymysql.connect(host=os.environ.get("CLOUDSQL_HOST", "127.0.0.1"),
                           port=int(os.environ.get("CLOUDSQL_PORT", "3306")),
                           user=os.environ["CLOUDSQL_USER"], password=os.environ["CLOUDSQL_PASSWORD"],
                           database=db, autocommit=True, charset="utf8mb4")
    cur = conn.cursor()
    cur.execute("SET FOREIGN_KEY_CHECKS=0")
    for t in TABLES:
        cur.execute(f"DROP TABLE IF EXISTS {t}")
    cur.execute("SET FOREIGN_KEY_CHECKS=1")

    # 1. apply twice
    for s in statements(DDL.read_text(encoding="utf-8")):
        cur.execute(s)
    cur.execute("SELECT COUNT(*) FROM information_schema.tables WHERE table_schema=%s", (db,))
    n = cur.fetchone()[0]
    check("DDL creates 9 tables", n == 9, f"{n} tables")
    try:
        for s in statements(DDL.read_text(encoding="utf-8")):
            cur.execute(s)
        check("DDL re-apply is a no-op", True)
    except pymysql.err.MySQLError as e:
        check("DDL re-apply is a no-op", False, str(e))

    # 2. constraints
    cur.execute("INSERT INTO company (cik, name) VALUES ('0000320193', 'Apple Inc.')")
    cur.execute("INSERT INTO filing (accession, document_type, issuer_cik, source)"
                " VALUES ('0000320193-26-000001', '4', '0000320193', 'live')")
    bad = {
        "duplicate company PK": "INSERT INTO company (cik, name) VALUES ('0000320193', 'dup')",
        "CIK must be 10 digits": "INSERT INTO company (cik, name) VALUES ('320193', 'short')",
        "filing needs existing issuer (FK)": "INSERT INTO filing (accession, document_type, issuer_cik, source)"
                                             " VALUES ('0000000001-26-000001', '4', '0000000001', 'live')",
        "accession format": "INSERT INTO filing (accession, document_type, issuer_cik, source)"
                            " VALUES ('000032019326000002', '4', '0000320193', 'live')",
        "document_type list": "INSERT INTO filing (accession, document_type, issuer_cik, source)"
                              " VALUES ('0000320193-26-000003', '10-K', '0000320193', 'live')",
        "source list": "INSERT INTO filing (accession, document_type, issuer_cik, source)"
                       " VALUES ('0000320193-26-000004', '4', '0000320193', 'scrape')",
        "acquired_disposed A/D": "INSERT INTO transaction_line (accession, table_kind, is_holding, line_no,"
                                 " acquired_disposed) VALUES ('0000320193-26-000001', 'N', 0, 0, 'X')",
        "holding line has no code": "INSERT INTO transaction_line (accession, table_kind, is_holding, line_no,"
                                    " transaction_code) VALUES ('0000320193-26-000001', 'N', 1, 0, 'S')",
        "line needs existing filing (FK)": "INSERT INTO transaction_line (accession, table_kind, is_holding,"
                                           " line_no) VALUES ('0000000009-26-000009', 'N', 0, 0)",
        "CUSIP format": "INSERT INTO security (cusip, cusip6, category) VALUES ('03783310', '037833', 'common')",
        "cusip6 = first 6 of cusip": "INSERT INTO security (cusip, cusip6, category)"
                                     " VALUES ('037833100', '999999', 'common')",
        "quarter format": "INSERT INTO id_map (cusip, quarter) VALUES ('037833100', '2026-2')",
        "id_map needs known cik (FK)": "INSERT INTO id_map (cusip, quarter, cik) VALUES ('037833100', '2026Q2', '0000000002')",
    }
    cur.execute("INSERT INTO security (cusip, cusip6, category) VALUES ('037833100', '037833', 'common')")
    for name, sql in bad.items():
        ok, code = rejects(cur, sql)
        check(f"rejects: {name}", ok, f"MySQL error {code}" if ok else "was accepted")
    ok, _ = rejects(cur, "INSERT INTO id_map (cusip, quarter, cik, ticker) VALUES ('037833100','2026Q2','0000320193','AAPL')")
    check("accepts a valid id_map row", not ok)
    ok, _ = rejects(cur, "INSERT INTO id_map (cusip, quarter) VALUES ('037833100','2026Q3')")
    check("accepts an unmapped id_map row (cik NULL)", not ok)
    cur.execute("SET FOREIGN_KEY_CHECKS=0")
    for t in TABLES:
        cur.execute(f"TRUNCATE TABLE {t}")
    cur.execute("SET FOREIGN_KEY_CHECKS=1")

    # 3. real filings, twice
    files = sorted(FIXTURES.glob("*.xml"))
    tx = hold = 0
    conn.begin()
    for p in files:
        a, b = load_filing(cur, p)
        tx, hold = tx + a, hold + b
    conn.commit()
    first = counts(cur)
    check(f"{len(files)} fixtures load", first["filing"] == len(files), str(first))
    check("transaction + holding lines all stored",
          first["transaction_line"] == tx + hold, f"{first['transaction_line']} rows vs parser {tx}+{hold}")
    conn.begin()
    for p in files:
        load_filing(cur, p)
    conn.commit()
    second = counts(cur)
    check("second load adds 0 rows (natural keys)", second == first,
          "" if second == first else f"{first} -> {second}")
    cur.execute("SELECT COUNT(*) FROM filing_owner WHERE accession='0001231919-26-001540'")
    check("joint filing keeps 7 owners", cur.fetchone()[0] == 7)
    cur.execute("SELECT document_type, date_of_original_submission, aff10b5_one FROM filing"
                " WHERE accession='0000320193-22-000078'")
    row = cur.fetchone()
    check("4/A row: type, original date, 10b5-1 NULL before 2023",
          row is not None and row[0] == "4/A" and str(row[1]) == "2022-08-19" and row[2] is None, str(row))
    cur.execute("SELECT transaction_code, shares, price_per_share_usd FROM transaction_line"
                " WHERE accession='0001437749-26-035218' AND table_kind='N' AND is_holding=0 ORDER BY line_no")
    rows = [(c, str(s), str(p)) for c, s, p in cur.fetchall()]
    check("PKBK lines exact (M 660 @ 0, F 213 @ 32.51)",
          rows == [("M", "660.000000", "0.000000"), ("F", "213.000000", "32.510000")], str(rows))
    conn.close()
    print(f"\n{'ALL PASS' if not FAILS else str(len(FAILS)) + ' FAILED: ' + ', '.join(FAILS)}")
    sys.exit(1 if FAILS else 0)


if __name__ == "__main__":
    main()
