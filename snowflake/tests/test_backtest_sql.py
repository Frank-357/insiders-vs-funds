"""CLO-72: static checks on snowflake/11_backtest.sql and 12_backtest_report.sql.

The SQL cannot run offline, so these pin what can be read from the text: every config value it
reads exists in config/signals.yaml, the rule names it asserts are the ones the config has, no
threshold is written into the SQL, the Gold columns it reads are the documented ones, Gold's
holders_rule is checked against the config before Gold is used, and the report file writes no MART
table.
"""
import re
from pathlib import Path

import pytest

yaml = pytest.importorskip("yaml")

ROOT = Path(__file__).resolve().parents[2]
BACKTEST = (ROOT / "snowflake" / "11_backtest.sql").read_text(encoding="utf-8")
REPORT = (ROOT / "snowflake" / "12_backtest_report.sql").read_text(encoding="utf-8")
CONFIG = yaml.safe_load((ROOT / "config" / "signals.yaml").read_text(encoding="utf-8"))

# docs/gold_13f_fund_buying.md section 6 (CLO-54 / CLO-56). If Gold changes its columns, update here.
# holders_rule is agreed with CLO-54 but not in that doc yet: the universe.multi_class.holders value
# Gold counted holders with (11_backtest.sql stops when it is missing or differs from the config).
GOLD_COLUMNS = {
    "GOLD_13F_FUND_BUYING": {
        "quarter", "cik", "cusip", "ticker", "category", "title_of_class", "holders", "prev_quarter",
        "cusip_prev", "holders_prev", "holder_growth", "holder_growth_p80_lakehouse",
        "in_universe_lakehouse", "is_fund_buying_lakehouse", "holding_rows", "value_usd", "needs_review",
        "holders_rule",
    },
    "GOLD_13F_HOLDERS_BY_CUSIP": {
        "quarter", "cusip", "holders", "holding_rows", "value_usd", "cusip_check_digit_ok",
        "title_of_class", "title_looks_non_common", "cusip6", "cik", "ticker", "category",
        "needs_review", "in_universe_lakehouse",
    },
}


def _code(sql: str) -> str:
    """The SQL without -- comments."""
    return "\n".join(line.split("--", 1)[0] for line in sql.splitlines())


def _statements(sql: str):
    return [s for s in _code(sql).split(";") if s.strip()]


def _config_paths(sql: str):
    return sorted(set(re.findall(r"\b(?:c|config):([a-z0-9_]+(?::[a-z0-9_]+)+)", _code(sql))))


def _lookup(path: str):
    node = CONFIG
    for key in path.split(":"):
        assert isinstance(node, dict) and key in node, f"signals.yaml has no {path}"
        node = node[key]
    return node


@pytest.mark.parametrize("sql", [BACKTEST, REPORT], ids=["11", "12"])
def test_every_config_value_read_exists(sql):
    paths = _config_paths(sql)
    assert paths, "expected the SQL to read OPS.SIGNAL_CONFIG"
    for path in paths:
        _lookup(path)


def test_the_rules_the_sql_asserts_are_the_rules_in_the_config():
    pairs = re.findall(r"\bc:([a-z0-9_:]+)::VARCHAR\s*=\s*'([^']*)'", _code(BACKTEST))
    assert len(pairs) >= 10
    for path, value in pairs:
        assert str(_lookup(path)) == value, f"{path}: SQL implements {value!r}, signals.yaml says {_lookup(path)!r}"
    tie = re.search(r"ARRAY_TO_STRING\(c:([a-z0-9_:]+)::ARRAY, ','\)\s*=\s*'([^']*)'", _code(BACKTEST))
    assert tie and ",".join(_lookup(tie.group(1))) == tie.group(2)


def test_multi_class_rule_is_v4():
    mc = CONFIG["universe"]["multi_class"]
    assert mc["holders"] == "combine_distinct_funds"
    assert mc["price_security"] == "prior_quarter_most_held"


@pytest.mark.parametrize("sql", [BACKTEST, REPORT], ids=["11", "12"])
def test_no_threshold_is_written_into_the_sql(sql):
    code = re.sub(r"'[^']*'", "''", _code(sql))           # string literals (error messages, names)
    code = re.sub(r"\b(NUMBER|VARCHAR)\(\d+(,\d+)?\)", "", code)
    forbidden = [
        r"(?<![\d.])0?\.80?(?!\d)",         # growth_percentile
        r"\b(45|90|180|200)\b",            # disclosure lag, windows, cell A minimum
        r"[<>]=?\s*(3|5|10|20|30)\b",      # min people, lookback, min holders, quarters, min cell n
    ]
    for pattern in forbidden:
        assert not re.search(pattern, code), f"literal threshold {pattern} in the SQL; read it from OPS.SIGNAL_CONFIG"
    assert "SPY" not in _code(sql).replace("spy_return", "").replace("SPY_", ""), "benchmark ticker is benchmark.ticker"
    assert not re.search(r"'20\d\dQ[1-4]'", _code(sql)), "quarter range is backtest.first_quarter .. last_quarter"


def test_gold_columns_read_are_documented():
    for table, alias in (("GOLD_13F_FUND_BUYING", "g"), ("GOLD_13F_HOLDERS_BY_CUSIP", "h")):
        stmts = [s for s in _statements(BACKTEST) if f"STAGING.{table} {alias}" in s]
        assert len(stmts) == 1, f"expected one statement reading {table}"
        used = {c.lower() for c in re.findall(rf"\b{alias}\.([a-z_0-9]+)", stmts[0])}
        assert used, table
        assert used <= GOLD_COLUMNS[table], f"{table}: not in docs/gold_13f_fund_buying.md: {used - GOLD_COLUMNS[table]}"


def test_gold_holders_rule_is_checked_against_the_config_before_gold_is_used():
    code = _code(BACKTEST)
    # the config value is read, and it is the one this SQL also asserts as a rule name
    assert re.search(r"c:universe:multi_class:holders::VARCHAR\s+AS multi_class_holders", code)
    # 1. the column exists, checked before the first statement that reads it
    exists = code.index("column_name = 'HOLDERS_RULE'")
    assert "table_name = 'GOLD_13F_FUND_BUYING'" in code[exists - 200:exists]
    assert exists < code.index("RAISE no_holders_rule") < code.index("STAGING.GOLD_13F_FUND_BUYING g")
    # 2. every Gold row read (backtest quarters and the quarter before) has the config's value; NULL fails
    assert "g.holders_rule::VARCHAR AS holders_rule" in code
    assert re.search(r"g\.holders_rule IS NULL OR g\.holders_rule <> p\.multi_class_holders", code)
    gate = code.index("RAISE other_holders_rule")
    assert code.index("RAISE missing_gold") < gate < code.index("CREATE OR REPLACE TABLE BACKTEST_EVENT")
    # the messages name what was expected, where the values seen are, and who fixes it
    for name in ("no_holders_rule", "other_holders_rule"):
        message = re.search(rf"{name}\s+EXCEPTION \(-\d+, '([^']*)'\)", BACKTEST).group(1)
        assert CONFIG["universe"]["multi_class"]["holders"] in message
        assert "seen:" in message and "CLO-54" in message and "PR #52" in message


def _permanent_tables(sql: str):
    return re.findall(r"CREATE\s+(?:OR\s+REPLACE\s+)?TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?([A-Z_.]+)", _code(sql))


def test_backtest_writes_only_its_two_tables():
    assert sorted(_permanent_tables(BACKTEST)) == ["BACKTEST_EVENT", "EVENT_RETURN"]
    written = re.findall(r"\b(?:INSERT\s+INTO|DELETE\s+FROM|MERGE\s+INTO|UPDATE)\s+([A-Z_.]+)", _code(BACKTEST))
    assert sorted(set(written)) == ["BACKTEST_EVENT", "EVENT_RETURN"]


def test_report_writes_no_mart_table():
    assert _permanent_tables(REPORT) == []
    assert not re.search(r"\b(INSERT\s+INTO|DELETE\s+FROM|MERGE\s+INTO|UPDATE\s+\w+\s+SET)\b", _code(REPORT))


def test_report_checks_cell_a_before_showing_returns():
    code = _code(REPORT)
    gate = code.index("RAISE too_few")
    assert gate < code.index("AVG(r.excess_return)")
    assert code.index("FROM EVENT_RETURN") > code.index("FROM BACKTEST_EVENT")


def test_no_snow_cli_template_variables():
    # 11 and 12 take no -D parameters: the quarter range and thresholds come from the config table.
    for sql in (BACKTEST, REPORT):
        assert "<%" not in sql and "&{" not in sql
