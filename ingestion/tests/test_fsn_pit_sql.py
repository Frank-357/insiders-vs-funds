"""CLO-55: the FSN point-in-time SQL (spark/fsn_pit_sql.py), run on sqlite3 instead of Spark.

pytest.ini ignores spark/ (notebooks need the `spark` global), so this test lives here and loads the SQL module
by path. The synthetic test always runs; the Apple test runs when the real 2009q4 + 2010q4 FSN zips are in
DATA_DIR/fsn/ (gcloud storage cp gs://<bucket>/raw/fsn/2009q4/2009q4_notes.zip ..., same for 2010q4).
"""
import importlib.util
import sqlite3
import zipfile
from pathlib import Path

import pandas as pd
import pytest

from ingestion.sec_http import DATA_DIR

_p = Path(__file__).resolve().parents[2] / "spark" / "fsn_pit_sql.py"
_spec = importlib.util.spec_from_file_location("fsn_pit_sql", _p)
F = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(F)


def _run(sub: pd.DataFrame, num: pd.DataFrame) -> sqlite3.Connection:
    con = sqlite3.connect(":memory:")
    sub.to_sql("bronze_fsn_sub", con, index=False)
    num.to_sql("bronze_fsn_num", con, index=False)
    con.execute(f"CREATE TABLE silver_fsn_value AS {F.SILVER_SQL}")
    con.execute(f"CREATE TABLE gold_fundamental_pit AS {F.gold_sql()}")
    return con


def _sub(adsh, cik, filed, q):
    return dict(adsh=adsh, cik=cik, name="X", sic="1", fye="0930", form="10-K", period="20090930", fy="2009",
                fp="FY", filed=filed, accepted=filed + " 16:00:00.0", prevrpt="0", src_quarter=q)


def _num(adsh, tag, ddate, value, q, dimh="0x00000000", iprx="0", coreg=None, uom="USD"):
    return dict(adsh=adsh, tag=tag, version="us-gaap/2009", ddate=ddate, qtrs="0", uom=uom, dimh=dimh, iprx=iprx,
                value=value, coreg=coreg, src_quarter=q)


def test_versions_and_filters():
    sub = pd.DataFrame([_sub("A-09", "1", "20091027", "2009q4"), _sub("A-10", "1", "20101027", "2010q4")])
    num = pd.DataFrame([
        _num("A-09", "Liabilities", "20090930", "26.0", "2009q4"),
        _num("A-10", "Liabilities", "20090930", "15.8", "2010q4"),           # restated a year later
        _num("A-09", "Liabilities", "20090930", "9.9", "2009q4", dimh="0xabc"),   # a segment: dropped
        _num("A-09", "Liabilities", "20090930", "9.9", "2009q4", coreg="Sub"),    # co-registrant: dropped
        _num("A-09", "Liabilities", "20090930", "9.9", "2009q4", iprx="1"),       # 2nd iprx: dropped
        _num("A-09", "Liabilities", "20090930", "9.9", "2009q4", uom="EUR"),      # silver keeps, gold drops
        _num("A-09", "Revenues", "20090930", "50.0", "2009q4"),                   # not a gold tag
    ])
    con = _run(sub, num)
    assert con.execute("SELECT COUNT(*) FROM silver_fsn_value").fetchone()[0] == 4
    rows = con.execute("SELECT filed, value_usd, version_no, n_versions, is_first_report FROM gold_fundamental_pit "
                       "ORDER BY version_no").fetchall()
    assert rows == [("20091027", 26.0, 1, 2, 1), ("20101027", 15.8, 2, 2, 0)]


def _load(q: str):
    z = zipfile.ZipFile(DATA_DIR / "fsn" / f"{q}_notes.zip")
    kw = dict(sep="\t", dtype=str, quoting=3, keep_default_na=False, na_values=[""])
    sub = pd.read_csv(z.open("sub.tsv"), usecols=F.SUB_COLS, **kw)
    num = pd.read_csv(z.open("num.tsv"), usecols=F.NUM_COLS, **kw)
    num = num[num.tag.isin(F.GOLD_TAGS)]          # keeps the test fast; the SQL filters again anyway
    return sub.assign(src_quarter=q), num.assign(src_quarter=q)


@pytest.mark.skipif(not all((DATA_DIR / "fsn" / f"{q}_notes.zip").exists() for q in ("2009q4", "2010q4")),
                    reason="FSN 2009q4 / 2010q4 zips not in DATA_DIR/fsn")
def test_apple_fy2009_liabilities_both_versions():
    parts = [_load(q) for q in ("2009q4", "2010q4")]
    con = _run(pd.concat([p[0] for p in parts]), pd.concat([p[1] for p in parts]))
    rows = con.execute(F.APPLE_CHECK_SQL).fetchall()
    assert [(r[1], r[2]) for r in rows] == F.APPLE_EXPECTED
    assert [r[3:] for r in rows] == [(1, 2, 1), (2, 2, 0)]
