"""CLO-75: the EDA aggregation and charts on tiny synthetic data set zips (no network, no real data)."""
import zipfile
from datetime import date, timedelta

import pandas as pd

from ingestion.eda import form4_eda as eda

SUB_HEAD = "ACCESSION_NUMBER\tFILING_DATE\tDOCUMENT_TYPE\tISSUERCIK\tISSUERNAME\tISSUERTRADINGSYMBOL\tAFF10B5ONE\n"
TR_HEAD = ("ACCESSION_NUMBER\tTRANS_DATE\tTRANS_CODE\tTRANS_SHARES\tTRANS_PRICEPERSHARE\tTRANS_PRICEPERSHARE_FN\t"
           "TRANS_ACQUIRED_DISP_CD\n")


def d(x: date) -> str:
    return x.strftime("%d-%b-%Y")


def make_zip(path, sub_rows, tr_rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("SUBMISSION.tsv", SUB_HEAD + "".join("\t".join(r) + "\n" for r in sub_rows))
        z.writestr("NONDERIV_TRANS.tsv", TR_HEAD + "".join("\t".join(r) + "\n" for r in tr_rows))


def quarter_zip(root, year, q, tag="x"):
    """One quarter, all filed on its first Monday: a sale of a Thursday trade (2 business days, 4 calendar
    days later), a same-day sale with the 10b5-1 box ticked, a filing with only an award and an exercise
    (price only in a footnote), and a 4/A that repeats the first sale."""
    first = date(year, 3 * q - 2, 1)
    mon = first + timedelta(days=(7 - first.weekday()) % 7)
    thu = mon - timedelta(days=4)

    def acc(n):
        return f"{tag}{year}{q}{n}"

    sub = [[acc(1), d(mon), "4", "0000000001", "Acme", "ACME", "0"],
           [acc(2), d(mon), "4", "0000000001", "Acme", "ACME", "1"],
           [acc(3), d(mon), "4", "0000000002", "Beta", "BETA", "0"],
           [acc(4), d(mon), "4/A", "0000000001", "Acme", "ACME", "0"]]
    tr = [[acc(1), d(thu), "S", "100", "10", "", "D"],
          [acc(2), d(mon), "S", "200", "10", "", "D"],
          [acc(3), d(mon), "A", "50", "0", "", "A"],
          [acc(3), d(mon), "M", "50", "", "F1", "A"],
          [acc(4), d(thu), "S", "100", "10", "", "D"]]
    z = root / f"{year}q{q}" / f"{year}q{q}_form345.zip"
    make_zip(z, sub, tr)
    return z


def test_aggregate_quarter(tmp_path):
    out = eda.aggregate_quarter(quarter_zip(tmp_path, 2026, 1))
    f = out["filings"].set_index("DOCUMENT_TYPE")
    assert f.loc["4", "filings"] == 3 and f.loc["4/A", "filings"] == 1
    # 10b5-1 denominator: Form 4 with a sale line and the box reported (the award-only filing is not one)
    assert f.loc["4", "sale_filings"] == 2 and f.loc["4", "sale_reported"] == 2 and f.loc["4", "sale_ticked"] == 1
    c = out["codes"].set_index("code")
    assert c.loc["M", "no_price"] == 1 and c.loc["M", "no_price_but_footnote"] == 1
    dl = out["delay"]
    assert dl[dl.group == "S"].groupby("bd").lines.sum().to_dict() == {0: 1, 2: 2}     # Thursday -> Monday: 2 business days
    assert dl[dl.group == "S"].groupby("cal").lines.sum().to_dict() == {0: 1, 4: 2}    # ... but 4 calendar days
    sy = out["sells_year"].set_index("DOCUMENT_TYPE")
    assert sy.loc["4", "value_usd"] == 3000 and sy.loc["4/A", "value_usd"] == 1000


def test_two_quarters_of_one_year_add_up(tmp_path):
    """The bug in the first version: per-quarter rows were reported as if they were whole years."""
    outs = [eda.aggregate_quarter(quarter_zip(tmp_path, 2026, q)) for q in (1, 2)]
    ann = pd.concat([o["sells_year"] for o in outs]).groupby("year").value_usd.sum()
    assert ann.to_dict() == {2026: 2 * (3000 + 1000)}
    med = eda.pooled_median(pd.concat([o["sells_hist"] for o in outs]))
    assert abs(med - 1000) < 1       # lines are 1000, 2000, 1000 per quarter: the pooled median is 1000


def test_typos_and_no_ticker_stay_out_of_totals(tmp_path):
    sub = [["a1", "05-Jan-2026", "4", "0000000001", "Acme", "ACME", "0"],
           ["a2", "05-Jan-2026", "4", "0000000002", "Typo", "TYPO", "0"],
           ["a3", "05-Jan-2026", "4", "0000000003", "Shell", "NONE", "0"]]
    tr = [["a1", "02-Jan-2026", "S", "100", "10", "", "D"],
          ["a2", "02-Jan-2026", "S", "40000000", "525600000", "", "D"],
          ["a3", "02-Jan-2026", "S", "100", "10", "", "D"]]
    make_zip(tmp_path / "2026q1_form345.zip", sub, tr)
    out = eda.aggregate_quarter(tmp_path / "2026q1_form345.zip")
    sy = out["sells_year"].iloc[0]
    assert sy.value_usd == 1000 and sy.suspect_lines == 1 and sy.no_ticker_lines == 1
    kinds = out["sells_top"].set_index("ACCESSION_NUMBER").kind.to_dict()
    assert kinds == {"a1": "normal", "a2": "typo"}      # the typo has its own list; the no-ticker line is dropped


def test_charts_run_end_to_end_on_small_data(tmp_path):
    """Smoke test: aggregate + charts on five synthetic quarters, so a hard-coded year or a missing column
    fails here and not on the day the real data changes."""
    for y, q in [(2024, 1), (2024, 2), (2024, 3), (2024, 4), (2025, 1)]:
        quarter_zip(tmp_path / "zips", y, q, tag=f"t{y}{q}")
    eda.cmd_aggregate(tmp_path / "zips", tmp_path / "agg")
    eda.cmd_charts(tmp_path / "agg", tmp_path / "fig")
    assert sorted(p.name for p in (tmp_path / "fig").glob("*.png")) == [
        "1_filings_per_year.png", "2_transaction_codes.png", "3_filing_delay.png", "4_10b5-1_share.png"]
    md = (tmp_path / "fig" / "form4_eda.md").read_text(encoding="utf-8")
    assert "## 口径" in md and "Findings that shaped the design" in md
