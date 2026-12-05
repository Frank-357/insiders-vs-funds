"""CLO-47 prerequisite: load SEC's Form 3/4/5 data sets (<q>_form345.zip) into Cloud SQL.

    python -m ingestion.form4.load_dataset --zip path/to/2025q3_form345.zip
    python -m ingestion.form4.load_dataset --zip gs://<bucket>/raw/form345/2025q3/2025q3_form345.zip
    python -m ingestion.form4.load_dataset --quarters 2017q1:2025q3      # CLO-114, one Cloud Run task's share
    python -m ingestion.form4.load_dataset --relink-only                  # after every task has finished

--quarters reads gs://$GCS_BUCKET/raw/form345/<q>/<q>_form345.zip. A Cloud Run Job with N tasks runs the
same command N times; each task loads only its share (task_share: every N-th quarter from
CLOUD_RUN_TASK_INDEX, so the larger recent quarters are spread over the tasks; without those variables
it loads them all). Per quarter it then reconciles the zip against Cloud SQL (ingestion/recon/
form4_three_way.py: the 7 SEC tables' rows and the NONDERIV / DERIV shares totals, CLO-68) and logs
one JSON line "quarter done". A quarter that fails is logged as ERROR and the task goes on with the
next one; the exit code is 1 if any quarter failed or did not reconcile. relink_all is not run per
quarter (it sweeps the whole table, and the other tasks are still writing): run --relink-only once
when every task is done.

Every accession becomes the same `Form4` object the XML parser produces and goes through
load.load_filing(source="dataset", filing_date=FILING_DATE), so the rules are the live poller's: one filing
= one transaction, re-running adds 0 rows, 4/A chains by family. At the end relink_all() sweeps the table and
its result is printed (orphan_chains / forks for CLO-68).

Mapping (same as snowflake/02_staging.sql, so Cloud SQL and STAGING agree row for row):
  SUBMISSION          -> filing          dates DD-MON-YYYY -> ISO; ticker upper case
  REPORTINGOWNER      -> filing_owner    roles from the comma list RPTOWNER_RELATIONSHIP
  OWNER_SIGNATURE     -> filing.signature_name / signature_date (first signature)
  NONDERIV_TRANS / NONDERIV_HOLDING / DERIV_TRANS / DERIV_HOLDING -> transaction_line; within each
                         (table, holding) the lines follow the data set's surrogate key (*_SK), like STAGING
  FOOTNOTES           -> footnote
  *_FN columns        -> transaction_line_footnote (TRANS_PRICEPERSHARE_FN -> field price_per_share_usd,
                         the rest -> 'line'); ids not in FOOTNOTES are dropped (foreign key)
Not in the data set: schema_version, accepted_at_utc, amends_accession (load.py sets the chain).

A filing load_filing refuses (no owner CIK, no issuer CIK) is counted and listed, not fatal.
"""
from __future__ import annotations

import argparse
import io
import json
import os
import re
import sys
import time
import traceback
import zipfile
from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path

import pandas as pd

from ingestion.form4.parser import Form4, ReportingOwner, Row

TABLES = ["SUBMISSION", "REPORTINGOWNER", "OWNER_SIGNATURE", "NONDERIV_TRANS", "NONDERIV_HOLDING",
          "DERIV_TRANS", "DERIV_HOLDING", "FOOTNOTES"]
LINE_TABLES = {  # table -> (parser table name, is_holding, surrogate key)
    "NONDERIV_TRANS": ("non_derivative", False, "NONDERIV_TRANS_SK"),
    "DERIV_TRANS": ("derivative", False, "DERIV_TRANS_SK"),
    "NONDERIV_HOLDING": ("non_derivative", True, "NONDERIV_HOLDING_SK"),
    "DERIV_HOLDING": ("derivative", True, "DERIV_HOLDING_SK"),
}


def _s(v) -> str | None:
    if v is None or (isinstance(v, float) and pd.isna(v)):
        return None
    v = str(v).strip()
    return v or None


def _d(v) -> str | None:
    v = _s(v)
    return datetime.strptime(v, "%d-%b-%Y").date().isoformat() if v else None


def _n(v) -> Decimal | None:
    v = _s(v)
    if v is None:
        return None
    try:
        return Decimal(v)
    except InvalidOperation:
        raise ValueError(f"not a number: {v!r}") from None


def _b(v) -> bool | None:
    v = _s(v)
    if v is None:
        return None
    return v.lower() in ("1", "true", "y", "yes")


def _cik(v) -> str | None:
    v = _s(v)
    return v.zfill(10) if v else None


def _fns(r: dict) -> tuple[list[str], list[str]]:
    ids, price = [], []
    for k, v in r.items():
        if k.endswith("_FN") and _s(v):
            for f in str(v).split(","):
                f = f.strip()
                if f and f not in ids:
                    ids.append(f)
                if f and k == "TRANS_PRICEPERSHARE_FN" and f not in price:
                    price.append(f)
    return ids, price


def read_zip(z: zipfile.ZipFile) -> dict[str, pd.DataFrame]:
    names = {n.upper(): n for n in z.namelist()}
    out = {}
    for t in TABLES:
        n = names.get(f"{t}.TSV")
        # Default CSV quoting, not quoting=3: SEC wraps any value that contains `"` in quotes and doubles the
        # inner ones, e.g. "... LLC (""HH"")". quoting=3 kept the wrapper, so a 254-char signature became 258.
        out[t] = (pd.read_csv(z.open(n), sep="\t", dtype=str, keep_default_na=False, na_values=[""])
                  if n else pd.DataFrame(columns=["ACCESSION_NUMBER"]))
        out[t]["ACCESSION_NUMBER"] = out[t]["ACCESSION_NUMBER"].str.strip()
    return out


def _line(table: str, r: dict) -> Row:
    kind, holding, _ = LINE_TABLES[table]
    ids, price = _fns(r)
    deriv = kind == "derivative"
    return Row(
        table=kind, is_holding=holding,
        security_title=_s(r.get("SECURITY_TITLE")),
        transaction_date=_d(r.get("TRANS_DATE")), deemed_execution_date=_d(r.get("DEEMED_EXECUTION_DATE")),
        code=_s(r.get("TRANS_CODE")), form_type=_s(r.get("TRANS_FORM_TYPE")),
        equity_swap=_b(r.get("EQUITY_SWAP_INVOLVED")), timeliness=_s(r.get("TRANS_TIMELINESS")),
        shares=_n(r.get("TRANS_SHARES")), price=_n(r.get("TRANS_PRICEPERSHARE")),
        acquired_disposed=_s(r.get("TRANS_ACQUIRED_DISP_CD")),
        shares_after=_n(r.get("SHRS_OWND_FOLWNG_TRANS")), value_after=_n(r.get("VALU_OWND_FOLWNG_TRANS")),
        direct_indirect=_s(r.get("DIRECT_INDIRECT_OWNERSHIP")), nature_of_ownership=_s(r.get("NATURE_OF_OWNERSHIP")),
        conversion_or_exercise_price=_n(r.get("CONV_EXERCISE_PRICE")) if deriv else None,
        exercise_date=_d(r.get("EXCERCISE_DATE") or r.get("EXERCISE_DATE")) if deriv else None,   # sic, see 02_staging
        expiration_date=_d(r.get("EXPIRATION_DATE")) if deriv else None,
        underlying_title=_s(r.get("UNDLYNG_SEC_TITLE")) if deriv else None,
        underlying_shares=_n(r.get("UNDLYNG_SEC_SHARES")) if deriv else None,
        footnote_ids=ids, price_footnote_ids=price,
    )


def filings(t: dict[str, pd.DataFrame]):
    """Yield (Form4, filing_date) per SUBMISSION row, in file order."""
    def by_acc(name, sort=None):
        df = t[name]
        if sort and len(df):
            df = df.assign(_k=pd.to_numeric(df[sort])).sort_values("_k", kind="stable").drop(columns="_k")
        out: dict[str, list[dict]] = {}
        for r in df.astype(object).where(df.notna(), None).to_dict("records"):   # one pass, no per-group frames
            out.setdefault(r["ACCESSION_NUMBER"], []).append(r)
        return out

    owners, sigs, notes = by_acc("REPORTINGOWNER"), by_acc("OWNER_SIGNATURE"), by_acc("FOOTNOTES")
    lines = {name: by_acc(name, sk) for name, (_, _, sk) in LINE_TABLES.items()}
    for s in t["SUBMISSION"].to_dict("records"):
        acc = s["ACCESSION_NUMBER"]
        own = []
        for o in owners.get(acc, []):
            roles = {x.strip() for x in (_s(o.get("RPTOWNER_RELATIONSHIP")) or "").split(",")}
            own.append(ReportingOwner(cik=_cik(o.get("RPTOWNERCIK")), name=_s(o.get("RPTOWNERNAME")),
                                      is_director="Director" in roles, is_officer="Officer" in roles,
                                      is_ten_percent_owner="TenPercentOwner" in roles, is_other="Other" in roles,
                                      officer_title=_s(o.get("RPTOWNER_TITLE")), other_text=_s(o.get("RPTOWNER_TXT"))))
        fn = {}
        for f in notes.get(acc, []):
            if _s(f.get("FOOTNOTE_ID")) and f.get("FOOTNOTE_TXT") is not None:
                fn[_s(f["FOOTNOTE_ID"])] = str(f["FOOTNOTE_TXT"])
        tx, hold = [], []
        for name in ("NONDERIV_TRANS", "DERIV_TRANS", "NONDERIV_HOLDING", "DERIV_HOLDING"):
            for r in lines[name].get(acc, []):
                row = _line(name, r)
                row.footnote_ids = [f for f in row.footnote_ids if f in fn]
                row.price_footnote_ids = [f for f in row.price_footnote_ids if f in fn]
                (hold if row.is_holding else tx).append(row)
        sig = (sigs.get(acc) or [{}])[0]
        d = Form4(
            accession=acc, schema_version=None, document_type=_s(s.get("DOCUMENT_TYPE")),
            period_of_report=_d(s.get("PERIOD_OF_REPORT")),
            date_of_original_submission=_d(s.get("DATE_OF_ORIG_SUB")),
            not_subject_to_section16=_b(s.get("NOT_SUBJECT_SEC16")), aff10b5_one=_b(s.get("AFF10B5ONE")),
            issuer_cik=_cik(s.get("ISSUERCIK")), issuer_name=_s(s.get("ISSUERNAME")),
            issuer_ticker=(_s(s.get("ISSUERTRADINGSYMBOL")) or "").upper() or None,
            owners=own, transactions=tx, holdings=hold, footnotes=fn, remarks=_s(s.get("REMARKS")),
            signature_name=_s(sig.get("OWNERSIGNATURENAME")), signature_date=_d(sig.get("OWNERSIGNATUREDATE")),
        )
        yield d, _d(s.get("FILING_DATE"))


QUARTER_RE = re.compile(r"(\d{4})q([1-4])")


def quarter_range(spec: str) -> list[str]:
    """'2017q1:2025q3' -> ['2017q1', '2017q2', ..., '2025q3'], both ends included; '2025q3' -> ['2025q3']."""
    first, _, last = spec.strip().lower().partition(":")
    ends = []
    for q in (first, last or first):
        m = QUARTER_RE.fullmatch(q.strip())
        if not m:
            raise ValueError(f"quarter must look like 2017q1, got {q!r} in {spec!r}")
        ends.append((int(m[1]), int(m[2])))
    (y, n), end = ends
    if (y, n) > end:
        raise ValueError(f"{spec!r}: the first quarter is after the last")
    out = []
    while (y, n) <= end:
        out.append(f"{y}q{n}")
        y, n = (y, n + 1) if n < 4 else (y + 1, 1)
    return out


def task_share(quarters: list[str], index: int, count: int) -> list[str]:
    """The quarters task `index` of `count` loads: every count-th one, starting at its index. Every quarter
    goes to exactly one task; 35 quarters over 7 tasks is 5 each."""
    if count < 1 or not 0 <= index < count:
        raise ValueError(f"task index {index} is not in 0..{count - 1}")
    return quarters[index::count]


def task_env(environ=os.environ) -> tuple[int, int]:
    """(CLOUD_RUN_TASK_INDEX, CLOUD_RUN_TASK_COUNT), or (0, 1) outside a Cloud Run Job."""
    return int(environ.get("CLOUD_RUN_TASK_INDEX", "0")), int(environ.get("CLOUD_RUN_TASK_COUNT", "1"))


def dataset_uri(bucket: str, quarter: str) -> str:
    return f"gs://{bucket}/raw/form345/{quarter}/{quarter}_form345.zip"


def _log(severity: str, message: str, **fields) -> None:
    print(json.dumps({"severity": severity, "message": message, **fields}, default=str), flush=True)


def open_zip(src: str) -> tuple[zipfile.ZipFile, str]:
    if src.startswith("gs://"):
        from google.cloud import storage
        bucket, _, name = src[5:].partition("/")
        data = storage.Client().bucket(bucket).blob(name).download_as_bytes()
        return zipfile.ZipFile(io.BytesIO(data)), Path(name).name
    return zipfile.ZipFile(src), Path(src).name


def load_tables(conn, t: dict[str, pd.DataFrame], name: str, *, limit: int | None = None,
                keep_going: bool = False) -> tuple[dict, list[str], list[str]]:
    """Write every filing of one data set (read_zip output). Returns (stats, refused, failed).

    stats: submissions, inserted, skipped (already in the table; skipped_race_1062 of them lost a race to
    another loader), refused (load_filing's own checks, e.g. no owner CIK), deadlock_retries (MySQL
    1213 / 1205 retries inside load_filing), deadlock_failed (still failing after load_filing's
    ATTEMPTS tries). With keep_going=False a filing that still fails after its retries stops the
    load, as before CLO-114; with keep_going=True it is counted and listed, and the caller fails the
    quarter. Any other error always stops the load.
    """
    import pymysql

    from ingestion.form4.load import ATTEMPTS, RETRY_CODES, load_filing

    stats = {"zip": name, "submissions": len(t["SUBMISSION"]), "inserted": 0, "skipped": 0,
             "skipped_race_1062": 0, "refused": 0, "deadlock_retries": 0, "deadlock_failed": 0}
    refused, failed = [], []
    for i, (d, filing_date) in enumerate(filings(t)):
        if limit and i >= limit:
            break
        try:
            res = load_filing(conn, d, source="dataset", filing_date=filing_date, source_file=name)
            stats[res.status] += 1
            stats["deadlock_retries"] += res.retries
            stats["skipped_race_1062"] += int(res.lost_race)
        except ValueError as e:              # load_filing's own checks (missing CIKs, ...)
            stats["refused"] += 1
            refused.append(f"{d.accession}: {e}"[:200])
        except pymysql.err.OperationalError as e:
            if not (keep_going and e.args and e.args[0] in RETRY_CODES):
                raise
            stats["deadlock_failed"] += 1
            stats["deadlock_retries"] += ATTEMPTS - 1
            failed.append(f"{d.accession}: {e}"[:200])
        if (i + 1) % 5000 == 0:
            _log("INFO", "progress", done=i + 1, **stats)
    return stats, refused, failed


def quarter_recon(conn, z: zipfile.ZipFile, name: str) -> dict:
    """The CLO-68 file vs Cloud SQL checks for one zip: 7 SEC tables' rows + NONDERIV / DERIV shares."""
    from ingestion.recon.form4_three_way import checks, db_side, file_values

    rows = checks(name.split("_")[0], file_values(z), db_side(conn, name, lambda table: table), None)
    diff = [{"check": n, "file": a, "cloudsql": b} for n, a, b, r in rows if r == "DIFF"]
    return {"checks": len(rows), "diff": len(diff), "diff_items": diff}


def load_quarter(quarter: str, bucket: str, *, limit: int | None = None, task: tuple[int, int] = (0, 1)) -> str:
    """Load and reconcile one quarter; log one line. Returns ok | failed | recon_diff | recon_error."""
    from ingestion.cloudsql_conn import connect

    t0 = time.time()
    where = {"quarter": quarter, "task_index": task[0], "task_count": task[1]}
    try:
        z, name = open_zip(dataset_uri(bucket, quarter))
        t = read_zip(z)
        conn = connect()
        try:
            stats, refused, failed = load_tables(conn, t, name, limit=limit, keep_going=True)
            del t                            # free the data frames before the recon reads the zip again
            if limit:
                recon = {"skipped": "--limit"}
            else:
                try:
                    recon = quarter_recon(conn, z, name)
                except Exception as e:       # the load is done; report the recon problem, do not hide it
                    traceback.print_exc()
                    recon = {"error": repr(e)[:500]}
        finally:
            conn.close()
    except Exception as e:
        traceback.print_exc()
        _log("ERROR", "quarter failed", **where, error=repr(e)[:500], seconds=round(time.time() - t0, 1))
        return "failed"
    if stats["deadlock_failed"]:
        status = "failed"
    elif "error" in recon:
        status = "recon_error"
    elif recon.get("diff"):
        status = "recon_diff"
    else:
        status = "ok"
    _log("INFO" if status == "ok" else "ERROR", "quarter done", **where, status=status, **stats,
         seconds=round(time.time() - t0, 1), recon=recon, refused_examples=refused[:20],
         deadlock_failed_examples=failed[:20])
    return status


def run_quarters(spec: str, bucket: str, *, limit: int | None = None, environ=os.environ) -> int:
    t0 = time.time()
    task = task_env(environ)
    mine = task_share(quarter_range(spec), *task)
    _log("INFO", "task start", task_index=task[0], task_count=task[1], quarters=mine)
    status = {q: load_quarter(q, bucket, limit=limit, task=task) for q in mine}
    bad = {q: s for q, s in status.items() if s != "ok"}
    _log("ERROR" if bad else "INFO", "task done", task_index=task[0], task_count=task[1], quarters=mine,
         ok=len(mine) - len(bad), not_ok=bad, seconds=round(time.time() - t0, 1))
    return 1 if bad else 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument("--zip", help="local path or gs:// URI of <q>_form345.zip")
    src.add_argument("--quarters", help="range like 2017q1:2025q3 (or one quarter) from gs://$GCS_BUCKET/raw/form345/; "
                                        "a Cloud Run task loads its share (CLOUD_RUN_TASK_INDEX / _COUNT)")
    src.add_argument("--relink-only", action="store_true",
                     help="only run relink_all and print orphan_chains / forks (after every --quarters task)")
    ap.add_argument("--limit", type=int, help="first N filings only (smoke test; --quarters then skips the recon)")
    a = ap.parse_args(argv)
    if a.quarters:
        try:
            quarter_range(a.quarters)
        except ValueError as e:
            ap.error(str(e))

    from ingestion.cloudsql_conn import connect
    from ingestion.form4.load import relink_all

    if a.relink_only:
        t0 = time.time()
        conn = connect()
        try:
            health = relink_all(conn)
        finally:
            conn.close()
        _log("ERROR" if health["forks"] else "INFO", "relink done", **health, seconds=round(time.time() - t0, 1))
        return 1 if health["forks"] else 0

    if a.quarters:
        bucket = os.environ.get("GCS_BUCKET", "").strip()
        if not bucket:
            _log("ERROR", "GCS_BUCKET is not set (the bucket that holds raw/form345/)")
            return 2
        return run_quarters(a.quarters, bucket, limit=a.limit)

    t0 = time.time()
    z, name = open_zip(a.zip)
    t = read_zip(z)
    conn = connect()
    try:
        stats, refused, _ = load_tables(conn, t, name, limit=a.limit)
        stats["relink"] = relink_all(conn)
    finally:
        conn.close()
    stats["seconds"] = round(time.time() - t0, 1)
    stats["refused_examples"] = refused[:20]
    _log("INFO", "dataset load done", **stats)
    return 0


if __name__ == "__main__":
    sys.exit(main())
