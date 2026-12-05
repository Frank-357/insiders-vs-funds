"""CLO-47 prerequisite: load one quarter of SEC's Form 3/4/5 data set (<q>_form345.zip) into Cloud SQL.

    python -m ingestion.form4.load_dataset --zip path/to/2025q3_form345.zip
    python -m ingestion.form4.load_dataset --zip gs://<bucket>/raw/form345/2025q3/2025q3_form345.zip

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
import sys
import time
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
        out[t] = (pd.read_csv(z.open(n), sep="\t", dtype=str, quoting=3, keep_default_na=False, na_values=[""])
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


def open_zip(src: str) -> tuple[zipfile.ZipFile, str]:
    if src.startswith("gs://"):
        from google.cloud import storage
        bucket, _, name = src[5:].partition("/")
        data = storage.Client().bucket(bucket).blob(name).download_as_bytes()
        return zipfile.ZipFile(io.BytesIO(data)), Path(name).name
    return zipfile.ZipFile(src), Path(src).name


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--zip", required=True, help="local path or gs:// URI of <q>_form345.zip")
    ap.add_argument("--limit", type=int, help="first N filings only (smoke test)")
    a = ap.parse_args(argv)

    from ingestion.cloudsql_conn import connect
    from ingestion.form4.load import load_filing, relink_all

    t0 = time.time()
    z, name = open_zip(a.zip)
    t = read_zip(z)
    conn = connect()
    stats = {"zip": name, "submissions": len(t["SUBMISSION"]), "inserted": 0, "skipped": 0, "refused": 0}
    refused = []
    try:
        for i, (d, filing_date) in enumerate(filings(t)):
            if a.limit and i >= a.limit:
                break
            try:
                res = load_filing(conn, d, source="dataset", filing_date=filing_date, source_file=name)
                stats[res.status] += 1
            except ValueError as e:              # load_filing's own checks (missing CIKs, ...)
                stats["refused"] += 1
                refused.append(f"{d.accession}: {e}"[:200])
            if (i + 1) % 5000 == 0:
                print(json.dumps({"severity": "INFO", "message": "progress", "done": i + 1, **stats}), flush=True)
        stats["relink"] = relink_all(conn)
    finally:
        conn.close()
    stats["seconds"] = round(time.time() - t0, 1)
    stats["refused_examples"] = refused[:20]
    print(json.dumps({"severity": "INFO", "message": "dataset load done", **stats}, default=str), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
