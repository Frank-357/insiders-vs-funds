import pytest

from check import Check, expander_label
from queries import (
    FLAGGED_CELL,
    QUARTER,
    flagged_companies_sql,
    flagged_count_sql,
    universe_count_sql,
)


def test_check_in_quarter_and_cell():
    assert QUARTER == "2025Q3"
    assert FLAGGED_CELL == "sell_buy"


def test_table_and_count_select_the_same_companies():
    # The Check compares the table's row count with flagged_count_sql, so both must filter alike.
    table, count = flagged_companies_sql("2025Q3"), flagged_count_sql("2025Q3")
    for column in ("quarter = '2025Q3'", "in_universe", "cell = 'sell_buy'"):
        assert column in table
        assert column in count
    assert "FROM INSIDERS.MART.SIGNAL_COMPANY_QUARTER" in table
    assert "FROM INSIDERS.MART.SIGNAL_COMPANY_QUARTER" in count


def test_company_name_is_the_version_valid_on_the_event_date():
    sql = flagged_companies_sql("2025Q3")
    assert "LEFT JOIN INSIDERS.MART.DIM_COMPANY c" in sql
    assert "s.event_date >= c.valid_from AND s.event_date < c.valid_to" in sql


def test_universe_count_has_no_cell_filter():
    sql = universe_count_sql("2025Q3")
    assert "quarter = '2025Q3'" in sql and "in_universe" in sql
    assert "cell" not in sql


@pytest.mark.parametrize("bad", ["2025Q5", "2025q3", "25Q3", "2025Q3' OR '1'='1", "", 2025])
def test_quarter_must_be_well_formed(bad):
    for build in (flagged_companies_sql, flagged_count_sql, universe_count_sql):
        with pytest.raises(ValueError):
            build(bad)


def test_check_ok_and_label():
    good = Check("a", 105, "SELECT 105", 105)
    bad = Check("b", 105, "SELECT 104", 104)
    assert good.ok and not bad.ok
    assert expander_label([good, good]) == "Check ✅ 2/2 numbers on this page match SQL"
    assert expander_label([good, bad]) == "Check ❌ 1/2 numbers on this page match SQL"
