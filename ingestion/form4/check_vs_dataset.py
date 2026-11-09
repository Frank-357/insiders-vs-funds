"""Cross-check parse_form4 against SEC's Form 3/4/5 structured data set.

Samples N Form 4 filings from a quarterly *_form345.zip, downloads each filing's XML
from EDGAR, parses it, and compares per filing: number of transaction rows, the multiset
of transaction codes, and total shares, separately for Table I and Table II.

    python -m ingestion.form4.check_vs_dataset path/to/2026q3_form345.zip --n 60

Needs SEC_USER_AGENT in .env (repo root).
"""
import argparse
import random
import sys
import zipfile
from collections import Counter
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "spikes"))
from common import SecSession  # noqa: E402

from ingestion.form4.parser import parse_form4  # noqa: E402


def read(z, name):
    # compare the whole file name: "NONDERIV_TRANS.TSV".endswith("DERIV_TRANS.TSV") is True
    member = next(n for n in z.namelist() if n.rsplit("/", 1)[-1].upper() == name)
    with z.open(member) as f:
        return pd.read_csv(f, sep="\t", dtype=str, low_memory=False)


def summarize_ds(df):
    out = {}
    for acc, g in df.groupby("ACCESSION_NUMBER"):
        sh = sum((Decimal(x) for x in g.TRANS_SHARES.dropna()), Decimal(0))
        out[acc] = (len(g), Counter(g.TRANS_CODE.fillna("")), sh)
    return out


def summarize_rows(rows):
    # SEC's data set rounds shares to 2 decimals (185.7190 -> 185.72); do the same per row.
    sh = sum((r.shares.quantize(Decimal("0.01"), ROUND_HALF_UP) for r in rows if r.shares is not None),
             Decimal(0))
    return len(rows), Counter(r.code or "" for r in rows), sh


def classify(content: bytes, acc: str, nd: dict, dv: dict) -> tuple[str, str]:
    """Compare one downloaded filing with the data set: MATCH, DIFF or PARSE-ERROR.
    A parser failure is a real mismatch and is never skipped (review of PR #3)."""
    try:
        doc = parse_form4(content, accession=acc)
    except Exception as e:
        return "PARSE-ERROR", str(e)
    mine_nd = summarize_rows([r for r in doc.transactions if r.table == "non_derivative"])
    mine_dv = summarize_rows([r for r in doc.transactions if r.table == "derivative"])
    want_nd = nd.get(acc, (0, Counter(), Decimal(0)))
    want_dv = dv.get(acc, (0, Counter(), Decimal(0)))
    if mine_nd == want_nd and mine_dv == want_dv:
        return "MATCH", ""
    return "DIFF", f"\n   parser  nd {mine_nd}  dv {mine_dv}\n   dataset nd {want_nd}  dv {want_dv}"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("zip")
    ap.add_argument("--n", type=int, default=60)
    ap.add_argument("--seed", type=int, default=1)
    a = ap.parse_args()

    z = zipfile.ZipFile(a.zip)
    sub = read(z, "SUBMISSION.TSV")
    sub = sub[sub.DOCUMENT_TYPE == "4"]
    nd = summarize_ds(read(z, "NONDERIV_TRANS.TSV"))
    dv = summarize_ds(read(z, "DERIV_TRANS.TSV"))
    random.seed(a.seed)
    sample = sub.sample(a.n, random_state=a.seed)

    sec = SecSession()
    ok = bad = skipped = 0
    for acc, cik in zip(sample.ACCESSION_NUMBER, sample.ISSUERCIK):
        base = f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{acc.replace('-', '')}"
        try:
            items = [i["name"] for i in sec.get(base + "/index.json").json()["directory"]["item"]]
            xml = next(n for n in items if n.endswith(".xml"))
            content = sec.get(f"{base}/{xml}").content
        except Exception as e:  # download problems only (SEC sometimes answers 503)
            print("FETCH-ERROR", acc, e)
            skipped += 1
            continue
        status, detail = classify(content, acc, nd, dv)
        if status == "MATCH":
            ok += 1
        else:  # DIFF or PARSE-ERROR: both count as mismatches
            bad += 1
            print(status, acc, detail)
    print(f"\nMATCH {ok}/{ok + bad}  (fetch errors skipped: {skipped})")
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
