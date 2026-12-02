"""CLO-47 · P4-3: incremental, re-runnable sync Cloud SQL (ops) -> Snowflake RAW.CLOUDSQL_* (09_cloudsql_sync.sql).

    python -m ingestion.sync.cloudsql_to_snowflake --connection <connection_name>
    python -m ingestion.sync.cloudsql_to_snowflake --connection <name> --dry-run     # read Cloud SQL only

<connection_name> is an entry of your own ~/.snowflake/connections.toml (role TRANSFORMER, warehouse
TEAM6_WH); SNOWFLAKE_CONNECTION_NAME in .env works too. Cloud SQL connection: same variables as
ingestion/form4/poll.py (Auth Proxy locally, password from Secret Manager, never printed).

One run:
  1. watermark = watermark_to of the newest `ok` row in OPS.CLOUDSQL_SYNC_RUN (none yet: from the start).
  2. Read filings with updated_at_utc >= watermark - OVERLAP, in pages ordered by (updated_at_utc, accession);
     for each page the child rows of those accessions (owners, lines, footnotes, line footnotes) and the
     company / reporting_owner rows they reference. The overlap re-reads rows whose statement time is just
     before a commit that the last run could not see yet; re-read rows are MERGEd, not duplicated.
  3. Upload every table to a temporary all-VARCHAR table, then in ONE Snowflake transaction:
     MERGE filing / company / reporting_owner on their keys; for the child tables delete the rows of every
     accession in the batch and insert them again (a filing's children always travel with it); insert the
     run row with the new watermark. Either all of it lands, or none and the watermark does not move.
  Values are cast to the target column types read from INFORMATION_SCHEMA, so the types live in one place
  (09_cloudsql_sync.sql) and a value that does not parse fails the run instead of becoming NULL.

Latency (CLO-47 done criterion): the run row stores, for live filings in the batch, seconds from SEC
acceptance (accepted_at_utc) and from Cloud SQL insert (loaded_at_utc) to the Snowflake write.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
import uuid
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

OVERLAP = timedelta(minutes=5)
PAGE = 5000

# Cloud SQL table -> (Snowflake table, key columns, mode). "merge" = upsert by key; "replace" = rows of the
# batch's accessions are deleted and inserted again.
TABLES = {
    "filing": ("CLOUDSQL_FILING", ["accession"], "merge"),
    "company": ("CLOUDSQL_COMPANY", ["cik"], "merge"),
    "reporting_owner": ("CLOUDSQL_REPORTING_OWNER", ["owner_cik"], "merge"),
    "filing_owner": ("CLOUDSQL_FILING_OWNER", ["accession", "owner_cik"], "replace"),
    "transaction_line": ("CLOUDSQL_TRANSACTION_LINE", ["accession", "table_kind", "is_holding", "line_no"], "replace"),
    "footnote": ("CLOUDSQL_FOOTNOTE", ["accession", "footnote_id"], "replace"),
    "transaction_line_footnote": ("CLOUDSQL_TRANSACTION_LINE_FOOTNOTE",
                                  ["accession", "table_kind", "is_holding", "line_no", "footnote_id", "field"],
                                  "replace"),
}
CHILDREN = ["filing_owner", "transaction_line", "footnote", "transaction_line_footnote"]


def log(severity: str, msg: str, **kw):
    print(json.dumps({"severity": severity, "message": msg, **kw}, default=str), flush=True)


# ---------------------------------------------------------------- read Cloud SQL

def _rows(cur, sql, args=()) -> list[dict]:
    cur.execute(sql, args)
    cols = [d[0] for d in cur.description]
    return [dict(zip(cols, r)) for r in cur.fetchall()]


def _in(cur, table: str, col: str, values: list) -> list[dict]:
    out = []
    for i in range(0, len(values), 1000):
        part = values[i:i + 1000]
        out += _rows(cur, f"SELECT * FROM {table} WHERE {col} IN ({','.join(['%s'] * len(part))})", part)
    return out


def extract(conn, since: datetime | None, page: int = PAGE):
    """Yield one batch per page: {table: [row dicts]} plus the page's newest updated_at_utc."""
    start = (since - OVERLAP) if since else datetime(1970, 1, 1)
    last = None
    with conn.cursor() as cur:
        cur.execute("SET time_zone = '+00:00'")
        while True:
            if last is None:
                filings = _rows(cur, "SELECT * FROM filing WHERE updated_at_utc >= %s "
                                     "ORDER BY updated_at_utc, accession LIMIT %s", (start, page))
            else:                          # keyset paging: strictly after the last row of the previous page
                filings = _rows(cur, "SELECT * FROM filing WHERE (updated_at_utc, accession) > (%s, %s) "
                                     "ORDER BY updated_at_utc, accession LIMIT %s", (last[0], last[1], page))
            if not filings:
                break
            accs = [f["accession"] for f in filings]
            batch = {"filing": filings}
            for t in CHILDREN:
                batch[t] = _in(cur, t, "accession", accs)
            batch["company"] = _in(cur, "company", "cik", sorted({f["issuer_cik"] for f in filings}))
            batch["reporting_owner"] = _in(cur, "reporting_owner", "owner_cik",
                                           sorted({o["owner_cik"] for o in batch["filing_owner"]}))
            last = (filings[-1]["updated_at_utc"], filings[-1]["accession"])
            yield batch, last[0]
            if len(filings) < page:
                break
    conn.commit()


def as_text(v):
    """Python value from pymysql -> string Snowflake can cast (None stays None)."""
    if v is None:
        return None
    if isinstance(v, datetime):
        return v.strftime("%Y-%m-%d %H:%M:%S.%f")
    if isinstance(v, date):
        return v.isoformat()
    if isinstance(v, Decimal):
        return format(v, "f")
    if isinstance(v, bytes):
        return v.decode("utf-8")
    return str(v)


# ---------------------------------------------------------------- write Snowflake

def cast_select(cols: list[str], types: dict[str, str], src: str) -> str:
    return ", ".join(f"{c}::{types[c.upper()]} AS {c}" for c in cols)


def merge_sql(target: str, tmp: str, cols: list[str], keys: list[str], types: dict[str, str]) -> str:
    on = " AND ".join(f"t.{k} = s.{k}" for k in keys)
    upd = ", ".join(f"{c} = s.{c}" for c in cols if c not in keys)
    ins_cols = ", ".join(cols + ["_synced_at_utc"])
    ins_vals = ", ".join([f"s.{c}" for c in cols] + ["SYSDATE()"])
    part = ", ".join(keys)
    return (f"MERGE INTO RAW.{target} t USING (SELECT {cast_select(cols, types, tmp)} FROM {tmp} "
            f"QUALIFY ROW_NUMBER() OVER (PARTITION BY {part} ORDER BY {part}) = 1) s ON {on} "
            f"WHEN MATCHED THEN UPDATE SET {upd}, _synced_at_utc = SYSDATE() "
            f"WHEN NOT MATCHED THEN INSERT ({ins_cols}) VALUES ({ins_vals})")


def replace_sql(target: str, tmp: str, cols: list[str], types: dict[str, str], acc_tmp: str) -> list[str]:
    return [f"DELETE FROM RAW.{target} WHERE accession IN (SELECT accession FROM {acc_tmp})",
            f"INSERT INTO RAW.{target} ({', '.join(cols)}, _synced_at_utc) "
            f"SELECT {cast_select(cols, types, tmp)}, SYSDATE() FROM {tmp}"]


def target_types(sf) -> dict[str, dict[str, str]]:
    cur = sf.cursor()
    cur.execute("SELECT table_name, column_name, data_type, numeric_precision, numeric_scale "
                "FROM INSIDERS.INFORMATION_SCHEMA.COLUMNS WHERE table_schema = 'RAW' AND table_name LIKE 'CLOUDSQL_%'")
    out: dict[str, dict[str, str]] = {}
    for t, c, dt, p, s in cur.fetchall():
        typ = {"TEXT": "VARCHAR", "TIMESTAMP_NTZ": "TIMESTAMP_NTZ(6)"}.get(dt, dt)
        if dt == "NUMBER":
            typ = f"NUMBER({p},{s})"
        out.setdefault(t, {})[c] = typ
    missing = {v[0] for v in TABLES.values()} - set(out)
    if missing:
        raise SystemExit(f"run snowflake/09_cloudsql_sync.sql first: missing RAW.{sorted(missing)}")
    return out


def upload(sf, tmp: str, rows: list[dict], cols: list[str]):
    import pandas as pd
    from snowflake.connector.pandas_tools import write_pandas

    df = pd.DataFrame([{c: as_text(r.get(c)) for c in cols} for r in rows], columns=cols, dtype=object)
    sf.cursor().execute(f"CREATE TEMPORARY TABLE IF NOT EXISTS {tmp} ({', '.join(c + ' VARCHAR' for c in cols)})")
    if len(df):
        ok, *_ = write_pandas(sf, df, tmp.upper(), quote_identifiers=False)
        assert ok, f"upload to {tmp} failed"


def last_watermark(sf) -> datetime | None:
    cur = sf.cursor()
    cur.execute("SELECT MAX(watermark_to) FROM INSIDERS.OPS.CLOUDSQL_SYNC_RUN WHERE status = 'ok'")
    return cur.fetchone()[0]


def sync(mysql, sf, page: int = PAGE) -> dict:
    run_id, started, t0 = str(uuid.uuid4()), datetime.now(timezone.utc).replace(tzinfo=None), time.time()
    since = last_watermark(sf)
    types = target_types(sf)
    sf.cursor().execute("USE SCHEMA INSIDERS.RAW")
    counts = {t: 0 for t in TABLES}
    cols: dict[str, list[str]] = {}
    newest, live = since, []
    for batch, page_newest in extract(mysql, since, page):
        for t, rows in batch.items():
            if not rows:
                continue
            cols.setdefault(t, list(rows[0]))
            upload(sf, f"TMP_{t.upper()}", rows, cols[t])
            counts[t] += len(rows)
        live += [f for f in batch["filing"] if f["source"] == "live"]
        newest = max(newest, page_newest) if newest else page_newest
    stats = {"run_id": run_id, "watermark_from": (since - OVERLAP) if since else None, "watermark_to": newest,
             "rows_by_table": counts}
    cur = sf.cursor()
    if counts["filing"]:
        # DDL commits the open transaction in Snowflake (also CREATE TEMPORARY TABLE), so it must come before BEGIN.
        cur.execute("CREATE OR REPLACE TEMPORARY TABLE TMP_ACCESSIONS AS SELECT DISTINCT accession FROM TMP_FILING")
    cur.execute("BEGIN")
    try:
        if counts["filing"]:
            for t, (target, keys, mode) in TABLES.items():
                if t not in cols:
                    continue
                ty = types[target]
                if mode == "merge":
                    cur.execute(merge_sql(target, f"TMP_{t.upper()}", cols[t], keys, ty))
                else:
                    for s in replace_sql(target, f"TMP_{t.upper()}", cols[t], ty, "TMP_ACCESSIONS"):
                        cur.execute(s)
        stats["seconds"] = round(time.time() - t0, 1)
        cur.execute("INSERT INTO INSIDERS.OPS.CLOUDSQL_SYNC_RUN (run_id, started_at_utc, finished_at_utc, status, "
                    "watermark_from, watermark_to, rows_by_table, seconds) "
                    "SELECT %s, %s, SYSDATE(), 'ok', %s, %s, PARSE_JSON(%s), %s",
                    (run_id, started, stats["watermark_from"], newest, json.dumps(counts), stats["seconds"]))
        cur.execute("COMMIT")
    except Exception as e:
        cur.execute("ROLLBACK")
        cur.execute("INSERT INTO INSIDERS.OPS.CLOUDSQL_SYNC_RUN (run_id, started_at_utc, finished_at_utc, status, "
                    "watermark_from, error) SELECT %s, %s, SYSDATE(), 'failed', %s, %s",
                    (run_id, started, stats["watermark_from"], f"{type(e).__name__}: {e}"[:2000]))
        raise
    if live:
        stats["live_latency"] = live_latency(sf, [f["accession"] for f in live])
    return stats


def live_latency(sf, accessions: list[str]) -> dict:
    """Seconds from SEC acceptance and from Cloud SQL insert to the Snowflake write, for live filings."""
    cur = sf.cursor()
    cur.execute("SELECT MEDIAN(DATEDIFF('millisecond', accepted_at_utc, _synced_at_utc)) / 1000, "
                "MAX(DATEDIFF('millisecond', accepted_at_utc, _synced_at_utc)) / 1000, "
                "MEDIAN(DATEDIFF('millisecond', loaded_at_utc, _synced_at_utc)) / 1000, "
                "MAX(DATEDIFF('millisecond', loaded_at_utc, _synced_at_utc)) / 1000, COUNT(*) "
                "FROM INSIDERS.RAW.CLOUDSQL_FILING WHERE accession IN (SELECT VALUE::VARCHAR FROM "
                "TABLE(FLATTEN(PARSE_JSON(%s))))", (json.dumps(accessions),))
    a_med, a_max, l_med, l_max, n = cur.fetchone()
    return {"n_live": n, "accepted_to_snowflake_median_s": a_med, "accepted_to_snowflake_max_s": a_max,
            "cloudsql_to_snowflake_median_s": l_med, "cloudsql_to_snowflake_max_s": l_max}


# ---------------------------------------------------------------- main

def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--connection", default=os.environ.get("SNOWFLAKE_CONNECTION_NAME"),
                    help="name in ~/.snowflake/connections.toml")
    ap.add_argument("--dry-run", action="store_true", help="read Cloud SQL and count rows, write nothing")
    ap.add_argument("--since", help="dry run only: watermark to start from (YYYY-MM-DD HH:MM:SS)")
    a = ap.parse_args(argv)

    from ingestion.cloudsql_conn import connect
    mysql = connect()
    try:
        if a.dry_run:
            since = datetime.fromisoformat(a.since) if a.since else None
            counts = {t: 0 for t in TABLES}
            newest = None
            for batch, page_newest in extract(mysql, since):
                for t, rows in batch.items():
                    counts[t] += len(rows)
                newest = page_newest
            log("INFO", "dry run", rows_by_table=counts, watermark_to=newest)
            return 0
        if not a.connection:
            sys.exit("pass --connection <name> (or set SNOWFLAKE_CONNECTION_NAME)")
        import snowflake.connector
        sf = snowflake.connector.connect(connection_name=a.connection)
        try:
            stats = sync(mysql, sf)
        finally:
            sf.close()
    finally:
        mysql.close()
    log("INFO", "sync done", **stats)
    return 0


if __name__ == "__main__":
    sys.exit(main())
