import re

import pytest

from data_checks import (
    COVERAGE_MEASURES,
    NO_ID_MAP,
    _quarter_end_literal,
    coverage_check_sqls,
    id_map_categories_sql,
    id_map_coverage_sql,
    recon_check_count_sql,
    recon_diffs_sql,
    recon_equal_count_sql,
    recon_layers_sql,
    recon_unequal_count_sql,
)

RECOUNTS = (recon_check_count_sql, recon_equal_count_sql, recon_unequal_count_sql)


def test_page_reads_the_p8_check_table_through_the_mart_view():
    # CLO-84's done criterion, and Frank's B (Linear CLO-84, 12/4): AGENT reads only MART.
    for build in (recon_layers_sql, recon_diffs_sql, *RECOUNTS):
        sql = build()
        assert "FROM INSIDERS.MART.RECON_CHECK_V" in sql
        assert "OPS." not in sql


def test_newest_row_is_taken_per_check():
    # PR #76 review item 2: form4_three_way.py writes only the quarters of its --zip, so a per-layer
    # newest batch would hide an earlier quarter's DIFF.
    for build in (recon_layers_sql, recon_diffs_sql):
        sql = build()
        assert "SPLIT_PART(check_name, ' | ', 1) AS layer" in sql
        assert "QUALIFY checked_at_utc = MAX(checked_at_utc) OVER (PARTITION BY check_name)" in sql
        assert "PARTITION BY layer" not in sql
    layers = recon_layers_sql()
    assert "MIN(checked_at_utc) AS oldest_at_utc" in layers and "MAX(checked_at_utc) AS newest_at_utc" in layers
    diffs = recon_diffs_sql()
    assert "WHERE result = 'DIFF'" in diffs and "checked_at_utc\nFROM latest" in diffs


def test_recounts_do_not_share_the_page_sql():
    # The Check side finds each check's newest row with a GROUP BY join and recounts MATCH / DIFF from the values.
    for build in RECOUNTS:
        sql = build()
        assert "OVER (" not in sql and "QUALIFY" not in sql
        assert "GROUP BY check_name) b" in sql
        assert "ON b.check_name = c.check_name AND b.last_at = c.checked_at_utc" in sql
        assert "result" not in sql
    assert "COALESCE(COUNT_IF(c.source_value = c.warehouse_value), 0)" in recon_equal_count_sql()
    # A NULL side is DIFF (07_recon_checks.sql), so it must count as unequal.
    assert "COALESCE(COUNT_IF(NOT IFNULL(c.source_value = c.warehouse_value, FALSE)), 0)" in recon_unequal_count_sql()


def test_coverage_returns_every_measure_once():
    sql = id_map_coverage_sql("2025Q3")
    measures = re.findall(r"SELECT '(\w+)'", sql)
    assert measures == [m.key for m in COVERAGE_MEASURES]
    assert set(coverage_check_sqls("2025Q3")) == {m.key for m in COVERAGE_MEASURES}


def test_coverage_counts_the_cusips_of_the_quarters_13f():
    # PR #76 review item 3: once id_map has many quarters, the DIM_SECURITY versions valid at the quarter
    # end also hold CUSIPs the quarter's 13F no longer has. The CUSIPs come from FACT_FUND_HOLDING, each
    # with the version its holdings point to.
    for sql in (id_map_coverage_sql("2025Q3"), id_map_categories_sql("2025Q3")):
        assert "LEFT JOIN INSIDERS.MART.DIM_SECURITY s ON s.security_sk = h.security_sk" in sql
        assert "WHERE h.quarter = '2025Q3'" in sql
        assert "SELECT DISTINCT cusip, security_sk, category, issuer_cik FROM holding" in sql
        assert "valid_from" not in sql and "valid_to" not in sql
    sql = id_map_coverage_sql("2025Q3")
    assert "FROM INSIDERS.MART.DIM_DATE WHERE quarter = '2025Q3'" in sql
    assert "t.document_type IN ('4', '4/A') AND t.filing_date BETWEEN q.q_start AND q.q_end" in sql
    assert "SELECT DISTINCT issuer_cik FROM cusip WHERE issuer_cik IS NOT NULL" in sql
    assert "FROM cusip\n" in sql
    categories = id_map_categories_sql("2025Q3")
    assert f"IFF(security_sk IS NULL, '{NO_ID_MAP}', category) AS category" in categories


def test_coverage_never_reads_is_current():
    # PR #80 (CLO-117, main 48672dd): DIM_SECURITY.is_current is TRUE only for the CUSIPs of the latest
    # id_map quarter, so it says nothing about an earlier quarter's 13F. The page takes the version each
    # holding points to (security_sk, set by 05 on the quarter end); the Check joins the version valid on
    # the quarter end by its dates.
    sqls = [id_map_coverage_sql("2025Q3"), id_map_categories_sql("2025Q3"),
            *(s for pair in coverage_check_sqls("2025Q3").values() for s in pair)]
    for sql in sqls:
        assert "is_current" not in sql.lower(), sql

def test_an_empty_quarter_gives_zero_not_null():
    # PR #76 review item 4: SUM over no rows is NULL, and int(None) stopped the page. In Snowflake
    # COUNT_IF over no rows is NULL too (checked on 2019Q1, which has no 13F rows in MART, 12/4).
    page = id_map_coverage_sql("2025Q3")
    assert ("COALESCE(SUM(IFF(issuer_cik IS NOT NULL, value_usd, 0)), 0), COALESCE(SUM(value_usd), 0)"
            in page)
    assert "COALESCE(COUNT_IF(issuer_cik IS NOT NULL), 0) AS n_covered" in page
    sqls = [page, *(s for pair in coverage_check_sqls("2025Q3").values() for s in pair),
            recon_equal_count_sql(), recon_unequal_count_sql()]
    for sql in sqls:
        for fn in ("SUM(", "COUNT_IF("):
            assert sql.count(fn) == sql.count(f"COALESCE({fn}"), (fn, sql)


def test_form4_issuers_leave_out_a_null_cik_on_both_sides():
    # PR #76 review item 5: COUNT(*) after DISTINCT counted a NULL issuer_cik, COUNT(DISTINCT) on the Check did not.
    assert "AND t.issuer_cik IS NOT NULL\n), linked" in id_map_coverage_sql("2025Q3")
    covered, total = coverage_check_sqls("2025Q3")["form4_issuers"]
    assert "COUNT(DISTINCT t.issuer_cik)" in covered and "COUNT(DISTINCT t.issuer_cik)" in total


def test_coverage_checks_take_another_route():
    # Holdings tied to id_map by CUSIP and date (not security_sk); dates from the quarter string (not DIM_DATE).
    sqls = coverage_check_sqls("2025Q3")
    for covered, total in sqls.values():
        for sql in (covered, total):
            assert "DIM_DATE" not in sql and "security_sk" not in sql
    covered, total = sqls["holding_rows"]
    assert "ON s.cusip = h.cusip AND s.valid_from <= '2025-09-30'::DATE AND s.valid_to > '2025-09-30'::DATE" in covered
    assert "WHERE h.period_end_date = '2025-09-30'::DATE" in covered
    assert "JOIN" not in total
    covered, total = sqls["cusips"]
    assert "COUNT(DISTINCT h.cusip)" in covered and "s.issuer_cik IS NOT NULL" in covered
    assert "COUNT(DISTINCT cusip)" in total and "FROM INSIDERS.MART.FACT_FUND_HOLDING" in total
    covered, total = sqls["form4_issuers"]
    assert "YEAR(t.filing_date) || 'Q' || QUARTER(t.filing_date) = '2025Q3'" in covered
    assert "t.issuer_cik IN (" in covered and "JOIN INSIDERS.MART.DIM_SECURITY s ON s.cusip = h.cusip" in covered


@pytest.mark.parametrize("quarter, end", [
    ("2025Q1", "2025-03-31"), ("2024Q2", "2024-06-30"), ("2025Q3", "2025-09-30"), ("2025Q4", "2025-12-31"),
])
def test_quarter_end_from_the_quarter_string(quarter, end):
    assert _quarter_end_literal(quarter) == f"'{end}'::DATE"


@pytest.mark.parametrize("bad", ["2025Q5", "2025q3", "25Q3", "2025Q3' OR '1'='1", "", 2025])
def test_quarter_must_be_well_formed(bad):
    for build in (id_map_coverage_sql, id_map_categories_sql, coverage_check_sqls, _quarter_end_literal):
        with pytest.raises(ValueError):
            build(bad)
