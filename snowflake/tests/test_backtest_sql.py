"""CLO-72: static checks on snowflake/11_backtest.sql and 12_backtest_report.sql.

The SQL cannot run offline, so these pin what can be read from the text: every config value it
reads exists in config/signals.yaml, the rule names it asserts are the ones the config has, no
threshold is written into the SQL, the Gold columns it reads are the documented ones, Gold's
holders_rule is checked against the config before Gold is used, fund_buying.require_positive_shares
must be the boolean true (v5, CLO-119), and the report file writes no MART table.
"""
import re
from pathlib import Path

import pytest

yaml = pytest.importorskip("yaml")

# The three-valued-logic model of the 06 holders tests (same folder, no package; CLO-119).
from test_signal_quarter_holders import JSON_NULL, MISSING, _Sql  # noqa: E402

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


# ---------------------------------------------------------------------------------------------
# fund_buying.require_positive_shares (signals.yaml v5, CLO-119; PR #85 follow-up): -20102 passes
# only a config whose key is the boolean true. The condition is taken from the SQL text and evaluated
# with the three-valued-logic model of test_signal_quarter_holders.py, under the same old-config
# cases as 06 (docs/signal_spec.md 3.2): version <= 4 without the key means the old rule (false), from
# version 5 the key must be there, a key that is not a boolean is an error at any version. 11 reads
# Gold's holders and implements only the true rule, so every case but "true" stops at -20102.
# ---------------------------------------------------------------------------------------------

POSITIVE_SHARES = "c:fund_buying:require_positive_shares"


def _other_rule_block() -> str:
    code = " ".join(_code(BACKTEST).split())
    start = code.index("other_rule EXCEPTION (-20102")
    return code[start:code.index("$$;", start)]


def _positive_shares_condition() -> str:
    """The conjunct of the -20102 rule check that reads require_positive_shares."""
    block = _other_rule_block()
    where = block.index("FROM BT_CFG WHERE ") + len("FROM BT_CFG WHERE ")
    conjuncts = block[where:block.index(")) THEN RAISE other_rule", where)].split(" AND ")
    found = [c for c in conjuncts if "require_positive_shares" in c]
    assert len(found) == 1, f"expected one require_positive_shares condition in -20102, got {found}"
    return found[0]


def _passes(version, value) -> bool:
    # A config passes -20102 only when every conjunct is TRUE (NOT EXISTS ... -> RAISE otherwise).
    # The version is in the env so a version-aware rewrite of the condition still evaluates.
    env = {POSITIVE_SHARES: value, "config_version": version}
    return _Sql(_positive_shares_condition(), env).value() is True


# (config version, value of fund_buying.require_positive_shares, passes -20102?)
POSITIVE_SHARES_CASES = [
    (3, MISSING, False),      # v3/v4 without the key = old rule (0-share rows count): not what 11 does
    (4, MISSING, False),
    (4, False, False),
    (4, True, True),          # a v4 that names the key true is read as written
    (4, "true", False),       # not a boolean: error at any version (::BOOLEAN would have let it pass)
    (4, JSON_NULL, False),
    (5, MISSING, False),      # from v5 the key must be named
    (6, MISSING, False),
    (5, "true", False),
    (5, 1, False),
    (5, JSON_NULL, False),
    (5, False, False),        # v5 with the old rule: Gold counts 0-share rows, 11 does not implement it
    (5, True, True),          # config/signals.yaml v5
]


@pytest.mark.parametrize("version, value, passes", POSITIVE_SHARES_CASES)
def test_rule_check_requires_positive_shares_true(version, value, passes):
    assert _passes(version, value) is passes


def test_the_repo_config_passes_the_positive_shares_check():
    assert CONFIG["fund_buying"]["require_positive_shares"] is True
    assert _passes(CONFIG["version"], CONFIG["fund_buying"]["require_positive_shares"])


def test_positive_shares_is_checked_without_a_cast():
    # ::BOOLEAN casts the string 'true' to TRUE; the check must look at the JSON type instead.
    cond = _positive_shares_condition()
    assert f"{POSITIVE_SHARES}::BOOLEAN" not in _code(BACKTEST)
    assert "AS_BOOLEAN(" in cond or "IS_BOOLEAN(" in cond
    message = re.search(r"other_rule\s+EXCEPTION \(-20102, '([^']*)'\)", BACKTEST).group(1)
    assert "require_positive_shares" in message and "CLO-119" in message
    # section 0, before Gold is read or any MART table is written
    code = _code(BACKTEST)
    assert code.index("RAISE other_rule") < code.index("STAGING.GOLD_13F_FUND_BUYING g")
    assert code.index("RAISE other_rule") < code.index("CREATE OR REPLACE TABLE BACKTEST_EVENT")
