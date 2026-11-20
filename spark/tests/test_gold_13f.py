"""Tests for spark/jobs/gold_13f.py (CLO-54).

No Spark. These cover the arithmetic the signal rests on: which day counts as
"public by now", which CUSIP stands for an issuer, how growth is matched
across quarters, and where the 80th percentile lands. Every one of those is a
place where a quiet mistake would move stocks between the 2x2 cells and never
raise an error.
"""

from datetime import date, timedelta

import pytest

from jobs.gold_13f import (
    CATEGORY_ADR,
    CATEGORY_COMMON,
    CATEGORY_UNKNOWN,
    DEADLINE_DAYS,
    FUND_BUYING_PERCENTILE,
    MIN_PRIOR_HOLDERS,
    UNIVERSE_CONDITIONS_NOT_APPLIED,
    FundBuyingRow,
    HolderRow,
    RunStage,
    Timer,
    event_date,
    event_dates,
    format_run_log,
    fund_buying_rows,
    holder_growth,
    id_map_blob,
    id_map_volume_file,
    in_universe_lakehouse,
    is_fund_buying,
    non_common_title_regex,
    percentile_cont,
    pick_primary_cusip,
    previous_quarter,
    qualified_name,
    quarter_end,
    replace_where_quarters,
    security_in_universe,
    thresholds_by_quarter,
    title_looks_non_common,
)

# The seven quarters spec section 4 lists as rolling, over 2017Q4-2025Q3.
ROLLED_QUARTERS = {"2020Q3", "2020Q4", "2021Q1", "2021Q2", "2021Q3", "2022Q1", "2022Q2"}


def all_quarters(first: str, last: str):
    quarter = first
    while True:
        yield quarter
        if quarter == last:
            return
        year, number = int(quarter[:4]), int(quarter[-1])
        quarter = "{}Q1".format(year + 1) if number == 4 else "{}Q{}".format(year, number + 1)


# --- quarters and event dates --------------------------------------------


def test_quarter_end():
    assert quarter_end("2025Q1") == date(2025, 3, 31)
    assert quarter_end("2025Q2") == date(2025, 6, 30)
    assert quarter_end("2025Q3") == date(2025, 9, 30)
    assert quarter_end("2025Q4") == date(2025, 12, 31)


@pytest.mark.parametrize("bad", ["2025Q5", "2025", "25Q3", "", None, "2025q3"])
def test_quarter_end_rejects_anything_else(bad):
    with pytest.raises(ValueError):
        quarter_end(bad)


def test_previous_quarter_wraps_the_year():
    assert previous_quarter("2025Q1") == "2024Q4"
    assert previous_quarter("2025Q4") == "2025Q3"


def test_event_day_for_2025q3_does_not_roll():
    # spec section 4: 2025Q3 is 2025-11-14, a Friday.
    assert event_date("2025Q3") == date(2025, 11, 14)


def test_event_day_for_2025q4_rolls_over_the_weekend_and_presidents_day():
    # spec section 4: 2026-02-14 is a Saturday, 2/16 is Presidents Day, so 2/17.
    assert event_date("2025Q4") == date(2026, 2, 17)


def test_exactly_the_seven_quarters_the_spec_lists_roll():
    # The whole point of the roll is that a filing on the deadline itself is
    # public in time. Getting the set wrong shifts a quarter's holder count.
    rolled = {
        quarter
        for quarter in all_quarters("2017Q4", "2025Q3")
        if event_date(quarter) != quarter_end(quarter) + timedelta(days=DEADLINE_DAYS)
    }
    assert rolled == ROLLED_QUARTERS


def test_a_rolled_event_day_is_never_earlier_than_the_deadline():
    for quarter in all_quarters("2017Q4", "2025Q3"):
        assert event_date(quarter) >= quarter_end(quarter) + timedelta(days=DEADLINE_DAYS)


def test_event_dates_is_keyed_by_quarter_for_resolve_amendments():
    mapping = event_dates(["2025Q3", "2025Q2", "2025Q3"])
    assert mapping == {"2025Q2": date(2025, 8, 14), "2025Q3": date(2025, 11, 14)}


# --- id_map paths ---------------------------------------------------------


def test_id_map_blob_matches_the_path_the_uploader_uses():
    # ingestion/id_map/README.md: gs://$GCS_BUCKET/staged/id_map/<Q>/
    assert id_map_blob("2025Q3") == "staged/id_map/2025Q3/id_map_v1_2025Q3.csv"


def test_id_map_blob_rejects_a_non_quarter():
    with pytest.raises(ValueError):
        id_map_blob("01sep2025-30nov2025")  # a source period, not a quarter


def test_id_map_volume_file_is_one_directory_per_quarter():
    root = "/Volumes/workspace/gold/idmap"
    assert id_map_volume_file(root + "/", "2025Q3") == root + "/2025Q3/id_map_v1_2025Q3.csv"


# --- universe -------------------------------------------------------------


@pytest.mark.parametrize(
    "title",
    ["PFD SER A", "NOTE 3.5% 2030", "COM WT", "UNIT 99/12/31", "ETF", "RIGHT", "BOND"],
)
def test_title_looks_non_common_catches_the_spec_tokens(title):
    assert title_looks_non_common(title) is True


@pytest.mark.parametrize(
    "title",
    ["PREFERRED", "PREFERENCE SHS", "NOTES 3.5%", "WARRANTS", "RIGHTS", "BONDS", "UNITS", "WTS"],
)
def test_title_looks_non_common_catches_plurals_and_spelled_out_words(title):
    # A title says PREFERRED or NOTES at least as often as PREF or NOTE.
    assert title_looks_non_common(title) is True


@pytest.mark.parametrize(
    "title", ["COM", "CL A", "UNITED STATES STL", "COM PAR $0.01", "SHS", "UNITIL CORP"]
)
def test_title_looks_non_common_does_not_eat_common_stock(title):
    # UNITED and UNITIL must not match UNIT: that is why the short tokens are
    # matched exactly and only the unambiguous stems match by prefix.
    assert title_looks_non_common(title) is False


def test_a_missing_title_is_not_evidence_either_way():
    assert title_looks_non_common(None) is False
    assert title_looks_non_common("") is False


TITLES = [
    "COM", "CL A", "COM PAR $0.01", "SHS", "UNITED STATES STL", "UNITIL CORP",
    "ORD SHS", "COM NEW", "CLASS A COMMON", "COM STK", "AMERICAN DEP SHS",
    "PFD SER A", "PREFERRED", "PREFERENCE SHS", "NOTE 3.5% 2030", "NOTES",
    "BOND", "BONDS", "DEBT", "COM WT", "WTS", "WARRANT", "WARRANTS",
    "RIGHT", "RIGHTS", "UNIT 99/12/31", "UNITS", "ETF", "FUND", "FUNDS",
    "", "COM CL B", "SBI", "DEP SHS REP 1/1000 PFD",
]


def test_the_regex_and_the_python_rule_agree():
    # build_holders_df runs the title test per holding row, so it has to be a
    # Spark `rlike` rather than a Python UDF. Two implementations of one rule
    # drift; this is what stops them.
    import re

    pattern = re.compile(non_common_title_regex())
    for title in TITLES:
        assert bool(pattern.search(title.upper())) is title_looks_non_common(title), title


def test_common_is_in_the_universe():
    assert security_in_universe(CATEGORY_COMMON, "0000320193", "COM") is True


def test_adr_is_out_even_though_it_has_a_cik():
    # D1: ADR issuers' executives do not file Form 4, so every ADR would land
    # in "no insider selling" and the cell would mean nothing.
    assert security_in_universe(CATEGORY_ADR, "0000320193", "COM") is False


def test_unknown_with_a_cik_and_a_plain_title_is_kept():
    # Mostly companies that delisted later; dropping them is survivorship bias.
    assert security_in_universe(CATEGORY_UNKNOWN, "0000320193", "COM") is True


def test_unknown_without_a_cik_is_out():
    assert security_in_universe(CATEGORY_UNKNOWN, None, "COM") is False
    assert security_in_universe(CATEGORY_UNKNOWN, "", "COM") is False


def test_unknown_that_looks_like_preferred_is_out():
    assert security_in_universe(CATEGORY_UNKNOWN, "0000320193", "PFD SER B") is False


@pytest.mark.parametrize("category", ["debt", "etf_fund", "preferred", "warrant_right", "", None])
def test_every_other_category_is_out(category):
    assert security_in_universe(category, "0000320193", "COM") is False


def test_category_matching_is_case_insensitive():
    assert security_in_universe("COMMON", "0000320193", "COM") is True


def test_in_universe_needs_ten_holders_last_quarter():
    args = (CATEGORY_COMMON, "0000320193", "COM", True)
    assert in_universe_lakehouse(*args, MIN_PRIOR_HOLDERS) is True
    assert in_universe_lakehouse(*args, MIN_PRIOR_HOLDERS - 1) is False
    assert in_universe_lakehouse(*args, None) is False  # no previous quarter


def test_in_universe_needs_a_good_check_digit():
    assert in_universe_lakehouse(CATEGORY_COMMON, "0000320193", "COM", False, 50) is False


def test_the_two_conditions_the_lakehouse_cannot_apply_are_named():
    # The doc, the notebook and the Linear comment all quote this list; if it
    # ever shrinks, someone has wired up Form 4 or prices and the column name
    # (is_fund_buying_lakehouse) should change with it.
    assert len(UNIVERSE_CONDITIONS_NOT_APPLIED) == 2
    assert any("Form 3/4/5" in item for item in UNIVERSE_CONDITIONS_NOT_APPLIED)
    assert any("price" in item for item in UNIVERSE_CONDITIONS_NOT_APPLIED)


# --- growth ---------------------------------------------------------------


def test_growth_is_a_decimal_not_a_percentage():
    assert holder_growth(115, 100) == pytest.approx(0.15)


def test_growth_is_none_without_a_previous_quarter():
    assert holder_growth(115, None) is None


def test_growth_is_none_rather_than_infinite_when_last_quarter_was_zero():
    assert holder_growth(5, 0) is None


def test_growth_can_be_negative():
    assert holder_growth(80, 100) == pytest.approx(-0.2)


# --- percentile -----------------------------------------------------------


def test_percentile_cont_interpolates_like_snowflake():
    # PERCENTILE_CONT(0.8) over 1..5: position 3.2 -> 4 + 0.2*(5-4) = 4.2
    assert percentile_cont([1, 2, 3, 4, 5], 0.8) == pytest.approx(4.2)
    assert percentile_cont([0, 10], 0.5) == pytest.approx(5.0)
    assert percentile_cont([1, 2, 3, 4, 5], 0.0) == pytest.approx(1.0)
    assert percentile_cont([1, 2, 3, 4, 5], 1.0) == pytest.approx(5.0)


def test_percentile_cont_ignores_order_and_nones():
    assert percentile_cont([5, None, 1, 3, None, 2, 4], 0.8) == pytest.approx(4.2)


def test_percentile_cont_of_one_value_is_that_value():
    assert percentile_cont([7.0], 0.8) == pytest.approx(7.0)


def test_percentile_cont_of_nothing_is_none():
    assert percentile_cont([], 0.8) is None
    assert percentile_cont([None, None], 0.8) is None


@pytest.mark.parametrize("q", [-0.1, 1.1])
def test_percentile_cont_rejects_a_q_outside_zero_one(q):
    with pytest.raises(ValueError):
        percentile_cont([1, 2, 3], q)


def test_fund_buying_is_strictly_greater_than_the_threshold():
    # Holder counts are integers, so growth ties in big groups. >= would sweep
    # a whole tie group across the line at once.
    assert is_fund_buying(0.21, 0.20) is True
    assert is_fund_buying(0.20, 0.20) is False
    assert is_fund_buying(0.19, 0.20) is False


def test_fund_buying_is_false_when_either_side_is_missing():
    assert is_fund_buying(None, 0.2) is False
    assert is_fund_buying(0.9, None) is False


def test_the_threshold_is_the_eightieth_percentile():
    assert FUND_BUYING_PERCENTILE == 0.80


# --- primary CUSIP and the quarter-on-quarter match ----------------------


def holder(quarter, cusip, holders, cik="0000320193", **kw):
    kw.setdefault("category", CATEGORY_COMMON)
    kw.setdefault("title_of_class", "COM")
    kw.setdefault("ticker", "AAPL")
    return HolderRow(quarter=quarter, cusip=cusip, holders=holders, cik=cik, **kw)


def test_primary_cusip_is_the_one_most_funds_hold():
    rows = [holder("2025Q3", "02079K305", 300), holder("2025Q3", "02079K107", 900)]
    assert pick_primary_cusip(rows).cusip == "02079K107"


def test_primary_cusip_breaks_ties_on_the_cusip_so_two_runs_agree():
    rows = [holder("2025Q3", "BBBBBBBB1", 100), holder("2025Q3", "AAAAAAAA1", 100)]
    assert pick_primary_cusip(rows).cusip == "AAAAAAAA1"


def test_primary_cusip_of_nothing_is_none():
    assert pick_primary_cusip([]) is None


def test_quarters_are_matched_by_issuer_not_by_cusip():
    # The reverse-split case spec 3.2 warns about: the company kept its CIK but
    # got a new CUSIP. Matching on CUSIP would read as -100% and misfile it as
    # "funds did not buy".
    rows = fund_buying_rows(
        {
            "2025Q2": [holder("2025Q2", "OLDCUSIP1", 100, cik="0000111111")],
            "2025Q3": [holder("2025Q3", "NEWCUSIP2", 110, cik="0000111111")],
        }
    )
    q3 = next(row for row in rows if row.quarter == "2025Q3")
    assert q3.holders_prev == 100
    assert q3.holder_growth == pytest.approx(0.10)
    assert q3.cusip == "NEWCUSIP2"  # this quarter's own primary


def test_each_quarter_uses_its_own_primary_cusip():
    rows = fund_buying_rows(
        {
            "2025Q2": [
                holder("2025Q2", "AAAAAAAA1", 50, cik="0000111111"),
                holder("2025Q2", "BBBBBBBB2", 80, cik="0000111111"),
            ],
            "2025Q3": [
                holder("2025Q3", "AAAAAAAA1", 95, cik="0000111111"),
                holder("2025Q3", "BBBBBBBB2", 60, cik="0000111111"),
            ],
        }
    )
    by_quarter = {row.quarter: row for row in rows}
    assert by_quarter["2025Q2"].cusip == "BBBBBBBB2" and by_quarter["2025Q2"].holders == 80
    assert by_quarter["2025Q3"].cusip == "AAAAAAAA1" and by_quarter["2025Q3"].holders == 95
    assert by_quarter["2025Q3"].holders_prev == 80


def test_the_first_quarter_has_no_previous_and_no_growth():
    rows = fund_buying_rows({"2025Q3": [holder("2025Q3", "AAAAAAAA1", 42)]})
    assert rows[0].holders_prev is None
    assert rows[0].holder_growth is None
    assert rows[0].in_universe_lakehouse is False  # D2 needs a previous quarter


def test_a_holding_with_no_issuer_cik_is_dropped_from_the_issuer_table():
    # It stays in the per-CUSIP table; it just cannot take part in a per-issuer
    # growth rate, because there is nothing to match the quarters on.
    rows = fund_buying_rows({"2025Q3": [holder("2025Q3", "AAAAAAAA1", 42, cik=None)]})
    assert rows == []


def test_rows_come_back_in_a_stable_order():
    rows = fund_buying_rows(
        {
            "2025Q3": [holder("2025Q3", "AAAAAAAA1", 1, cik="0000000002")],
            "2025Q2": [holder("2025Q2", "AAAAAAAA1", 1, cik="0000000001")],
        }
    )
    assert [(row.quarter, row.cik) for row in rows] == [
        ("2025Q2", "0000000001"),
        ("2025Q3", "0000000002"),
    ]


# --- thresholds -----------------------------------------------------------


def buying(quarter, cik, growth, in_universe=True):
    return FundBuyingRow(
        quarter=quarter,
        cik=cik,
        cusip="AAAAAAAA1",
        ticker="X",
        holders=100,
        holders_prev=100,
        holder_growth=growth,
        in_universe_lakehouse=in_universe,
    )


def test_the_threshold_is_computed_per_quarter():
    rows = [buying("2025Q2", str(i), float(i)) for i in range(1, 6)]
    rows += [buying("2025Q3", str(i), float(i) * 10) for i in range(1, 6)]
    thresholds = thresholds_by_quarter(rows)
    assert thresholds["2025Q2"] == pytest.approx(4.2)
    assert thresholds["2025Q3"] == pytest.approx(42.0)


def test_rows_outside_the_universe_do_not_move_the_threshold():
    ranked = [buying("2025Q3", str(i), float(i)) for i in range(1, 6)]
    noise = [buying("2025Q3", "x{}".format(i), 1000.0, in_universe=False) for i in range(20)]
    assert thresholds_by_quarter(ranked + noise)["2025Q3"] == pytest.approx(4.2)


def test_a_quarter_with_no_growth_values_has_no_threshold():
    assert thresholds_by_quarter([buying("2025Q3", "1", None)]) == {}


# --- table layout ---------------------------------------------------------


def test_qualified_name():
    assert qualified_name("workspace", "gold", "thirteenf_fund_buying") == (
        "workspace.gold.thirteenf_fund_buying"
    )


def test_replace_where_lists_the_quarters_rebuilt():
    assert replace_where_quarters(["2025Q3", "2025Q2"]) == "quarter IN ('2025Q2', '2025Q3')"


def test_replace_where_deduplicates():
    assert replace_where_quarters(["2025Q3", "2025Q3"]) == "quarter IN ('2025Q3')"


@pytest.mark.parametrize("bad", [["2025Q3'; DROP TABLE x --"], ["01sep2025-30nov2025"], [""]])
def test_replace_where_rejects_anything_that_is_not_a_quarter(bad):
    with pytest.raises(ValueError):
        replace_where_quarters(bad)


def test_replace_where_rejects_an_empty_list():
    # An empty IN () would replace nothing and silently leave the table stale.
    with pytest.raises(ValueError):
        replace_where_quarters([])


# --- the run log ----------------------------------------------------------


def test_format_run_log_shows_seconds_rows_and_a_total():
    report = format_run_log(
        [
            RunStage(name="read silver", seconds=12.34, rows=1_234_567, note="broadcast"),
            RunStage(name="write gold", seconds=5.0, rows=9_876),
        ]
    )
    assert "12.3" in report and "1,234,567" in report
    assert "broadcast" in report
    assert "total 17.3s over 2 stage(s)" in report


def test_format_run_log_handles_nothing_measured():
    assert format_run_log([]) == "0 stage(s)"


def test_timer_records_a_stage_with_its_row_count():
    timer = Timer()
    with timer("read silver", note="per quarter") as stage:
        stage.rows = 42
    assert len(timer.stages) == 1
    assert timer.stages[0].name == "read silver"
    assert timer.stages[0].rows == 42
    assert timer.stages[0].note == "per quarter"
    assert timer.stages[0].seconds >= 0.0
    assert "read silver" in timer.report()
