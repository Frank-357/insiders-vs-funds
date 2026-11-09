"""CLO-75: the EDA aggregation on a tiny synthetic data set zip (no network, no real data)."""
import zipfile

import pandas as pd

from ingestion.eda import form4_eda as eda

SUB = ("ACCESSION_NUMBER\tFILING_DATE\tDOCUMENT_TYPE\tISSUERCIK\tISSUERNAME\tISSUERTRADINGSYMBOL\tAFF10B5ONE\n"
       "a1\t05-JAN-2026\t4\t0000000001\tAcme\tACME\t1\n"
       "a2\t06-JAN-2026\t4\t0000000002\tTypo Co\tTYPO\t0\n"
       "a3\t06-JAN-2026\t4/A\t0000000001\tAcme\tACME\t\n"
       "a4\t06-JAN-2026\t3\t0000000001\tAcme\tACME\t\n"
       "a5\t07-JAN-2026\t4\t0000000003\tShell\tNONE\t\n")
TR = ("ACCESSION_NUMBER\tTRANS_DATE\tTRANS_CODE\tTRANS_SHARES\tTRANS_PRICEPERSHARE\tTRANS_ACQUIRED_DISP_CD\n"
      "a1\t02-JAN-2026\tS\t100\t10\tD\n"
      "a1\t05-JAN-2026\tM\t50\t\tA\n"
      "a2\t02-JAN-2026\tS\t40000000\t525600000\tD\n"
      "a5\t02-JAN-2026\tS\t100\t10\tD\n")


def make_zip(tmp_path):
    p = tmp_path / "2026q1_form345.zip"
    with zipfile.ZipFile(p, "w") as z:
        z.writestr("SUBMISSION.tsv", SUB)
        z.writestr("NONDERIV_TRANS.tsv", TR)
    return p


def test_aggregate_quarter(tmp_path):
    out = eda.aggregate_quarter(make_zip(tmp_path))
    f = out["filings"].set_index("DOCUMENT_TYPE")
    assert f.loc["4", "filings"] == 3 and f.loc["4/A", "filings"] == 1     # Form 3 is not counted
    assert f.loc["4", "box_ticked"] == 1
    c = out["codes"].set_index("code")
    assert c.loc["S", "lines"] == 3 and c.loc["M", "no_price"] == 1
    d = out["delay"]
    assert set(d.delay) == {3, 4, 5}                                       # filed 05, 06, 07-Jan after a 02-Jan trade
    sy = out["sells_year"].iloc[0]
    assert sy.value_usd == 1000 and sy.suspect_lines == 1 and sy.no_ticker_lines == 1   # only a1's sale counts
    assert out["sells_top"].ACCESSION_NUMBER.tolist() == ["a2", "a1"]      # typo kept in the table, no-ticker not
