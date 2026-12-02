import re

import pytest

from data_checks import (
    COVERAGE_MEASURES,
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


def test_page_reads_the_p8_check_table():
    # CLO-84's done criterion.
    for build in (recon_layers_sql, recon_diffs_sql, *RECOUNTS):
        assert "FROM INSIDERS.OPS.RECON_CHECK" in build()


def test_newest_batch_is_taken_per_layer():
    # 07 and CLO-68's three-way check write separate batches, so MAX(checked_at_utc) over the whole
    # table would drop one of them.
    for build in (recon_layers_sql, recon_diffs_sql):
        sql = build()
        assert "SPLIT_PART(check_name, ' | ', 1) AS layer" in sql
        assert "QUALIFY checked_at_utc = MAX(checked_at_utc) OVER (PARTITION BY layer)" in sql
    assert "WHERE result = 'DIFF'" in recon_diffs_sql()


def test_recounts_do_not_share_the_page_sql():
    # The Check side finds the batch with a GROUP BY join and recounts MATCH / DIFF from the values.
    for build in RECOUNTS:
        sql = build()
        assert "OVER (" not in sql and "QUALIFY" not in sql
        assert "GROUP BY layer) b" in sql
        assert "ON b.layer = SPLIT_PART(c.check_name, ' | ', 1) AND b.last_at = c.checked_at_utc" in sql
        assert "result" not in sql
    assert "COUNT_IF(c.source_value = c.warehouse_value)" in recon_equal_count_sql()
    # A NULL side is DIFF (07_recon_checks.sql), so it must count as unequal.
    assert "COUNT_IF(NOT IFNULL(c.source_value = c.warehouse_value, FALSE))" in recon_unequal_count_sql()


def test_coverage_returns_every_measure_once():
    sql = id_map_coverage_sql("2025Q3")
    measures = re.findall(r"SELECT '(\w+)'", sql)
    assert measures == [m.key for m in COVERAGE_MEASURES]
    assert set(coverage_check_sqls("2025Q3")) == {m.key for m in COVERAGE_MEASURES}


def test_coverage_uses_the_id_map_version_valid_at_the_quarter_end():
    for sql in (id_map_coverage_sql("2025Q3"), id_map_categories_sql("2025Q3")):
        assert "FROM INSIDERS.MART.DIM_DATE WHERE quarter = '2025Q3'" in sql
        assert "WHERE q.q_end >= s.valid_from AND q.q_end < s.valid_to" in sql
    sql = id_map_coverage_sql("2025Q3")
    assert "LEFT JOIN INSIDERS.MART.DIM_SECURITY s ON s.security_sk = h.security_sk" in sql
    assert "WHERE h.quarter = '2025Q3'" in sql
    assert "t.document_type IN ('4', '4/A') AND t.filing_date BETWEEN q.q_start AND q.q_end" in sql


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
    covered, total = sqls["form4_issuers"]
    assert "YEAR(t.filing_date) || 'Q' || QUARTER(t.filing_date) = '2025Q3'" in covered
    assert "COUNT(DISTINCT t.issuer_cik)" in covered and "COUNT(DISTINCT t.issuer_cik)" in total
    covered, total = sqls["id_map_cusips"]
    assert "COUNT(DISTINCT s.cusip)" in covered and "s.issuer_cik IS NOT NULL" in covered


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
