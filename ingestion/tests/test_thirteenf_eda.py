"""CLO-76: the 13F EDA aggregation on tiny synthetic data set zips (no network, no real data)."""
import zipfile
from datetime import date

import pandas as pd

from ingestion.eda import thirteenf_eda as eda

SUB_HEAD = "ACCESSION_NUMBER\tFILING_DATE\tSUBMISSIONTYPE\tCIK\tPERIODOFREPORT\n"
COVER_HEAD = ("ACCESSION_NUMBER\tREPORTCALENDARORQUARTER\tISAMENDMENT\tAMENDMENTTYPE\tREPORTTYPE\t"
              "FILINGMANAGER_NAME\n")
INFO_HEAD = ("ACCESSION_NUMBER\tINFOTABLE_SK\tNAMEOFISSUER\tTITLEOFCLASS\tCUSIP\tFIGI\tVALUE\tSSHPRNAMT\t"
             "SSHPRNAMTTYPE\tPUTCALL\tINVESTMENTDISCRETION\tOTHERMANAGER\tVOTING_AUTH_SOLE\t"
             "VOTING_AUTH_SHARED\tVOTING_AUTH_NONE\n")

APPLE = "037833100"      # real CUSIP, check digit valid
MSFT = "594918104"

QUARTER_END = date(2025, 6, 30)
ON_TIME = date(2025, 8, 1)      # inside quarter end + 45 days (2025-08-14)
LATE = date(2025, 9, 1)         # outside it


def d(x: date) -> str:
    return x.strftime("%d-%b-%Y").upper()


def sub_row(acc, filed, cik, period=QUARTER_END, subtype="13F-HR"):
    return [acc, d(filed), subtype, cik, d(period)]


def cover_row(acc, amend_type="", is_amend=""):
    return [acc, d(QUARTER_END), is_amend, amend_type, "13F HOLDINGS REPORT", "Test Capital"]


def info_row(acc, cusip, value, shares, kind="SH", putcall="", name="ACME CORP", figi=""):
    return [acc, "1", name, "Stock", cusip, figi, str(value), str(shares), kind, putcall,
            "SOLE", "0", str(shares), "0", "0"]


def make_zip(path, sub_rows, cover_rows, info_rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("SUBMISSION.tsv", SUB_HEAD + "".join("\t".join(r) + "\n" for r in sub_rows))
        z.writestr("COVERPAGE.tsv", COVER_HEAD + "".join("\t".join(r) + "\n" for r in cover_rows))
        z.writestr("INFOTABLE.tsv", INFO_HEAD + "".join("\t".join(r) + "\n" for r in info_rows))
    return path


def test_late_filings_do_not_count(tmp_path):
    """A filing that arrives after quarter end + 45 days is not public on the event day (spec D2/D4)."""
    z = make_zip(tmp_path / "a_form13f.zip",
                 [sub_row("a1", ON_TIME, "0000000001"), sub_row("a2", LATE, "0000000002")],
                 [cover_row("a1"), cover_row("a2")],
                 [info_row("a1", APPLE, 1000, 10), info_row("a2", APPLE, 1000, 10)])
    out = eda.aggregate_file(z)
    assert out["filings"].filings.sum() == 2 and out["filings"].late.sum() == 1
    assert list(out["filer_pairs"].cik) == ["0000000001"]
    # both rows are still counted as holdings rows; only the holder count applies the deadline
    assert out["rows"]["rows"].sum() == 2
    assert set(out["pairs"].cik) == {"0000000001"}


def test_deadline_rolls_past_a_weekend(tmp_path):
    """2025Q4 is due 2026-02-14, a Saturday; Presidents' Day follows, so the deadline is Tuesday the 17th."""
    q4 = date(2025, 12, 31)
    z = make_zip(tmp_path / "f_form13f.zip",
                 [sub_row("f1", date(2026, 2, 13), "0000000001", period=q4),    # Friday, plainly on time
                  sub_row("f2", date(2026, 2, 17), "0000000002", period=q4),    # the rolled deadline itself
                  sub_row("f3", date(2026, 2, 18), "0000000003", period=q4)],   # a day late
                 [cover_row("f1"), cover_row("f2"), cover_row("f3")],
                 [info_row("f1", APPLE, 1000, 10), info_row("f2", APPLE, 1000, 10),
                  info_row("f3", APPLE, 1000, 10)])
    out = eda.aggregate_file(z)
    assert out["filings"].late.sum() == 1
    assert set(out["filer_pairs"].cik) == {"0000000001", "0000000002"}


def test_restatement_replaces_the_original(tmp_path):
    """RESTATEMENT replaces what it restates; NEW HOLDINGS is additive and keeps the original."""
    z = make_zip(tmp_path / "b_form13f.zip",
                 [sub_row("b1", ON_TIME, "0000000001"),
                  sub_row("b2", ON_TIME, "0000000001", subtype="13F-HR/A"),
                  sub_row("b3", ON_TIME, "0000000002"),
                  sub_row("b4", ON_TIME, "0000000002", subtype="13F-HR/A")],
                 [cover_row("b1"), cover_row("b2", "RESTATEMENT", "Y"),
                  cover_row("b3"), cover_row("b4", "NEW HOLDINGS", "Y")],
                 [info_row("b1", APPLE, 1000, 10),      # restated away
                  info_row("b2", MSFT, 2000, 20),       # the restatement is what counts for filer 1
                  info_row("b3", APPLE, 1000, 10),
                  info_row("b4", MSFT, 2000, 20)])      # additive: filer 2 holds both
    pairs = eda.aggregate_file(z)["pairs"]
    held = {(r.cusip, r.cik) for r in pairs.itertuples()}
    assert ("037833100", "0000000001") not in held        # the original it restates is gone
    assert ("594918104", "0000000001") in held
    assert ("037833100", "0000000002") in held and ("594918104", "0000000002") in held


def test_same_day_new_holdings_breaks_the_tie_on_accession(tmp_path):
    """MART.fact_fund_holding treats a same-day NEW HOLDINGS with a higher accession as filed later, so it
    is still additive. The EDA has to agree or CLO-67's reconciliation will not line up."""
    day = date(2026, 1, 10)
    q4 = date(2025, 12, 31)
    z = make_zip(tmp_path / "h_form13f.zip",
                 [sub_row("h1", date(2026, 1, 2), "0000000001", period=q4),
                  sub_row("h3", day, "0000000001", period=q4, subtype="13F-HR/A"),   # the restatement
                  sub_row("h4", day, "0000000001", period=q4, subtype="13F-HR/A")],  # same day, higher acc
                 [cover_row("h1"), cover_row("h3", "RESTATEMENT", "Y"),
                  cover_row("h4", "NEW HOLDINGS", "Y")],
                 [info_row("h1", APPLE, 1000, 10), info_row("h3", MSFT, 2000, 20),
                  info_row("h4", "68389X105", 3000, 30)])
    assert set(eda.aggregate_file(z)["pairs"].cusip) == {MSFT, "68389X105"}


def test_isamendment_flag_also_marks_an_amendment(tmp_path):
    """A couple of filings per file say 13F-HR but set ISAMENDMENT = Y; the SQL counts those as amendments."""
    z = make_zip(tmp_path / "i_form13f.zip",
                 [sub_row("i1", ON_TIME, "0000000001"),
                  sub_row("i2", date(2025, 8, 5), "0000000001")],                  # plain 13F-HR ...
                 [cover_row("i1"), cover_row("i2", "RESTATEMENT", "Y")],           # ... but flagged + typed
                 [info_row("i1", APPLE, 1000, 10), info_row("i2", MSFT, 2000, 20)])
    # the flagged one is the latest restatement, so it replaces the original
    assert set(eda.aggregate_file(z)["pairs"].cusip) == {MSFT}


def test_new_holdings_before_the_restatement_does_not_count(tmp_path):
    """spec 3.2 (11/12): a restatement re-files the whole report, so a NEW HOLDINGS filed strictly before it
    is already inside it and must not be added again; one filed after it still is."""
    early, restate, late = date(2026, 1, 5), date(2026, 1, 10), date(2026, 1, 20)
    q4 = date(2025, 12, 31)                                   # due 2026-02-17, so all three are on time
    z = make_zip(tmp_path / "g_form13f.zip",
                 [sub_row("g1", date(2026, 1, 2), "0000000001", period=q4),
                  sub_row("g2", early, "0000000001", period=q4, subtype="13F-HR/A"),
                  sub_row("g3", restate, "0000000001", period=q4, subtype="13F-HR/A"),
                  sub_row("g4", late, "0000000001", period=q4, subtype="13F-HR/A")],
                 [cover_row("g1"), cover_row("g2", "NEW HOLDINGS", "Y"),
                  cover_row("g3", "RESTATEMENT", "Y"), cover_row("g4", "NEW HOLDINGS", "Y")],
                 [info_row("g1", APPLE, 1000, 10),            # original: restated away
                  info_row("g2", "88160R101", 1000, 10),      # NEW HOLDINGS before it: inside the restatement
                  info_row("g3", MSFT, 2000, 20),             # the restatement itself
                  info_row("g4", "68389X105", 3000, 30)])     # NEW HOLDINGS after it: still additive
    held = set(eda.aggregate_file(z)["pairs"].cusip)
    assert held == {MSFT, "68389X105"}


def test_options_and_prn_are_left_out(tmp_path):
    z = make_zip(tmp_path / "c_form13f.zip",
                 [sub_row("c1", ON_TIME, "0000000001")],
                 [cover_row("c1")],
                 [info_row("c1", APPLE, 1000, 10),
                  info_row("c1", MSFT, 1000, 10, putcall="Call"),
                  info_row("c1", MSFT, 1000, 10, kind="PRN")])
    out = eda.aggregate_file(z)
    r = out["rows"].iloc[0]
    assert r["rows"] == 3 and r.stock_rows == 1 and r.option_rows == 1 and r.prn_rows == 1
    assert list(out["pairs"].cusip) == [APPLE]            # only the plain stock line is a holding


def test_value_unit_switches_on_filing_date(tmp_path):
    """VALUE is in $1,000s before 2023-01-03 and in dollars from then on, by FILING_DATE."""
    old_q, new_q = date(2022, 9, 30), QUARTER_END
    z = make_zip(tmp_path / "d_form13f.zip",
                 [sub_row("d1", date(2022, 11, 1), "0000000001", period=old_q),
                  sub_row("d2", ON_TIME, "0000000001", period=new_q)],
                 [cover_row("d1"), cover_row("d2")],
                 [info_row("d1", APPLE, 1500, 10),        # 1,500 thousand -> $1.5M -> $150,000/share
                  info_row("d2", APPLE, 1500, 10)])       # 1,500 dollars -> $150/share
    out = eda.aggregate_file(z)
    value_by_q = out["rows"].set_index("period").value_usd
    assert value_by_q[pd.Timestamp(old_q)] == 1_500_000 and value_by_q[pd.Timestamp(new_q)] == 1_500
    # the histogram buckets prices by round(log10(price) * 20), so a bucket is only accurate to ~6%
    prices = sorted(10 ** (b / eda.HIST_STEPS_PER_DECADE) for b in out["unit_hist"].bucket)
    assert abs(prices[0] / 150 - 1) < 0.07 and abs(prices[1] / 150_000 - 1) < 0.07


def test_holder_stats_dedupes_across_files(tmp_path):
    """The same fund filing for one quarter in two data set files must count as one holder."""
    common = dict(cusip=APPLE)
    z1 = make_zip(tmp_path / "e1_form13f.zip", [sub_row("e1", ON_TIME, "0000000001")],
                  [cover_row("e1")], [info_row("e1", **common, value=1000, shares=10)])
    z2 = make_zip(tmp_path / "e2_form13f.zip", [sub_row("e2", ON_TIME, "0000000001")],
                  [cover_row("e2")], [info_row("e2", **common, value=1000, shares=10)])
    pairs = pd.concat([eda.aggregate_file(z)["pairs"] for z in (z1, z2)], ignore_index=True)
    dist, _ = eda.holder_stats(pairs)
    assert len(dist) == 1 and dist.cusips.iloc[0] == 1 and dist["max"].iloc[0] == 1

    # the same thing again through the on-disk path the full run uses, which must agree
    pairs_dir = tmp_path / "pairs"
    pairs_dir.mkdir()
    for z in (z1, z2):
        eda.aggregate_file(z, pairs_dir)
    dist_disk, _ = eda.holder_stats_partitioned(pairs_dir)
    assert dist_disk.drop(columns="period").equals(dist.drop(columns="period"))
    assert len(list(pairs_dir.glob("*/*.csv"))) == 2      # one part per data set file, under the quarter


def test_holder_growth_needs_ten_holders_last_quarter(tmp_path):
    """Growth is only defined on the D2 universe: at least 10 funds held it in the previous quarter."""
    q1, q2 = pd.Timestamp("2025-03-31"), pd.Timestamp("2025-06-30")
    pairs = pd.DataFrame(
        [{"period": q1, "cusip": APPLE, "cik": f"{i:010d}"} for i in range(10)]
        + [{"period": q2, "cusip": APPLE, "cik": f"{i:010d}"} for i in range(15)]
        + [{"period": q1, "cusip": MSFT, "cik": "0000000001"}]
        + [{"period": q2, "cusip": MSFT, "cik": f"{i:010d}"} for i in range(9)])
    dist, growth = eda.holder_stats(pairs)
    assert dist.set_index("period").loc[q2, "cusips_ge10"] == 1          # only APPLE clears 10 in q2
    row = growth.set_index("period").loc[q2]
    assert row.cusips == 1 and abs(row.g_p50 - 0.5) < 1e-9              # 10 -> 15 holders, MSFT excluded
