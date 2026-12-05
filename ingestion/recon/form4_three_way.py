"""CLO-68 · P8-3: Form 4 reconciliation, SEC file vs Cloud SQL vs Snowflake, per quarter and table.

    python -m ingestion.recon.form4_three_way --zip <path>/2025q3_form345.zip [--zip ...] \
        [--connection <snowflake connection_name>]

Without --connection only the first leg (file vs Cloud SQL) runs and is printed. With it, both legs are
appended to OPS.RECON_CHECK (CLO-66) as one batch, in its shape (check_name, source_value, warehouse_value,
MATCH / DIFF, checked_at_utc), as layers

  5 SEC file -> Cloud SQL (rows) | <q>/<table>       rows of the SEC zip vs rows load_dataset wrote
  6 Cloud SQL -> Snowflake (rows) | <q>/<table>      Cloud SQL vs RAW.CLOUDSQL_* after the sync (CLO-47)

and the same two layers for the total of transaction_line.shares ("(shares)"), which catches a line that
is there but lost its number. A quarter is the rows whose filing.source_file is that zip (source='dataset').
A filing that arrived live first keeps source='live', so it is not counted under the zip: on quarters the
poller overlapped, the DIFF lists those accessions (none for 2025Q3, loaded before the poller ran).

Tables compared: filing (SUBMISSION), filing_owner (REPORTINGOWNER), transaction_line split as the SEC
tables (NONDERIV_TRANS / NONDERIV_HOLDING / DERIV_TRANS / DERIV_HOLDING), footnote (FOOTNOTES).
"""
from __future__ import annotations

import argparse
import json
import sys
import zipfile
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

import pandas as pd

# SEC table -> (Cloud SQL table, WHERE on transaction_line or None)
PARTS = {
    "SUBMISSION": ("filing", None),
    "REPORTINGOWNER": ("filing_owner", None),
    "NONDERIV_TRANS": ("transaction_line", "table_kind = 'N' AND is_holding = FALSE"),
    "NONDERIV_HOLDING": ("transaction_line", "table_kind = 'N' AND is_holding = TRUE"),
    "DERIV_TRANS": ("transaction_line", "table_kind = 'D' AND is_holding = FALSE"),
    "DERIV_HOLDING": ("transaction_line", "table_kind = 'D' AND is_holding = TRUE"),
    "FOOTNOTES": ("footnote", None),
}
SHARE_TABLES = ["NONDERIV_TRANS", "DERIV_TRANS"]


def file_side(path: str) -> tuple[str, dict[str, Decimal]]:
    """Counts (and shares totals) straight from the SEC zip."""
    return Path(path).name, file_values(zipfile.ZipFile(path))


def file_values(z: zipfile.ZipFile) -> dict[str, Decimal]:
    """file_side for a zip that is already open (load_dataset --quarters reads it from GCS into memory)."""
    names = {n.upper(): n for n in z.namelist()}
    out: dict[str, Decimal] = {}
    for t in PARTS:
        # same quoting as load_dataset.read_zip, so both sides read the file the same way
        df = pd.read_csv(z.open(names[f"{t}.TSV"]), sep="\t", dtype=str, keep_default_na=False, na_values=[""])
        out[t] = Decimal(len(df))
        if t in SHARE_TABLES:
            out[f"{t} (shares)"] = sum((Decimal(v) for v in df.TRANS_SHARES.dropna()), Decimal(0))
    return out


def _sql_parts(fq) -> dict[str, str]:
    """One SELECT per check; `fq` qualifies a table name (Cloud SQL: plain, Snowflake: RAW.CLOUDSQL_X)."""
    f = fq("filing")
    q = {}
    for t, (table, where) in PARTS.items():
        if table == "filing":
            q[t] = f"SELECT COUNT(*) FROM {f} WHERE source_file = %(zip)s AND source = 'dataset'"
        else:
            w = f" AND c.{where.replace(' AND ', ' AND c.')}" if where else ""
            q[t] = (f"SELECT COUNT(*) FROM {fq(table)} c JOIN {f} f ON f.accession = c.accession "
                    f"WHERE f.source_file = %(zip)s AND f.source = 'dataset'{w}")
    for t in SHARE_TABLES:
        where = PARTS[t][1].replace(" AND ", " AND c.")
        q[f"{t} (shares)"] = (f"SELECT COALESCE(SUM(c.shares), 0) FROM {fq('transaction_line')} c "
                              f"JOIN {f} f ON f.accession = c.accession "
                              f"WHERE f.source_file = %(zip)s AND f.source = 'dataset' AND c.{where}")
    return q


def db_side(conn, zip_name: str, fq) -> dict[str, Decimal]:
    out = {}
    with conn.cursor() as cur:
        for k, sql in _sql_parts(fq).items():
            cur.execute(sql, {"zip": zip_name})
            out[k] = Decimal(str(cur.fetchone()[0] or 0))
    return out


def checks(q: str, file_v: dict, cloudsql_v: dict, snow_v: dict | None) -> list[tuple]:
    rows = []
    for k in file_v:
        unit = "shares" if k.endswith("(shares)") else "rows"
        name = k.replace(" (shares)", "")
        rows.append((f"5 SEC file -> Cloud SQL ({unit}) | {q}/{name}", file_v[k], cloudsql_v.get(k)))
        if snow_v is not None:
            rows.append((f"6 Cloud SQL -> Snowflake ({unit}) | {q}/{name}", cloudsql_v.get(k), snow_v.get(k)))
    return [(n, a, b, "MATCH" if a is not None and b is not None and a == b else "DIFF") for n, a, b in rows]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--zip", action="append", required=True, help="<q>_form345.zip (repeat for more quarters)")
    ap.add_argument("--connection", help="Snowflake connection_name; without it only file vs Cloud SQL")
    a = ap.parse_args(argv)

    from ingestion.cloudsql_conn import connect
    mysql = connect()
    sf = None
    if a.connection:
        import snowflake.connector
        sf = snowflake.connector.connect(connection_name=a.connection)
    all_rows = []
    try:
        for path in a.zip:
            name, fv = file_side(path)
            q = name.split("_")[0]
            cv = db_side(mysql, name, lambda t: t)
            sv = db_side(sf, name, lambda t: f"INSIDERS.RAW.CLOUDSQL_{t.upper()}") if sf else None
            all_rows += checks(q, fv, cv, sv)
        if sf:
            at = datetime.now(timezone.utc).replace(tzinfo=None, microsecond=0)
            cur = sf.cursor()
            cur.executemany("INSERT INTO INSIDERS.OPS.RECON_CHECK (check_name, source_value, warehouse_value, "
                            "result, checked_at_utc) VALUES (%s, %s, %s, %s, %s)",
                            [(n, str(s) if s is not None else None, str(w) if w is not None else None, r, at)
                             for n, s, w, r in all_rows])
    finally:
        mysql.close()
        if sf:
            sf.close()
    for n, s, w, r in all_rows:
        print(f"{r:5}  {n:60}  {s}  {w}")
    n_diff = sum(r[3] == "DIFF" for r in all_rows)
    print(json.dumps({"checks": len(all_rows), "diff": n_diff}))
    return 1 if n_diff else 0


if __name__ == "__main__":
    sys.exit(main())
