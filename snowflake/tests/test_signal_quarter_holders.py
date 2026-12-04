"""CLO-119: 06_signal_quarter.sql counts holders only on 13F rows with shares > 0, read from the config.

The SQL cannot run offline, so these pin what can be read from the text: config/signals.yaml names
the rule (fund_buying.require_positive_shares, a boolean); SQ_HOLDERS applies it through the config,
not as a constant; and a config without the key (or with a non-boolean) stops the run before any row
of SIGNAL_COMPANY_QUARTER is deleted or written. FACT_FUND_HOLDING keeps the 0-share rows (05 is not
changed), so the condition must sit where holders are counted.
"""
import re
from pathlib import Path

import pytest

yaml = pytest.importorskip("yaml")

ROOT = Path(__file__).resolve().parents[2]
CONFIG = yaml.safe_load((ROOT / "config" / "signals.yaml").read_text(encoding="utf-8"))
SIGNAL_SQL = (ROOT / "snowflake" / "06_signal_quarter.sql").read_text(encoding="utf-8")
MART_SQL = (ROOT / "snowflake" / "05_mart.sql").read_text(encoding="utf-8")

KEY = "p.c:fund_buying:require_positive_shares"


def _code(sql: str) -> str:
    """The SQL without -- comments, whitespace runs collapsed to one space."""
    text = "\n".join(line.split("--", 1)[0] for line in sql.splitlines())
    return re.sub(r"\s+", " ", text)


def _statement(code: str, head: str) -> str:
    start = code.index(head)
    return code[start:code.index(";", start)]


def test_yaml_names_the_positive_shares_rule():
    rule = CONFIG["fund_buying"]["require_positive_shares"]
    assert rule is True                      # a boolean, not the string 'true' (06 checks IS_BOOLEAN)
    # A new rule under the same version would be refused by 03_signal_config.py once v4 is loaded;
    # the rule changed the holder count, so the version moved (v4 -> v5, CLO-119).
    assert CONFIG["version"] >= 5


def test_sq_holders_counts_positive_shares_from_the_config():
    holders = _statement(_code(SIGNAL_SQL), "CREATE OR REPLACE TEMPORARY TABLE SQ_HOLDERS AS")
    assert "COUNT(DISTINCT h.fund_cik) AS n_holders" in holders
    assert "FROM FACT_FUND_HOLDING h CROSS JOIN SQ_PARAMS p" in holders
    assert f"AND (h.shares > 0 OR NOT {KEY}::BOOLEAN)" in holders


def test_shares_condition_is_not_hard_coded_elsewhere():
    # The only place 06 filters on shares is the config-driven one in SQ_HOLDERS.
    code = _code(SIGNAL_SQL)
    assert len(re.findall(r"\bshares\s*>\s*0", code)) == 1


def test_missing_or_unknown_value_stops_before_any_write():
    code = _code(SIGNAL_SQL)
    check = code.index("positive_shares_unknown EXCEPTION (-20007")
    block = code[check:code.index("$$;", check)]
    # NULL (key missing) and non-booleans both count as bad: no default rule.
    assert f"NOT IFNULL(IS_BOOLEAN({KEY}), FALSE)" in block
    assert "RAISE positive_shares_unknown" in block
    assert check < code.index("DELETE FROM SIGNAL_COMPANY_QUARTER")
    assert check < code.index("CREATE OR REPLACE TEMPORARY TABLE SQ_HOLDERS")
    assert check > code.index("CREATE OR REPLACE TEMPORARY TABLE SQ_PARAMS")


def test_error_code_is_not_used_by_another_file():
    others = [p for p in (ROOT / "snowflake").glob("*.sql") if p.name != "06_signal_quarter.sql"]
    assert not any("(-20007," in p.read_text(encoding="utf-8") for p in others)


def test_fact_fund_holding_keeps_zero_share_rows():
    # CLO-119 option A: the rule lives where holders are counted, not in 05's fact build.
    fact = _statement(_code(MART_SQL), "CREATE OR REPLACE TEMPORARY TABLE FACT_FUND_HOLDING_NEW AS")
    assert "require_positive_shares" not in fact
    assert not re.search(r"SSHPRNAMT\s*>\s*0|shares\s*>\s*0", fact)
