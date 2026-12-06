"""CLO-72: static checks on snowflake/11_backtest.sql and 12_backtest_report.sql.

The SQL cannot run offline, so these pin what can be read from the text: every config value it
reads exists in config/signals.yaml, the rule names it asserts are the ones the config has, no
threshold is written into the SQL, the Gold columns it reads are the documented ones, Gold's
holders_rule and require_positive_shares are checked against the config before Gold is used, both Gold
tables come from one run, the other inputs (id_map, DIM_SECURITY, prices) cover every quarter,
fund_buying.require_positive_shares must be the boolean true (v5, CLO-119), every error code is used
once, the report file writes no MART table, and the fallback (c) fund side (BT_FUND_SOURCE =
'fact_fund_holding', P9-6) counts holders the way Gold does while Gold stays the default.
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
PUBLISH = (ROOT / "snowflake" / "10_gold_publish.sql").read_text(encoding="utf-8")
MART_SQL = (ROOT / "snowflake" / "05_mart.sql").read_text(encoding="utf-8")
CONFIG = yaml.safe_load((ROOT / "config" / "signals.yaml").read_text(encoding="utf-8"))

# docs/gold_13f_fund_buying.md section 6 (CLO-54 / CLO-56). If Gold changes its columns, update here.
# holders_rule (v4) and require_positive_shares (v5, CLO-119 / PR #88): how Gold counted holders
# (11_backtest.sql stops when either is missing or differs from the config).
GOLD_COLUMNS = {
    "GOLD_13F_FUND_BUYING": {
        "quarter", "cik", "cusip", "ticker", "category", "title_of_class", "holders", "prev_quarter",
        "cusip_prev", "holders_prev", "holder_growth", "holder_growth_p80_lakehouse",
        "in_universe_lakehouse", "is_fund_buying_lakehouse", "holding_rows", "value_usd", "needs_review",
        "holders_rule", "require_positive_shares", "n_cusips",
    },
    "GOLD_13F_HOLDERS_BY_CUSIP": {
        "quarter", "cusip", "holders", "holding_rows", "value_usd", "cusip_check_digit_ok",
        "title_of_class", "title_looks_non_common", "cusip6", "cik", "ticker", "category",
        "needs_review", "in_universe_lakehouse",
    },
}
# Added on publish to both tables (spark/jobs/publish_gold.py PUBLISH_COLUMNS, 10_gold_publish.sql), not
# by Gold itself, so not in that doc. 11 reads _run_id: both tables must come from one run.
PUBLISH_COLUMNS = {"_run_id", "_published_at_utc"}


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
        assert used <= GOLD_COLUMNS[table] | PUBLISH_COLUMNS, \
            f"{table}: not in docs/gold_13f_fund_buying.md: {used - GOLD_COLUMNS[table] - PUBLISH_COLUMNS}"


def _published_columns(table: str):
    """The columns STAGING.<table> has: 10_gold_publish.sql's RAW table (CREATE + ALTER ... ADD COLUMN)
    minus what section 3 EXCLUDEs when it builds STAGING."""
    code = _code(PUBLISH)
    body = re.search(rf"CREATE TABLE IF NOT EXISTS {table} \((.*?)\n\);", code, flags=re.S).group(1)
    cols = {line.split()[0].lower() for line in body.splitlines() if line.strip()}
    cols |= {c.lower() for c in re.findall(rf"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS (\w+)", code)}
    staging = re.search(rf"CREATE OR REPLACE TABLE {table} AS\s+SELECT \* EXCLUDE \(([^)]*)\)", code).group(1)
    return cols - {c.strip().lower() for c in staging.split(",")}


def test_gold_columns_read_exist_in_the_published_tables():
    # 10_gold_publish.sql after PR #88: what STAGING really has, so a renamed or dropped column fails here
    # and not at run time.
    for table, alias in (("GOLD_13F_FUND_BUYING", "g"), ("GOLD_13F_HOLDERS_BY_CUSIP", "h")):
        published = _published_columns(table)
        assert {"quarter", "cik", "holders", "_run_id"} <= published, table
        stmt = next(s for s in _statements(BACKTEST) if f"STAGING.{table} {alias}" in s)
        used = {c.lower() for c in re.findall(rf"\b{alias}\.([a-z_0-9]+)", stmt)}
        assert used <= published, f"{table}: not in 10_gold_publish.sql: {used - published}"
    assert "require_positive_shares" in _published_columns("GOLD_13F_FUND_BUYING")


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


# ---------------------------------------------------------------------------------------------
# PR #56 review follow-ups (Tianrun 11/24, 12/2, 12/6): Gold's require_positive_shares column (B),
# both Gold tables from one run (B), the other inputs cover every quarter (C), clearer -20104 (E).
# ---------------------------------------------------------------------------------------------

def _block(code: str, exception_name: str) -> str:
    """The EXECUTE IMMEDIATE block that declares exception_name, whitespace collapsed."""
    flat = " ".join(code.split())
    start = flat.rindex("EXECUTE IMMEDIATE $$", 0, flat.index(f"{exception_name} EXCEPTION ("))
    return flat[start:flat.index("$$;", start)]


def _message(name: str) -> str:
    return re.search(rf"{name}\s+EXCEPTION \(-\d+, '([^']*)'\)", BACKTEST).group(1)


def test_missing_gold_table_is_named_in_the_error():
    # -20104 also fires when the table itself is not there (the new account before Gold is published).
    message = _message("no_holders_rule")
    assert "does not exist or has no holders_rule column" in message
    assert "no such table or column" in message


def test_gold_require_positive_shares_column_is_checked_before_gold_is_used():
    code = _code(BACKTEST)
    exists = code.index("column_name = 'REQUIRE_POSITIVE_SHARES'")
    assert "table_name = 'GOLD_13F_FUND_BUYING'" in code[exists - 200:exists]
    assert code.index("RAISE no_holders_rule") < exists < code.index("RAISE no_positive_shares")
    assert code.index("RAISE no_positive_shares") < code.index("STAGING.GOLD_13F_FUND_BUYING g")
    message = _message("no_positive_shares")
    assert "seen:" in message and "CLO-119" in message and "PR #88" in message and "true" in message


def _positive_shares_gate() -> str:
    """The WHERE of -20107: a Gold row stops the run when this is TRUE."""
    block = _block(_code(BACKTEST), "other_positive_shares")
    start = block.index("RAISE other_holders_rule; END IF;")
    head = "FROM BT_FUND_CO g CROSS JOIN BT_P p WHERE "
    where = block.index(head, start) + len(head)
    return block[where:block.index(")) THEN RAISE other_positive_shares", where)]


@pytest.mark.parametrize("gold, stops", [(True, False), (False, True), (None, True)],
                         ids=["true", "false", "null"])
def test_every_gold_row_must_have_the_configs_require_positive_shares(gold, stops):
    # Evaluated with the three-valued-logic model (booleans as 1 / 0, the model compares integers): a
    # Gold row published before the column (NULL) must stop the run too, not slip through as NULL <> TRUE.
    as_int = {True: 1, False: 0, None: None}
    env = {"g.require_positive_shares": as_int[gold], "p.require_positive_shares": as_int[True]}
    assert (_Sql(_positive_shares_gate(), env).value() is True) is stops


def test_require_positive_shares_gate_reads_gold_and_the_config():
    code = _code(BACKTEST)
    assert re.search(r"AS_BOOLEAN\(c:fund_buying:require_positive_shares\)\s+AS require_positive_shares", code)
    assert "g.require_positive_shares AS require_positive_shares" in code
    gate = code.index("RAISE other_positive_shares")
    assert code.index("RAISE other_rule") < code.index("RAISE missing_gold") < gate
    assert gate < code.index("CREATE OR REPLACE TABLE BACKTEST_EVENT")
    message = _message("other_positive_shares")
    assert "seen:" in message and "NULL also fails" in message and "CLO-119" in message and "PR #88" in message


def test_both_gold_tables_must_come_from_one_run():
    code = _code(BACKTEST)
    assert "g._run_id::VARCHAR AS run_id" in code and "h._run_id::VARCHAR AS run_id" in code
    block = _block(code, "other_gold_run")
    assert "SELECT run_id FROM BT_FUND_CO UNION ALL SELECT run_id FROM BT_FUND_SEC" in block
    assert "COUNT_IF(run_id IS NULL) AS rows_without_run_id" in block
    assert "COUNT(DISTINCT run_id) AS n_run_ids" in block
    assert "WHERE rows_without_run_id > 0 OR n_run_ids <> 1" in block
    gate = code.index("RAISE other_gold_run")
    built = max(code.index("CREATE OR REPLACE TEMPORARY TABLE BT_FUND_CO"),
                code.index("CREATE OR REPLACE TEMPORARY TABLE BT_FUND_SEC"))
    listed = code.index("'STAGING.GOLD_13F_HOLDERS_BY_CUSIP', COUNT(DISTINCT run_id)")
    assert built < listed < gate < code.index("CREATE OR REPLACE TABLE BACKTEST_EVENT")


def test_inputs_cover_every_quarter_before_anything_is_built():
    code = _code(BACKTEST)
    cover = next(s for s in _statements(BACKTEST) if "TEMPORARY TABLE BT_INPUT_COVER AS" in s)
    flat = " ".join(cover.split())
    # every backtest quarter and the quarter before it
    assert "FROM (SELECT quarter FROM BT_QUARTER UNION SELECT prev_quarter FROM BT_QUARTER)" in flat
    assert "FROM INSIDERS.STAGING.ID_MAP GROUP BY quarter" in flat
    # DIM_SECURITY: versions valid on the quarter's first day, the same first day as 05 section 3
    q_start = "DATE_FROM_PARTS(LEFT(quarter, 4)::INT, (RIGHT(quarter, 1)::INT - 1) * 3 + 1, 1)"
    assert q_start in flat
    assert q_start.replace("(quarter", "(m.quarter") in " ".join(_code(MART_SQL).split())
    assert "LEFT JOIN DIM_SECURITY s ON s.valid_from <= qs.q_start AND s.valid_to > qs.q_start" in flat
    ids = _block(code, "missing_id_map")
    assert "WHERE id_map_rows = 0 OR dim_security_versions_valid = 0)) THEN RAISE missing_id_map" in ids
    # prices from the first entry day
    assert re.search(r"FROM FACT_DAILY_PRICE WHERE date <= \(SELECT MIN\(entry_date\) FROM BT_QUARTER\)\)\) THEN RAISE late_prices",
                     ids)
    # listed first, then enforced; after the quarters, before Gold is read and anything is written
    gate = max(code.index("RAISE missing_id_map"), code.index("RAISE late_prices"))
    assert code.index("CREATE OR REPLACE TEMPORARY TABLE BT_QUARTER") < code.index("BT_INPUT_COVER AS")
    assert code.index("SELECT * FROM BT_INPUT_COVER") < gate
    assert code.index("AS first_price_date") < gate
    assert gate < code.index("STAGING.GOLD_13F_FUND_BUYING g") < code.index("CREATE OR REPLACE TABLE BACKTEST_EVENT")


def _declared_codes(sql: str):
    return [int(c) for c in re.findall(r"\bEXCEPTION \((-\d+),", _code(sql))]


def test_every_error_code_is_declared_once():
    # 11 and 12 share the -201xx range; no code twice, none taken from another file in snowflake/.
    ours = _declared_codes(BACKTEST) + _declared_codes(REPORT)
    assert len(ours) == len(set(ours)), sorted(ours)
    assert all(-20199 <= c <= -20100 for c in ours), ours
    assert {-20101, -20102, -20103, -20104, -20105, -20106, -20107, -20108, -20109, -20110, -20113, -20114} == set(_declared_codes(BACKTEST))
    for path in (ROOT / "snowflake").glob("*.sql"):
        if path.name in ("11_backtest.sql", "12_backtest_report.sql"):
            continue
        assert not set(_declared_codes(path.read_text(encoding="utf-8"))) & set(ours), path.name


def test_known_limit_is_written_down():
    # Gold's eligibility rules (security class, D9) have no column, so 11 cannot check them (Tianrun 12/2).
    header = BACKTEST.split("USE ROLE TRANSFORMER;", 1)[0]
    assert "Known limit:" in header and "universe.require_cusip_check_digit" in header
    assert "has no column that says it applied the rule" not in header


DATA_MODEL = (ROOT / "docs" / "data_model.md").read_text(encoding="utf-8")


def _ddl_columns(table: str):
    body = re.search(rf"CREATE OR REPLACE TABLE {table} \((.*?)\n\) COMMENT", _code(BACKTEST), flags=re.S).group(1)
    cols = [line.split()[0].lower() for line in body.splitlines() if line.strip()]
    return [c for c in cols if c != "primary"]


def _documented_columns(table: str):
    section = re.search(rf"^#### `MART\.{table.lower()}`\n(.*?)(?=^#### )", DATA_MODEL, flags=re.S | re.M).group(1)
    return re.findall(r"^\| `(\w+)` \|", section, flags=re.M)


@pytest.mark.parametrize("table", ["BACKTEST_EVENT", "EVENT_RETURN"])
def test_data_model_documents_the_columns_11_builds(table):
    # Tianrun's 11/24 review item 3: docs/data_model.md is the contract the app (CLO-83) and MCP (CLO-85)
    # read, so its column list is the table 11 builds, same names, same order.
    ddl = _ddl_columns(table)
    assert len(ddl) > 15
    assert _documented_columns(table) == ddl
    section = re.search(rf"^#### `MART\.{table.lower()}`\n(.*?)(?=^#### )", DATA_MODEL, flags=re.S | re.M).group(1)
    pk = re.search(r"PRIMARY KEY \(([^)]*)\)", _code(BACKTEST)[_code(BACKTEST).index(f"TABLE {table} ("):]).group(1)
    assert f"**主键**：`({pk})`" in section


def test_data_model_return_status_values_are_11s():
    statuses = set(re.findall(r"THEN '(\w+)'", BACKTEST[BACKTEST.index("CREATE OR REPLACE TEMPORARY TABLE BT_EXIT AS"):
                                                      BACKTEST.index("CREATE OR REPLACE TEMPORARY TABLE BT_EXIT_EFF")]))
    statuses |= set(re.findall(r"ELSE '(\w+)' END AS return_status", BACKTEST))
    assert statuses == {"ok", "truncated", "no_price_after_entry", "window_not_available"}
    section = re.search(r"^#### `MART\.event_return`\n(.*?)(?=^#### )", DATA_MODEL, flags=re.S | re.M).group(1)
    for status in statuses:
        assert f"`{status}`" in section
    assert "no_entry_price" not in section


# ---------------------------------------------------------------------------------------------
# First Snowflake trial run (12/6): -20103 asked GOLD_13F_FUND_BUYING for the quarter before the first
# backtest quarter (2017Q4), which Gold never writes (spark/03_gold_13f.py NO_PREVIOUS: a quarter is
# written only with the quarter before it). Only GOLD_13F_HOLDERS_BY_CUSIP needs it.
# ---------------------------------------------------------------------------------------------
GOLD_NOTEBOOK = (ROOT / "spark" / "03_gold_13f.py").read_text(encoding="utf-8")


def test_gold_coverage_asks_fund_buying_only_for_backtest_quarters():
    assert "NO_PREVIOUS = gold.missing_previous_quarters(" in GOLD_NOTEBOOK   # the Gold rule the check follows
    block = _block(_code(BACKTEST), "missing_gold")
    both = "(SELECT quarter FROM BT_QUARTER UNION SELECT prev_quarter FROM BT_QUARTER)"
    company = block.index("NOT EXISTS (SELECT 1 FROM BT_FUND_CO g WHERE g.quarter = q.quarter)")
    cusip = block.index("NOT EXISTS (SELECT 1 FROM BT_FUND_SEC s WHERE s.quarter = q.quarter)")
    # FUND_BUYING: backtest quarters only; HOLDERS_BY_CUSIP: backtest quarters and the quarter before
    assert block.rindex("FROM BT_QUARTER q", 0, company) > block.rfind(both, 0, company)
    assert block.rindex(both, 0, cusip) > block.rindex("FROM BT_QUARTER q", 0, cusip)
    assert company < cusip
    assert "or the quarter before one has no rows in the fund-side CUSIP table" in _message("missing_gold")


def _bt_co() -> str:
    return " ".join(next(s for s in _statements(BACKTEST) if "TEMPORARY TABLE BT_CO AS" in s).split())


def test_first_quarter_holders_prev_falls_back_to_the_cusip_table():
    # A company not held now in the first backtest quarter has no Gold holders_prev and no Gold row last
    # quarter; without a fallback it would get 0 and drop out as prev_holders_lt_10, unlike every later
    # quarter (spec 2, D2: stocks funds sold out of stay in).
    co = _bt_co()
    assert ("COALESCE(gc.holders_prev, gp.holders, IFF(gq.quarter IS NULL, f.prev_max_cusip_holders, NULL), 0) "
            "AS n_holders_prev") in co
    # only for a quarter whose previous quarter is not in GOLD_13F_FUND_BUYING at all
    assert "gold_quarters AS ( SELECT DISTINCT quarter FROM BT_FUND_CO )" in co
    assert "LEFT JOIN gold_quarters gq ON gq.quarter = q.prev_quarter" in co
    # last quarter's eligible CUSIPs only (the same eligibility as prev_eligible)
    assert ("MAX(IFF(s.quarter = q.prev_quarter AND s.category_ok AND s.check_digit_ok, s.holders, NULL)) "
            "AS prev_max_cusip_holders") in co
    # flagged and counted in 7b
    assert "AS prev_holders_from_cusip_table" in co
    assert "c.prev_holders_from_cusip_table" in _code(BACKTEST)
    assert "FROM BT_ROWS WHERE prev_holders_from_cusip_table" in " ".join(_code(BACKTEST).split())


# ---------------------------------------------------------------------------------------------
# First Snowflake trial run (12/6), returns: dividing two tickers' adjusted closes gave +196,220,929x
# (MURF -> CDT); following DIM_SECURITY day by day mixed two companies (42330P107: HLX / HOS).
# ---------------------------------------------------------------------------------------------

def _statement(name: str) -> str:
    return " ".join(next(s for s in _statements(BACKTEST) if f"TEMPORARY TABLE {name} AS" in s).split())


def test_return_is_chain_linked_across_a_ticker_change():
    growth = _statement("BT_GROWTH")
    assert "EXP(SUM(LN(IFF(price_ticker = prev_ticker, close_adj_usd / prev_close, 1))) OVER (PARTITION BY quarter, cusip ORDER BY date ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW)) AS growth" in growth
    # the entry close is the first point of the series
    assert "SELECT e.quarter, e.cusip, q.entry_date, e.entry_price_usd, e.entry_ticker FROM BT_CAND_ENTRY e" in growth
    code = " ".join(_code(BACKTEST).split())
    assert "gz.growth - 1 AS stock_return" in code
    assert "(gz.growth - 1) - (bx.bench_exit_usd / be.close_adj_usd - 1) AS excess_return" in code
    assert "LEFT JOIN BT_GROWTH gz ON gz.quarter = e.quarter AND gz.cusip = e.price_cusip AND gz.date = e.eff_exit_date" in code
    assert "/ e.entry_price_usd" not in code   # no ratio of two closes that may come from two tickers


def test_series_stays_on_the_entry_ticker_until_its_last_close():
    series = _statement("BT_SERIES")
    assert "JOIN FACT_DAILY_PRICE px ON px.ticker = u.entry_ticker AND px.close_adj_usd > 0" in series
    assert "COALESCE(MAX(f.date), u.entry_date) AS last_first_date" in series
    assert "t.price_ticker <> fe.entry_ticker" in series
    assert "px.date > fe.last_first_date AND px.date <= fe.last_exit_date" in series


def test_entry_ticker_is_the_one_known_at_the_end_of_the_signal_quarter_first():
    entry = _statement("BT_CAND_ENTRY")
    order = entry[entry.index("ORDER BY"):]
    assert order.index("(q.q_end >= t.valid_from AND q.q_end < t.valid_to) DESC") \
        < order.index("(q.entry_date >= t.valid_from AND q.entry_date < t.valid_to) DESC")


def test_a_zero_close_is_a_missing_close():
    for name in ("BT_CAND_ENTRY", "BT_SERIES"):
        stmt = _statement(name)
        assert "close_adj_usd > 0" in stmt and "close_adj_usd IS NOT NULL" not in stmt


def test_series_ends_at_a_gap_longer_than_the_exit_lookback():
    # GPOR 2020Q3: old shares stop 2020-11-25, the ticker returns 2021-05-17 for the post-bankruptcy
    # shares (spec 5.4); read as +402x before. A gap uses the config's lookback, no new constant.
    series = _statement("BT_SERIES")
    gap = "SUM(IFF(g.trading_day_seq - g.prev_seq > p.exit_price_lookback_days + 1, 1, 0))"
    assert series.count(gap) == 2   # the entry ticker's run, then the whole series
    assert "COALESCE(LAG(f.trading_day_seq) OVER (PARTITION BY f.quarter, f.cusip ORDER BY f.date), f.entry_seq) AS prev_seq" in series
    assert "COALESCE(LAG(a.trading_day_seq) OVER (PARTITION BY a.quarter, a.cusip ORDER BY a.date), q.entry_seq) AS prev_seq" in series
    assert series.count("WHERE gaps = 0") == 2
    # the switch to another ticker starts after the entry ticker's last close before its first gap
    assert series.index("first_ticker AS (") < series.index("first_end AS (") < series.index("later AS (")


# ---------------------------------------------------------------------------------------------
# Fallback (c) (P9-6): the fund side from MART.FACT_FUND_HOLDING instead of Gold, chosen by the
# session variable BT_FUND_SOURCE (not set = gold). Gold stays the default, so switching on 12/8 is
# one SET; a typo stops the run; the fallback counts holders the way Gold does (D10 v4 rule A,
# shares > 0, each quarter mapped with its own id_map); both sources fill the same two tables, so
# everything after section 2 is the same SQL.
# ---------------------------------------------------------------------------------------------

def _split_top(text: str):
    """Split on commas that are not inside parentheses or string literals."""
    parts, depth, quote, cur = [], 0, False, []
    for ch in text:
        if ch == "'":
            quote = not quote
        elif not quote and ch == "(":
            depth += 1
        elif not quote and ch == ")":
            depth -= 1
        if ch == "," and depth == 0 and not quote:
            parts.append("".join(cur).strip())
            cur = []
        else:
            cur.append(ch)
    if "".join(cur).strip():
        parts.append("".join(cur).strip())
    return parts


def _top_level_from(text: str) -> int:
    """Index of the first FROM of the SELECT itself, not of a subquery."""
    depth = 0
    for m in re.finditer(r"\(|\)|\bFROM\b", text):
        tok = m.group(0)
        if tok == "(":
            depth += 1
        elif tok == ")":
            depth -= 1
        elif depth == 0:
            return m.start()
    raise AssertionError("no top-level FROM")


def _select_items(stmt: str):
    body = stmt[stmt.index("SELECT") + len("SELECT"):]
    return _split_top(body[:_top_level_from(body)])


def _alias(item: str) -> str:
    m = re.search(r"\bAS\s+([a-z_0-9]+)\s*$", item, re.I)
    if m:
        return m.group(1).lower()
    return re.split(r"[.\s]", item.strip())[-1].lower()


def _fund_side_block() -> str:
    code = _code(BACKTEST)
    start = code.index("IF (src = 'gold') THEN")
    return code[start:code.index("$$;", start)]


def _branches():
    block = _fund_side_block()
    split = block.index("RETURN 'fund side from Gold'")
    return block[:split], block[split:]


def _create(branch: str, table: str) -> str:
    stmts = [s for s in branch.split(";") if f"TEMPORARY TABLE {table} AS" in s]
    assert len(stmts) == 1, f"expected one CREATE of {table}"
    return stmts[0]


def test_fund_source_switch_defaults_to_gold():
    code = _code(BACKTEST)
    # GETVARIABLE gives NULL for a variable never SET; $BT_FUND_SOURCE would be an error when unset.
    assert "COALESCE(GETVARIABLE('BT_FUND_SOURCE'), 'gold')" in code
    assert "$BT_FUND_SOURCE" not in code
    # the one line to run on 12/8 is written in the header, and it names the accepted value
    assert "SET BT_FUND_SOURCE = 'fact_fund_holding';" in BACKTEST


def test_fund_source_must_be_one_of_the_two():
    code = " ".join(_code(BACKTEST).split())
    assert "WHERE fund_source IN ('gold', 'fact_fund_holding')" in code
    message = re.search(r"other_fund_source\s+EXCEPTION \(-20113, '((?:[^']|'')*)'\)", BACKTEST).group(1)
    assert "fact_fund_holding" in message and "P9-6" in message
    # before anything is read for the fund side, and before any MART table is written
    gate = code.index("RAISE other_fund_source")
    assert gate < code.index("INFORMATION_SCHEMA.COLUMNS") < code.index("STAGING.GOLD_13F_FUND_BUYING g")
    assert gate < code.index("MART.FACT_FUND_HOLDING h") < code.index("CREATE OR REPLACE TABLE BACKTEST_EVENT")


def test_gold_is_not_read_in_fallback_mode():
    # Gold's tables need not exist with fact_fund_holding: -20104 returns before it looks for them,
    # and both reads of Gold are inside the gold branch of section 2.
    code = " ".join(_code(BACKTEST).split())
    block = code[code.index("no_holders_rule EXCEPTION"):]
    assert block.index("IF (src <> 'gold') THEN RETURN") < block.index("INFORMATION_SCHEMA.COLUMNS")
    gold, ffh = _branches()
    assert code.count("STAGING.GOLD_13F_FUND_BUYING g") == 1 and "STAGING.GOLD_13F_FUND_BUYING g" in gold
    assert code.count("STAGING.GOLD_13F_HOLDERS_BY_CUSIP h") == 1 and "STAGING.GOLD_13F_HOLDERS_BY_CUSIP h" in gold
    assert "GOLD_13F" not in ffh
    assert "FACT_FUND_HOLDING" not in gold


@pytest.mark.parametrize("table", ["BT_FUND_CO", "BT_FUND_SEC"])
def test_both_sources_fill_the_same_columns(table):
    gold, ffh = _branches()
    cols_gold = [_alias(i) for i in _select_items(_create(gold, table))]
    cols_ffh = [_alias(i) for i in _select_items(_create(ffh, table))]
    assert cols_gold == cols_ffh


def test_fallback_counts_holders_like_gold():
    _, ffh = _branches()
    sec, co = _create(ffh, "BT_FUND_SEC"), _create(ffh, "BT_FUND_CO")
    for stmt in (sec, co):
        # 13F rows with 0 shares are not holders (v5, CLO-119; -20102 lets only true through)
        assert re.search(r"\bh\.shares > 0\b", stmt)
        # distinct fund CIKs, not rows (one fund can report a CUSIP on several rows)
        assert "COUNT(DISTINCT h.fund_cik)" in stmt
    # D10 v4 rule A: per company over its eligible CUSIPs only, grouped by company, not by CUSIP
    assert "m.category_ok AND m.check_digit_ok" in co
    assert re.search(r"GROUP BY m\.quarter, m\.issuer_cik\s*$", co.strip())
    # the rule it implements is the one the config names (and -20105 compares it again)
    rule = re.search(r"'([a-z_]+)'::VARCHAR AS holders_rule", co).group(1)
    assert rule == CONFIG["universe"]["multi_class"]["holders"]
    # holders_prev comes from last quarter's own row (spec 3.2, linked by CIK), not a stored number
    assert "NULL::INT AS holders_prev" in co


def test_fallback_maps_each_quarter_with_its_own_id_map():
    # spec 2 / D10: last quarter's holdings are mapped with last quarter's id_map. DIM_SECURITY's
    # version valid on the quarter's period end, valid_to exclusive (05_mart.sql).
    _, ffh = _branches()
    m = " ".join(_create(ffh, "BT_FFH_MAP").split())
    assert "MAX(d.date) AS period_end" in m
    assert "qs.period_end >= s.valid_from AND qs.period_end < s.valid_to" in m
    assert "WHERE s.issuer_cik IS NOT NULL" in m
    # and the run stops when a quarter has no id_map of its own (-20114)
    code = " ".join(_code(BACKTEST).split())
    assert "RAISE missing_id_map" in code
    check = code[code.index("missing_id_map EXCEPTION"):]
    assert "src = 'fact_fund_holding'" in check and "INSIDERS.STAGING.ID_MAP m WHERE m.quarter = q.quarter" in check
    assert code.index("RAISE missing_id_map") < code.index("CREATE OR REPLACE TABLE BACKTEST_EVENT")


def _gold_module():
    import importlib.util
    import sys

    name = "gold_13f_for_backtest_test"
    if name not in sys.modules:   # dataclasses look their module up in sys.modules
        spec = importlib.util.spec_from_file_location(name, ROOT / "spark" / "jobs" / "gold_13f.py")
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        spec.loader.exec_module(module)
    return sys.modules[name]


def test_fallback_title_rule_is_golds():
    # 'unknown' securities: the same token rule as Gold's title_looks_non_common (UNITED STATES STL
    # stays common), not 06's substring rule.
    _, ffh = _branches()
    m = _create(ffh, "BT_FFH_MAP")
    regex = re.search(r"REGEXP_INSTR\(UPPER\(s\.title_13f\), '([^']*)'\)", m).group(1)
    assert regex == _gold_module().non_common_title_regex()


def test_fallback_eligibility_reads_the_config():
    _, ffh = _branches()
    m = _create(ffh, "BT_FFH_MAP")
    assert "ARRAY_CONTAINS(s.category::VARIANT, p.security_categories)" in m
    assert "p.include_unknown_if_mapped AND s.category = 'unknown'" in m
    # D9: DIM_SECURITY.check_digit_ok is still NULL from 05, so the id_map's own flag is used
    assert "p.require_cusip_check_digit AND COALESCE(s.check_digit_ok, m.check_digit_ok, TRUE) = FALSE" in m


def test_backtest_event_records_the_fund_source():
    code = _code(BACKTEST)
    ddl = code[code.index("CREATE OR REPLACE TABLE BACKTEST_EVENT ("):]
    ddl = ddl[ddl.index("(") + 1:ddl.index(") COMMENT")]
    columns = [c.split()[0].lower() for c in _split_top(ddl) if not c.startswith("PRIMARY KEY")]
    insert = code[code.index("INSERT INTO BACKTEST_EVENT"):]
    insert = insert[:insert.index("FROM BT_ROWS r")]
    items = _split_top(insert[insert.index("SELECT") + len("SELECT"):])
    # INSERT ... SELECT is by position: same number, and fund_source in the same place
    assert len(items) == len(columns)
    assert items[columns.index("fund_source")] == "r.fund_source"
    assert "LISTAGG(DISTINCT fund_source, ',') AS fund_source" in _code(REPORT)
