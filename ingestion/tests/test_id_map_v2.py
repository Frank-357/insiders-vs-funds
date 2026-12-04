"""Unit tests for ingestion.id_map.v2 (validity ranges, universe) and rules.apply_overrides (CLO-50)."""
import pandas as pd
import pytest

from ingestion.id_map import rules, v2


def _q(rows):
    return pd.DataFrame(rows, columns=["cusip", "quarter", "cik", "ticker", "category", "method", "ticker_source"])


def test_quarters_inclusive():
    assert v2.quarters("2017Q4", "2018Q2") == ["2017Q4", "2018Q1", "2018Q2"]


def test_ranges_stitch_same_mapping_and_split_on_change_or_gap():
    by_q = _q([
        # Facebook: FB for 3 quarters, then META (same CIK) -> 2 ranges
        ("30303M102", "2022Q1", "0001326801", "FB", "common", "pit_form4", "resolved"),
        ("30303M102", "2021Q4", "0001326801", "FB", "common", "pit_form4", "resolved"),
        ("30303M102", "2022Q2", "0001326801", "FB", "common", "pit_form4", "resolved"),
        ("30303M102", "2022Q3", "0001326801", "META", "common", "pit_form4", "resolved"),
        # a CUSIP missing from 2018Q2 -> the gap starts a new range
        ("11111X101", "2018Q1", "0000000011", "ABC", "common", "pit_form4", "resolved"),
        ("11111X101", "2018Q3", "0000000011", "ABC", "common", "pit_form4", "resolved"),
        # never mapped: one range with empty cik / ticker
        ("22222X101", "2018Q1", None, None, "unknown", None, None),
        ("22222X101", "2018Q2", None, None, "unknown", None, None),
    ])
    r = v2.ranges(by_q).sort_values(["cusip", "quarter_from"]).reset_index(drop=True)
    fb = r[r.cusip == "30303M102"]
    assert list(zip(fb.ticker, fb.quarter_from, fb.quarter_to, fb.n_quarters)) == [
        ("FB", "2021Q4", "2022Q2", 3), ("META", "2022Q3", "2022Q3", 1)]
    assert fb.valid_from.iloc[0] == "2021-12-31" and fb.valid_to.iloc[0] == "2022-06-30"
    assert list(r[r.cusip == "11111X101"].quarter_from) == ["2018Q1", "2018Q3"]
    one = r[r.cusip == "22222X101"]
    assert len(one) == 1 and pd.isna(one.cik.iloc[0]) and one.n_quarters.iloc[0] == 2


def test_universe_matches_spec_section_2():
    df = pd.DataFrame({
        "category": ["common", "adr", "unknown", "unknown", "unknown", "common"],
        "cik": ["1", "2", "3", None, "5", "6"],
        "title_13f": ["COM", "ADR", "COM", "COM", "PFD SER A", "COM"],
        "check_digit_ok": [True, True, True, True, True, False],
        "holders": [10, 50, 12, 99, 40, 30],
    })
    assert list(v2.in_universe(df)) == [True, False, True, False, False, False]


OV = rules.OVERRIDE_COLUMNS


def test_apply_overrides_range_and_none():
    sel = pd.DataFrame({"cusip": ["A1", "B2"], "cik": ["0000000001", "0000000002"], "ticker": ["AAA", "BBB"],
                        "method": ["pit_form4", "exact_name"], "ticker_source": ["resolved", "cik_form4"]})
    ov = pd.DataFrame([
        ("A1", "2018Q1", "2019Q4", "0000000009", "ZZZ", "checked against 10-K", "jw"),
        ("B2", "2020Q1", "", "NONE", "NONE", "wrong name match", "jw"),
    ], columns=OV)
    out = rules.apply_overrides(sel, ov, "2019Q2").set_index("cusip")
    assert (out.at["A1", "cik"], out.at["A1", "ticker"], out.at["A1", "method"]) == ("0000000009", "ZZZ", "override")
    assert out.at["B2", "ticker"] == "BBB"                         # 2019Q2 is before B2's override starts
    out = rules.apply_overrides(sel, ov, "2021Q1").set_index("cusip")
    assert out.at["A1", "ticker"] == "AAA"                         # after A1's override ends
    assert pd.isna(out.at["B2", "cik"]) and pd.isna(out.at["B2", "ticker"])   # open-ended, NONE clears


def test_apply_overrides_needs_reason():
    sel = pd.DataFrame({"cusip": ["A1"], "cik": ["1"], "ticker": ["A"], "method": ["x"], "ticker_source": ["y"]})
    with pytest.raises(ValueError, match="reason"):
        rules.apply_overrides(sel, pd.DataFrame([("A1", "2018Q1", "", "1", "A", "", "jw")], columns=OV), "2018Q1")


def test_shipped_overrides_file_is_valid():
    from pathlib import Path
    p = Path(rules.__file__).with_name("overrides.csv")
    ov = pd.read_csv(p, dtype=str)
    assert list(ov.columns) == OV
    rules.apply_overrides(pd.DataFrame(columns=["cusip", "cik", "ticker", "method", "ticker_source"]), ov, "2020Q1")


def test_override_of_cik_clears_the_old_name_and_ticker_only_keeps_it():
    # PR #58 review: 913017109 kept Otis's cik_name after the CIK was set to RTX's.
    sel = pd.DataFrame({"cusip": ["A1", "B2"], "cik": ["0000000001", "0000000002"], "ticker": ["AAA", "BBB"],
                        "cik_name": ["OTIS WORLDWIDE", "BEE CORP"], "method": ["exact_name", "pit_form4"],
                        "ticker_source": ["resolved", "resolved"]})
    ov = pd.DataFrame([("A1", "2018Q1", "", "0000000009", "NONE", "checked", "jw"),
                       ("B2", "2018Q1", "", "", "BEE", "ticker only", "jw")], columns=OV)
    out = rules.apply_overrides(sel, ov, "2019Q1").set_index("cusip")
    assert out.at["A1", "cik"] == "0000000009" and pd.isna(out.at["A1", "cik_name"]) and pd.isna(out.at["A1", "ticker"])
    assert out.at["B2", "cik_name"] == "BEE CORP" and out.at["B2", "ticker"] == "BEE"   # CIK untouched -> name kept


def test_ticker_cik_conflicts_flags_two_ciks_not_two_cusips_of_one_cik():
    sel = pd.DataFrame({
        "cusip":  ["G9108L108", "G9108L173", "F21107101", "N22035104", "X1"],
        "cik":    ["0001166663", "0001024725", "0001691377", "0001691377", None],
        "ticker": ["TEN", "TEN", "CSTM", "CSTM", "TEN"],
    })
    clash = rules.ticker_cik_conflicts(sel)
    assert list(clash.cusip) == ["G9108L108", "G9108L173"]          # Tsakos vs Tenneco on TEN
    assert rules.ticker_cik_conflicts(sel[sel.cusip != "G9108L173"]).empty   # same-CIK CUSIPs may share


def test_shipped_overrides_have_no_ticker_clash_between_rows():
    # Two override rows that cover the same quarter must not give one ticker to two CIKs.
    from pathlib import Path
    ov = pd.read_csv(Path(rules.__file__).with_name("overrides.csv"), dtype=str).fillna("")
    for q in v2.quarters("2017Q4", "2025Q3"):
        live = ov[(ov.quarter_from <= q) & ((ov.quarter_to == "") | (q <= ov.quarter_to))
                  & (ov.ticker != "") & (ov.ticker.str.upper() != "NONE") & (ov.cik != "")]
        assert (live.groupby("ticker").cik.nunique() <= 1).all(), q
