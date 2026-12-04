"""Tests for spark/jobs/silver_13f.py (CLO-53).

No Spark and no cluster: every rule the Silver layer applies is a plain Python
function, and these cover each of the four the issue asks for --

* the VALUE unit break on both sides of 2023-01-03 (by filing date);
* the three amendment cases (RESTATEMENT, NEW HOLDINGS, orphan NEW HOLDINGS),
  which have to match snowflake/05_mart.sql section 5 exactly;
* CUSIP cleaning, including the formats that actually turn up dirty;
* SH vs PRN and put / call.

What Spark does with them (the reads, the two broadcast joins, the Delta write)
only runs on Databricks and is not covered here.
"""

import glob
import os
from datetime import date

import pytest

from ingestion.id_map.sources import cusip_check_digit_ok as id_map_check_digit_ok
from jobs.bronze_13f import bronze_table_name as bronze_module_table_name
from jobs import silver_13f
from jobs.silver_13f import (
    AMOUNT_TYPE_PRINCIPAL,
    AMOUNT_TYPE_SHARES,
    CUSIP_SIDE_FIELDS,
    FILING_COLUMNS,
    FILING_SIDE_FIELDS,
    HOLDING_COLUMNS,
    INFOTABLE_FIELDS,
    INFOTABLE_RENAMES,
    NEW_HOLDINGS,
    RESTATEMENT,
    ROLE_ADDITIVE,
    ROLE_BASE,
    ROLE_EXCLUDED,
    ROLE_NOT_HOLDINGS_REPORT,
    ROLE_NOT_YET_VISIBLE,
    ROLE_SUPERSEDED,
    VALUE_UNIT_DOLLARS,
    VALUE_UNIT_SWITCH_DATE,
    VALUE_UNIT_THOUSANDS,
    RowCheck,
    bronze_name,
    bronze_table_name,
    cache_if_supported,
    check_rows,
    cusip_as_filed,
    cusip_check_digit_ok,
    cusip_fixed_leading_zero,
    cusip_format_ok,
    cusip_lookup,
    cusip_rows,
    filing_from_bronze,
    filing_rows,
    format_rows,
    infotable_name_clashes,
    is_amendment_filing,
    is_option,
    is_stock_holding,
    mismatches,
    normalize_amount_type,
    normalize_cik,
    normalize_cusip,
    normalize_put_call,
    parse_sec_date,
    principal_of,
    quarters_for_periods,
    SPARK_RULE_PAIRS,
    quarter_label,
    replace_where_quarters,
    resolve_amendments,
    shares_of,
    summarize_filings,
    value_multiplier,
    value_to_usd,
    value_unit_as_filed,
)

APPLE = "037833100"        # check digit 0 is right
APPLE_STRIPPED = "37833100"  # what Excel does to it

Q3_END = "30-SEP-2025"


def filing(
    accession,
    cik="0001234567",
    filed="14-NOV-2025",
    period=Q3_END,
    submission_type="13F-HR",
    report_type="13F HOLDINGS REPORT",
    isamendment=None,
    amendment_type=None,
    **extra
):
    return filing_from_bronze(
        accession=accession,
        cik=cik,
        filing_date=filed,
        period_of_report=period,
        submission_type=submission_type,
        report_type=report_type,
        isamendment=isamendment,
        amendment_type=amendment_type,
        **extra
    )


def original(accession, filed="14-NOV-2025", **extra):
    return filing(accession, filed=filed, **extra)


def restatement(accession, filed="20-NOV-2025", **extra):
    return filing(
        accession,
        filed=filed,
        submission_type="13F-HR/A",
        isamendment="Y",
        amendment_type="RESTATEMENT",
        **extra
    )


def new_holdings(accession, filed="20-NOV-2025", **extra):
    return filing(
        accession,
        filed=filed,
        submission_type="13F-HR/A",
        isamendment="Y",
        amendment_type="NEW HOLDINGS",
        **extra
    )


def roles(resolutions):
    return {accession: resolution.role for accession, resolution in resolutions.items()}


# --- Dates, CIK, quarter --------------------------------------------------


def test_sec_dates_are_read_in_the_dd_mon_yyyy_form_the_data_sets_use():
    assert parse_sec_date("30-SEP-2025") == date(2025, 9, 30)
    assert parse_sec_date(" 03-jan-2023 ") == date(2023, 1, 3)
    assert parse_sec_date("2025-09-30") is None   # not the SEC spelling: missing, not guessed
    assert parse_sec_date("") is None
    assert parse_sec_date(None) is None


def test_quarter_label_matches_dim_dates_spelling():
    assert quarter_label(date(2025, 9, 30)) == "2025Q3"
    assert quarter_label(date(2025, 1, 1)) == "2025Q1"
    assert quarter_label(date(2025, 12, 31)) == "2025Q4"
    assert quarter_label(None) is None


def test_cik_is_zero_padded_to_ten():
    assert normalize_cik("320193") == "0000320193"
    assert normalize_cik(" 0000320193 ") == "0000320193"
    assert normalize_cik(320193) == "0000320193"
    assert normalize_cik("") is None


# --- Rule 1: the VALUE unit break ----------------------------------------


def test_the_unit_break_is_2023_01_03_and_the_day_itself_is_already_dollars():
    assert VALUE_UNIT_SWITCH_DATE == date(2023, 1, 3)
    assert value_multiplier(date(2023, 1, 2)) == 1000
    assert value_multiplier(date(2023, 1, 3)) == 1
    assert value_unit_as_filed(date(2023, 1, 2)) == VALUE_UNIT_THOUSANDS
    assert value_unit_as_filed(date(2023, 1, 3)) == VALUE_UNIT_DOLLARS


def test_value_usd_converts_only_what_was_filed_in_thousands():
    assert value_to_usd("1234", date(2022, 12, 31)) == 1_234_000
    assert value_to_usd("1234", date(2023, 2, 14)) == 1234
    assert value_to_usd("0", date(2022, 1, 1)) == 0
    assert value_to_usd("", date(2022, 1, 1)) is None
    assert value_to_usd(None, date(2022, 1, 1)) is None


def test_an_unreadable_filing_date_is_never_multiplied_by_a_thousand():
    assert value_multiplier(None) == 1
    assert value_to_usd("1234", None) == 1234


def test_one_quarter_end_can_hold_both_units_because_the_break_is_by_filing_date():
    """CLO-76 section 2: a late filing for an old quarter already uses dollars."""
    on_time = filing("0000000001-22-000001", filed="14-NOV-2022", period="30-SEP-2022")
    late = filing("0000000001-23-000001", filed="20-MAR-2023", period="30-SEP-2022")
    assert on_time.quarter == late.quarter == "2022Q3"
    assert value_to_usd("100", on_time.filing_date) == 100_000
    assert value_to_usd("100", late.filing_date) == 100


def test_2022q4_is_the_first_quarter_whose_on_time_filings_are_all_in_dollars():
    """Its deadline is 2023-02-14, after the break; 2022Q3's is 2022-11-14, before it."""
    q4_on_time = filing("0000000001-23-000002", filed="14-FEB-2023", period="31-DEC-2022")
    q3_on_time = filing("0000000001-22-000002", filed="14-NOV-2022", period="30-SEP-2022")
    assert value_unit_as_filed(q4_on_time.filing_date) == VALUE_UNIT_DOLLARS
    assert value_unit_as_filed(q3_on_time.filing_date) == VALUE_UNIT_THOUSANDS


# --- Rule 3: CUSIP --------------------------------------------------------


def test_cusip_is_upper_case_nine_characters():
    assert normalize_cusip(" 037833100 ") == APPLE
    assert normalize_cusip("88160r101") == "88160R101"
    assert normalize_cusip("037833 100") == APPLE       # inner spaces are not part of a CUSIP
    assert normalize_cusip("\t037833\n100 ") == APPLE


def test_a_zero_excel_ate_is_put_back_only_when_the_check_digit_agrees():
    assert normalize_cusip(APPLE_STRIPPED) == APPLE
    assert cusip_fixed_leading_zero(APPLE_STRIPPED) is True
    # Eight digits whose check digit does not work with a leading zero: left alone,
    # so it shows up as a bad CUSIP instead of becoming a different security.
    assert normalize_cusip("12345678") == "12345678"
    assert cusip_fixed_leading_zero("12345678") is False
    assert cusip_fixed_leading_zero(APPLE) is False


def test_dirty_cusips_stay_visible_as_dirty():
    assert normalize_cusip("") is None
    assert normalize_cusip("   ") is None
    assert normalize_cusip(None) is None
    assert cusip_format_ok(normalize_cusip("037833-100")) is False   # hyphen is not a CUSIP character
    assert cusip_format_ok(normalize_cusip("0378331000")) is False   # ten characters
    assert cusip_format_ok(normalize_cusip("N/A")) is False
    assert cusip_format_ok(APPLE) is True


def test_cusip_as_filed_is_what_the_warehouse_keeps():
    """snowflake/02_staging.sql does UPPER(TRIM()) and no more; Silver keeps that column
    as well so CLO-67 can reconcile the two on equal terms."""
    assert cusip_as_filed(" 37833100 ") == APPLE_STRIPPED
    assert normalize_cusip(" 37833100 ") == APPLE
    assert cusip_as_filed("88160r101") == "88160R101"


def test_check_digit_agrees_with_the_id_map_implementation():
    """Same routine as ingestion/id_map/sources.py (CLO-49); this module cannot import
    it on Databricks, so the duplicate is pinned here instead."""
    values = [
        APPLE, "88160R101", "037833101", APPLE_STRIPPED, "", "N/A", "0378331000",
        "912828U40", "G0450A105", "BAD*@#123", "46625H100", "46625H101",
    ]
    for value in values:
        assert cusip_check_digit_ok(value) == id_map_check_digit_ok(value), value


def test_cusip_lookup_cleans_each_distinct_value_once():
    rows = cusip_lookup([" 037833100", "037833100 ", "88160r101", APPLE_STRIPPED, None, ""])
    by_key = {row.cusip_as_filed: row for row in rows}
    assert len(rows) == 4                       # the two Apple spellings collapse, None and '' too
    assert by_key[APPLE].cusip == APPLE
    assert by_key[APPLE].cusip_check_digit_ok is True
    assert by_key[APPLE_STRIPPED].cusip == APPLE
    assert by_key[APPLE_STRIPPED].cusip_fixed_leading_zero is True
    assert by_key[None].cusip is None
    assert by_key["88160R101"].cusip_format_ok is True


def test_cusip_rows_are_ready_for_create_dataframe():
    row = {row["cusip_as_filed"]: row for row in cusip_rows([APPLE_STRIPPED])}[APPLE_STRIPPED]
    assert row == {
        "cusip_as_filed": APPLE_STRIPPED,
        "cusip": APPLE,
        "cusip_fixed_leading_zero": True,
        "cusip_format_ok": True,
        "cusip_check_digit_ok": True,
    }


# --- Rule 4: SH / PRN and put / call --------------------------------------


def test_shares_and_principal_are_split_by_amount_type():
    assert shares_of("1000", AMOUNT_TYPE_SHARES) == 1000
    assert shares_of("1000", AMOUNT_TYPE_PRINCIPAL) is None
    assert principal_of("1000", AMOUNT_TYPE_PRINCIPAL) == 1000
    assert principal_of("1000", AMOUNT_TYPE_SHARES) is None
    assert shares_of("", AMOUNT_TYPE_SHARES) is None


def test_amount_type_and_put_call_are_upper_cased_and_blanks_become_none():
    assert normalize_amount_type(" sh ") == "SH"
    assert normalize_amount_type("prn") == "PRN"
    assert normalize_amount_type("") is None
    assert normalize_put_call("Put") == "PUT"
    assert normalize_put_call("call") == "CALL"
    assert normalize_put_call("") is None       # Bronze's '' is the warehouse's NULL
    assert normalize_put_call(None) is None


def test_a_stock_holding_is_sh_without_a_put_or_a_call():
    assert is_stock_holding("SH", None) is True
    assert is_stock_holding("SH", "CALL") is False
    assert is_stock_holding("SH", "PUT") is False
    assert is_stock_holding("PRN", None) is False
    assert is_stock_holding(None, None) is False
    # Positive test on SH, like 05_mart.sql: an amount type SEC has not used yet
    # is not quietly counted as stock.
    assert is_stock_holding("SHARES", None) is False
    assert is_option("CALL") is True
    assert is_option(None) is False


# --- Rule 2: amendments ---------------------------------------------------


def test_an_amendment_is_the_submission_type_or_the_cover_page_box():
    assert is_amendment_filing("13F-HR/A", None) is True
    assert is_amendment_filing("13F-HR", "Y") is True      # 41 such filings in all 54 files (CLO-76)
    assert is_amendment_filing("13F-HR", "N") is False
    assert is_amendment_filing("13F-HR", "") is False
    assert is_amendment_filing("13F-HR", None) is False
    assert is_amendment_filing("13f-hr/a", None) is True


def test_an_original_on_its_own_is_the_base():
    resolution = resolve_amendments([original("0000000001-25-000001")])
    one = resolution["0000000001-25-000001"]
    assert one.role == ROLE_BASE
    assert one.is_effective is True
    assert one.base_is_restatement is False
    assert one.holding_is_amendment is False
    assert one.is_orphan_base is False


def test_new_holdings_filed_after_the_base_is_added_to_it():
    base = original("0000000001-25-000001", filed="14-NOV-2025")
    extra = new_holdings("0000000001-25-000002", filed="20-NOV-2025")
    resolved = resolve_amendments([base, extra])
    assert roles(resolved) == {
        "0000000001-25-000001": ROLE_BASE,
        "0000000001-25-000002": ROLE_ADDITIVE,
    }
    assert resolved["0000000001-25-000002"].base_accession == "0000000001-25-000001"
    assert resolved["0000000001-25-000001"].holding_is_amendment is True


def test_a_restatement_replaces_the_original():
    resolved = resolve_amendments([
        original("0000000001-25-000001", filed="14-NOV-2025"),
        restatement("0000000001-25-000002", filed="20-NOV-2025"),
    ])
    assert roles(resolved) == {
        "0000000001-25-000001": ROLE_SUPERSEDED,
        "0000000001-25-000002": ROLE_BASE,
    }
    assert resolved["0000000001-25-000002"].base_is_restatement is True
    assert resolved["0000000001-25-000002"].holding_is_amendment is True


def test_the_latest_restatement_wins_even_over_a_later_original():
    """05_mart.sql orders by is_amend DESC first: a restatement beats any original."""
    resolved = resolve_amendments([
        restatement("0000000001-25-000001", filed="20-NOV-2025"),
        restatement("0000000001-25-000002", filed="25-NOV-2025"),
        original("0000000001-25-000003", filed="30-NOV-2025"),
    ])
    assert roles(resolved)["0000000001-25-000002"] == ROLE_BASE
    assert roles(resolved)["0000000001-25-000003"] == ROLE_SUPERSEDED


def test_new_holdings_filed_before_the_restatement_is_not_added_again():
    """spec 3.2, 11/12: the restatement re-files the whole report, so an earlier
    addition is already inside it and merging it again double counts."""
    resolved = resolve_amendments([
        original("0000000001-25-000001", filed="14-NOV-2025"),
        new_holdings("0000000001-25-000002", filed="18-NOV-2025"),
        restatement("0000000001-25-000003", filed="20-NOV-2025"),
        new_holdings("0000000001-25-000004", filed="25-NOV-2025"),
    ])
    assert roles(resolved) == {
        "0000000001-25-000001": ROLE_SUPERSEDED,
        "0000000001-25-000002": ROLE_SUPERSEDED,
        "0000000001-25-000003": ROLE_BASE,
        "0000000001-25-000004": ROLE_ADDITIVE,
    }


def test_same_day_filings_are_ordered_by_accession_number():
    """FILING_DATE has day granularity, and 19 of the 24 filer-quarters this rule
    touches are same-day (CLO-76), so this tie-break decides most of the cases."""
    resolved = resolve_amendments([
        restatement("0000000001-25-000003", filed="20-NOV-2025"),
        new_holdings("0000000001-25-000002", filed="20-NOV-2025"),   # smaller: filed earlier
        new_holdings("0000000001-25-000004", filed="20-NOV-2025"),   # larger: filed later
    ])
    assert roles(resolved) == {
        "0000000001-25-000003": ROLE_BASE,
        "0000000001-25-000002": ROLE_SUPERSEDED,
        "0000000001-25-000004": ROLE_ADDITIVE,
    }


def test_only_new_holdings_and_nothing_else_makes_the_earliest_one_the_base():
    """The orphan case: 2 funds, 16 fund-quarters in all history (CLO-76). They are
    originals with the wrong box ticked, and the base is recorded as not an amendment."""
    resolved = resolve_amendments([
        new_holdings("0000000001-25-000002", filed="20-NOV-2025"),
        new_holdings("0000000001-25-000001", filed="14-NOV-2025"),
    ])
    assert roles(resolved) == {
        "0000000001-25-000001": ROLE_BASE,
        "0000000001-25-000002": ROLE_ADDITIVE,
    }
    base = resolved["0000000001-25-000001"]
    assert base.is_orphan_base is True
    assert base.base_is_restatement is False
    assert base.is_effective is True


def test_a_lone_orphan_new_holdings_is_counted_once_not_twice():
    resolved = resolve_amendments([new_holdings("0000000001-25-000001")])
    assert roles(resolved) == {"0000000001-25-000001": ROLE_BASE}
    only = resolved["0000000001-25-000001"]
    assert only.is_orphan_base is True
    # is_amendment on the fact row: FALSE for an orphan base with nothing added.
    assert only.holding_is_amendment is False


def test_an_amendment_with_a_blank_or_unknown_type_is_neither_base_nor_addition():
    resolved = resolve_amendments([
        original("0000000001-25-000001"),
        filing(
            "0000000001-25-000002",
            filed="20-NOV-2025",
            submission_type="13F-HR/A",
            isamendment="Y",
            amendment_type="",
        ),
        filing(
            "0000000001-25-000003",
            filed="21-NOV-2025",
            submission_type="13F-HR/A",
            isamendment="Y",
            amendment_type="SOMETHING ELSE",
        ),
    ])
    assert roles(resolved) == {
        "0000000001-25-000001": ROLE_BASE,
        "0000000001-25-000002": ROLE_EXCLUDED,
        "0000000001-25-000003": ROLE_EXCLUDED,
    }


def test_a_fund_quarter_with_only_unknown_amendments_has_no_base():
    resolved = resolve_amendments([
        filing(
            "0000000001-25-000002",
            submission_type="13F-HR/A",
            isamendment="Y",
            amendment_type=None,
        )
    ])
    assert roles(resolved) == {"0000000001-25-000002": ROLE_EXCLUDED}
    assert resolved["0000000001-25-000002"].is_effective is False


def test_notices_and_other_report_types_are_not_holdings_reports():
    resolved = resolve_amendments([
        filing("0000000001-25-000001", submission_type="13F-NT", report_type="13F NOTICE"),
        filing("0000000001-25-000002", report_type="13F NOTICE"),
        filing("0000000001-25-000003", report_type=None),
        filing("0000000001-25-000004", report_type="13F COMBINATION REPORT"),
    ])
    assert roles(resolved) == {
        "0000000001-25-000001": ROLE_NOT_HOLDINGS_REPORT,
        "0000000001-25-000002": ROLE_NOT_HOLDINGS_REPORT,
        "0000000001-25-000003": ROLE_NOT_HOLDINGS_REPORT,
        "0000000001-25-000004": ROLE_BASE,   # combination reports hold holdings
    }


def test_each_fund_and_each_quarter_is_resolved_on_its_own():
    resolved = resolve_amendments([
        original("0000000001-25-000001", cik="0000000001"),
        original("0000000002-25-000001", cik="0000000002"),
        original("0000000001-25-000009", cik="0000000001", filed="14-AUG-2025", period="30-JUN-2025"),
    ])
    assert set(roles(resolved).values()) == {ROLE_BASE}


def test_as_of_hides_filings_that_were_not_public_yet():
    """Gold (CLO-54) calls this again with the event date; Silver itself writes the
    table with as_of=None. Without the cutoff the late restatement would win."""
    filings = [
        original("0000000001-25-000001", filed="14-NOV-2025"),
        restatement("0000000001-25-000002", filed="25-DEC-2025"),
    ]
    assert roles(resolve_amendments(filings))["0000000001-25-000002"] == ROLE_BASE

    as_of = resolve_amendments(filings, as_of=date(2025, 11, 14))
    assert roles(as_of) == {
        "0000000001-25-000001": ROLE_BASE,
        "0000000001-25-000002": ROLE_NOT_YET_VISIBLE,
    }


def test_as_of_can_be_given_per_quarter():
    filings = [
        original("0000000001-25-000001", filed="14-NOV-2025", period="30-SEP-2025"),
        original("0000000001-25-000002", filed="14-AUG-2025", period="30-JUN-2025"),
    ]
    resolved = resolve_amendments(
        filings, as_of={"2025Q3": date(2025, 11, 14), "2025Q2": date(2025, 8, 1)}
    )
    assert roles(resolved) == {
        "0000000001-25-000001": ROLE_BASE,
        "0000000001-25-000002": ROLE_NOT_YET_VISIBLE,
    }


# --- The rows the notebook writes ----------------------------------------


def test_filing_rows_have_exactly_the_documented_columns():
    filings = [original("0000000001-25-000001", source_period="01sep2025-30nov2025")]
    rows = filing_rows(filings, resolve_amendments(filings))
    assert len(rows) == 1
    assert tuple(rows[0]) == FILING_COLUMNS
    row = rows[0]
    assert row["fund_cik"] == "0001234567"
    assert row["quarter"] == "2025Q3"
    assert row["period_of_report"] == date(2025, 9, 30)
    assert row["value_multiplier"] == 1
    assert row["value_unit_as_filed"] == VALUE_UNIT_DOLLARS
    assert row["resolved_role"] == ROLE_BASE
    assert row["is_effective"] is True
    assert row["_source_period"] == "01sep2025-30nov2025"


def test_filing_rows_carry_the_old_unit_for_an_old_filing():
    filings = [original("0000000001-19-000001", filed="14-AUG-2019", period="30-JUN-2019")]
    row = filing_rows(filings, resolve_amendments(filings))[0]
    assert row["quarter"] == "2019Q2"
    assert row["value_multiplier"] == 1000
    assert row["value_unit_as_filed"] == VALUE_UNIT_THOUSANDS


def test_holding_columns_list_the_four_rules_output():
    for column in (
        "value_usd", "cusip", "shares", "principal_usd", "put_call",
        "is_option", "is_stock_holding", "is_effective",
    ):
        assert column in HOLDING_COLUMNS
    assert len(set(HOLDING_COLUMNS)) == len(HOLDING_COLUMNS)


def test_summarize_filings_counts_each_amendment_case_per_quarter():
    filings = [
        original("0000000001-25-000001"),
        new_holdings("0000000001-25-000002", filed="20-NOV-2025"),
        original("0000000002-25-000001", cik="0000000002"),
        new_holdings("0000000003-25-000001", cik="0000000003"),      # orphan base
        filing("0000000004-25-000001", cik="0000000004", submission_type="13F-NT",
               report_type="13F NOTICE"),
    ]
    rows = filing_rows(filings, resolve_amendments(filings))
    summary = summarize_filings(rows)
    assert len(summary) == 1
    assert summary[0]["quarter"] == "2025Q3"
    assert summary[0]["filings"] == 5
    assert summary[0]["holdings_reports"] == 4
    assert summary[0]["effective"] == 4
    assert summary[0]["additive"] == 1
    assert summary[0]["orphan_bases"] == 1


# --- Table names and the Delta predicate ----------------------------------


def test_bronze_names_agree_with_the_bronze_module():
    """Silver reads what CLO-52 wrote; spelling it twice is only safe if the two agree."""
    for table in ("SUBMISSION", "COVERPAGE", "INFOTABLE"):
        assert bronze_table_name(table) == bronze_module_table_name(table)
    assert bronze_name("workspace", "bronze", "INFOTABLE") == "workspace.bronze.thirteenf_infotable"


def test_replace_where_only_accepts_quarter_labels():
    assert replace_where_quarters(["2025Q3"]) == "quarter IN ('2025Q3')"
    assert replace_where_quarters(["2025Q3", "2025Q2", "2025Q3"]) == "quarter IN ('2025Q2', '2025Q3')"
    with pytest.raises(ValueError):
        replace_where_quarters([])
    with pytest.raises(ValueError):
        replace_where_quarters(["01sep2025-30nov2025"])   # a source period is not a quarter
    with pytest.raises(ValueError):
        replace_where_quarters(["2025Q3'); DROP TABLE"])


# --- The row-count check --------------------------------------------------


def test_silver_keeps_every_bronze_row():
    checks = check_rows([("thirteenf_holding", 1_301_988, 1_301_988), ("thirteenf_filing", 5_641, 5_640)])
    assert [check.status for check in checks] == ["MATCH", "DIFF"]
    assert mismatches(checks)[0].what == "thirteenf_filing"
    assert mismatches(checks)[0].diff == -1


def test_format_rows_reports_both_statuses():
    report = format_rows([RowCheck("thirteenf_holding", 1_301_988, 1_301_987)])
    assert "1,301,988" in report and "-1" in report and "DIFF" in report
    assert "1 table(s), 0 MATCH, 1 DIFF" in report
    assert format_rows([]) == "0 table(s) built"


# --- What the joins would make ambiguous ----------------------------------


def test_nothing_a_join_adds_shares_a_name_with_bronze_infotable():
    """Spark folds case, so Bronze's CUSIP and the lookup's cusip are one name.

    Every reference to either is then ambiguous and the whole write fails
    (Tianrun's review of PR #51, 11/21). The rename in INFOTABLE_RENAMES is
    what keeps them apart; this is the test that notices the next time a
    column is added to one of the two join sides.
    """
    assert infotable_name_clashes() == []


def test_the_clash_check_would_have_caught_the_cusip_collision(monkeypatch):
    monkeypatch.setattr(silver_13f, "INFOTABLE_RENAMES", {})
    assert infotable_name_clashes() == ["cusip"]


# --- the same check, against the frame Spark will really see -------------
#
# INFOTABLE_FIELDS is written by hand, so on its own it cannot notice a name
# Bronze adds or the SEC starts sending. build_holding_df passes the renamed
# DataFrame's own columns instead (Tianrun's review of PR #51, 11/27).


def test_bronzes_own_load_columns_do_not_collide_with_either_join_side():
    # The real list build_holding_df sees: the SEC's fields plus what
    # bronze_13f.py stamps on every row.
    from jobs.bronze_13f import LOAD_COLUMNS

    renamed = [INFOTABLE_RENAMES.get(name, name) for name in INFOTABLE_FIELDS]
    assert infotable_name_clashes(list(renamed) + list(LOAD_COLUMNS)) == []


def test_a_column_bronze_grew_on_its_own_is_caught():
    # Nobody edits INFOTABLE_FIELDS when this happens, which is the point: the
    # SEC adds QUARTER to the data set, Bronze keeps it as-is, and the filing
    # side brings its own `quarter` to the join.
    assert infotable_name_clashes(["ACCESSION_NUMBER", "QUARTER"]) == ["quarter"]


def test_a_bronze_column_named_like_a_join_key_is_caught():
    # _acc and _cusip_key are aliases invented here, so only a Bronze column
    # of the same name could take them -- which the hand-written list could
    # never show.
    assert infotable_name_clashes(["_acc", "_cusip_key"]) == ["_acc", "_cusip_key"]


def test_passing_no_columns_still_checks_the_hand_written_list():
    assert infotable_name_clashes(None) == infotable_name_clashes()


def test_the_join_sides_only_name_columns_the_silver_tables_have():
    for column in FILING_SIDE_FIELDS:
        assert column in FILING_COLUMNS
    for column in CUSIP_SIDE_FIELDS:
        assert column in HOLDING_COLUMNS
    # value_multiplier is the one joined column that is not written out: it is
    # read to turn VALUE into value_usd and then dropped.
    carried = set(FILING_SIDE_FIELDS) - {"value_multiplier"}
    assert carried <= set(HOLDING_COLUMNS)
    assert "CUSIP" in INFOTABLE_FIELDS   # the one that has to be renamed


# --- A partial run names quarters, it does not narrow the input -----------


def rows_for(pairs):
    """(quarter, source period) pairs as filing_rows-shaped dicts."""
    return [{"quarter": quarter, "_source_period": period} for quarter, period in pairs]


def test_no_periods_means_rebuild_everything():
    assert quarters_for_periods(rows_for([("2025Q2", "a")]), None) is None
    assert quarters_for_periods(rows_for([("2025Q2", "a")]), []) is None


def test_a_period_names_every_quarter_its_filings_touch():
    rows = rows_for([
        ("2025Q3", "01sep2025-30nov2025"),
        ("2025Q2", "01sep2025-30nov2025"),   # a late filing or an amendment
        ("2025Q2", "01jun2025-31aug2025"),
        ("2025Q1", "01mar2025-31may2025"),
    ])
    assert quarters_for_periods(rows, ["01sep2025-30nov2025"]) == ["2025Q2", "2025Q3"]


def test_the_quarter_pulled_in_late_is_rebuilt_whole():
    """The bug this replaces: 2025Q2 was rewritten from the new file alone.

    `replaceWhere quarter IN ('2025Q2')` deletes the quarter and writes back
    only what was selected, so the rows that came from the previous data set
    file were dropped. Naming the quarter and rebuilding it from all of Bronze
    is the fix; here that means 2025Q2 is in the list, and the caller then
    feeds it every 2025Q2 filing, not just the one from the new file.
    """
    rows = rows_for([
        ("2025Q2", "01jun2025-31aug2025"),
        ("2025Q2", "01sep2025-30nov2025"),
    ])
    quarters = quarters_for_periods(rows, ["01sep2025-30nov2025"])
    assert quarters == ["2025Q2"]
    kept = [row for row in rows if row["quarter"] in set(quarters)]
    assert len(kept) == 2   # both files' rows, not only the selected one


def test_a_period_no_filing_came_from_names_no_quarter():
    rows = rows_for([("2025Q2", "01jun2025-31aug2025")])
    assert quarters_for_periods(rows, ["typo"]) == []


def test_filings_with_no_quarter_cannot_name_one():
    rows = rows_for([(None, "01sep2025-30nov2025")])
    assert quarters_for_periods(rows, ["01sep2025-30nov2025"]) == []


# --- is_amendment: the warehouse counts it per row ------------------------


def test_row_is_amendment_is_false_on_a_plain_original():
    resolved = resolve_amendments([original("0000000001-25-000001")])
    assert resolved["0000000001-25-000001"].row_is_amendment is False


def test_only_the_added_filing_marks_its_own_rows_as_an_amendment():
    """Tianrun's example, PR #51 review 11/21.

    The original A reported Y, a later NEW HOLDINGS B reported X. In MART,
    BOOLOR_AGG runs per (fund, CUSIP, quarter): (F, Y) is FALSE and (F, X) is
    TRUE. holding_is_amendment is one value for the whole (fund, quarter), so
    it is TRUE on both -- which is the right answer to a different question.
    """
    base = original("0000000001-25-000001", filed="14-NOV-2025")
    added = new_holdings("0000000001-25-000002", filed="20-NOV-2025")
    resolved = resolve_amendments([base, added])

    assert resolved["0000000001-25-000001"].holding_is_amendment is True
    assert resolved["0000000001-25-000002"].holding_is_amendment is True

    assert resolved["0000000001-25-000001"].row_is_amendment is False
    assert resolved["0000000001-25-000002"].row_is_amendment is True


def test_a_restatement_marks_every_row_it_brought():
    resolved = resolve_amendments([
        original("0000000001-25-000001", filed="14-NOV-2025"),
        restatement("0000000001-25-000002", filed="20-NOV-2025"),
    ])
    assert resolved["0000000001-25-000002"].row_is_amendment is True
    # The superseded original brings no rows, but if it is ever read, the
    # base it points at is a restatement, so the warehouse would say TRUE.
    assert resolved["0000000001-25-000001"].row_is_amendment is True


def test_both_amendment_columns_reach_the_tables():
    filings = [original("0000000001-25-000001")]
    row = filing_rows(filings, resolve_amendments(filings))[0]
    assert row["holding_is_amendment"] is False
    assert row["row_is_amendment"] is False
    assert "row_is_amendment" in FILING_COLUMNS
    assert "row_is_amendment" in HOLDING_COLUMNS


# --- as_of with a quarter missing from the mapping ------------------------


def test_a_quarter_missing_from_the_as_of_mapping_is_an_error():
    """Silently resolving it over every filing would look like a real answer.

    The case: Gold reaches back to the previous quarter and passes event dates
    for the output quarters only (Tianrun's review of PR #51, 11/21).
    """
    filings = [
        original("0000000001-25-000001", filed="14-NOV-2025", period="30-SEP-2025"),
        original("0000000001-25-000002", filed="14-AUG-2025", period="30-JUN-2025"),
    ]
    with pytest.raises(KeyError, match="2025Q2"):
        resolve_amendments(filings, as_of={"2025Q3": date(2025, 11, 14)})


def test_a_single_date_still_covers_every_quarter():
    filings = [
        original("0000000001-25-000001", filed="14-NOV-2025", period="30-SEP-2025"),
        original("0000000001-25-000002", filed="14-AUG-2025", period="30-JUN-2025"),
    ]
    resolved = resolve_amendments(filings, as_of=date(2025, 9, 1))
    assert roles(resolved) == {
        "0000000001-25-000001": ROLE_NOT_YET_VISIBLE,
        "0000000001-25-000002": ROLE_BASE,
    }


def test_a_filing_with_no_readable_quarter_does_not_need_a_cutoff():
    filings = [original("0000000001-25-000001", filed="14-NOV-2025", period="")]
    resolved = resolve_amendments(filings, as_of={"2025Q3": date(2025, 11, 14)})
    assert resolved["0000000001-25-000001"].role == ROLE_BASE


# --- cache() is not everywhere --------------------------------------------


class FakeDf(object):
    def __init__(self, raises=False):
        self.raises = raises
        self.cached = False

    def cache(self):
        if self.raises:
            raise RuntimeError("DataFrame caching is not supported on this compute")
        self.cached = True
        return self


def test_cache_is_used_where_the_runtime_has_it():
    df = FakeDf()
    assert cache_if_supported(df) is df
    assert df.cached is True


def test_a_runtime_without_cache_keeps_going(capsys):
    """Databricks serverless, which Free Edition is all of, may refuse it."""
    df = FakeDf(raises=True)
    assert cache_if_supported(df, "filings") is df
    assert df.cached is False
    assert "cache() not available" in capsys.readouterr().out


NOTEBOOK_GLOB = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "[0-9][0-9]_*.py"
)


def test_no_notebook_calls_cache_directly():
    """Gold was left on a bare .cache() when Silver moved off it.

    PR #51 wrapped Silver's caches and PR #52 shipped six unwrapped ones in
    spark/03_gold_13f.py, which Tianrun caught by reading both (his review,
    11/27). On a runtime without DataFrame caching -- Databricks serverless
    below environment version 5, which Free Edition is all of -- that ends the
    run. This is the reading, done every time.
    """
    notebooks = sorted(glob.glob(NOTEBOOK_GLOB))
    assert notebooks, "no notebooks found at {}".format(NOTEBOOK_GLOB)
    offenders = []
    for path in notebooks:
        with open(path, encoding="utf-8") as handle:
            for number, line in enumerate(handle, start=1):
                code = line.split("#", 1)[0]
                if ".cache()" in code:
                    offenders.append("{}:{}".format(os.path.basename(path), number))
    assert not offenders, (
        "call silver.cache_if_supported(df, note) instead of .cache() at "
        + ", ".join(offenders)
    )


# --- Rule 4 exists twice; keep the two copies in step ---------------------


def test_every_tested_rule_names_the_spark_expression_that_replaces_it():
    """The tests above run the Python; Databricks runs the Spark expressions.

    This does not prove the two agree -- that needs pyspark in CI, which is a
    separate decision. It does fail the moment one side is edited and the
    other is not, which is the failure Tianrun pointed at (PR #51 review,
    11/21: "测试测的是没被调用的那一份").
    """
    import inspect

    source = inspect.getsource(silver_13f.build_holding_df)
    for rule, expression in SPARK_RULE_PAIRS.items():
        assert hasattr(silver_13f, rule), rule
        assert expression in source, "{}: build_holding_df no longer contains {}".format(
            rule, expression
        )


def test_neither_side_spells_sh_or_prn_as_a_literal():
    """One constant, two readers: that is what makes the pairs above checkable."""
    import inspect

    source = inspect.getsource(silver_13f.build_holding_df)
    assert "'SH'" not in source and '"SH"' not in source
    assert "'PRN'" not in source and '"PRN"' not in source
    assert AMOUNT_TYPE_SHARES == "SH"
    assert AMOUNT_TYPE_PRINCIPAL == "PRN"

