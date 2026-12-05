"""CLO-119: 06_signal_quarter.sql counts holders only on 13F rows with shares > 0, read from the config.

The SQL cannot run offline, so these pin what can be read from the text: config/signals.yaml names
the rule (fund_buying.require_positive_shares, a boolean); SQ_HOLDERS applies it through the config,
not as a constant; and the check -20007 runs before any row of SIGNAL_COMPANY_QUARTER is deleted or
written. FACT_FUND_HOLDING keeps the 0-share rows (05 is not changed), so the condition must sit where
holders are counted.

Old configs (Frank, 12/4): version <= 4 without the key is read as the old rule (0-share rows count);
from version 5 the key must be true or false, or -20007 stops the run; a key that is there but not a
boolean stops the run at any version. To test those cases, the two conditions are taken from the SQL
text as written and evaluated by a small model of Snowflake's three-valued logic (_Sql below), with
the config value missing (SQL NULL), a JSON null, a string, a number, or a boolean.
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
    # The rule is read from the config, its default from the config version: no constant.
    assert KEY in _holders_condition() and "p.config_version" in _holders_condition()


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


# ---------------------------------------------------------------------------------------------
# Old configs: the two conditions, evaluated case by case.
# ---------------------------------------------------------------------------------------------
MISSING = None                  # key not in the config: the VARIANT path gives SQL NULL
JSON_NULL = object()            # key written as null: a VARIANT null, which IS NULL does not catch


class _Sql:
    """Evaluates the small SQL expressions used here, with Snowflake's three-valued logic (None = NULL).

    Grammar: OR / AND / NOT, comparisons (> >= < <= =), IS [NOT] NULL, parentheses, integers,
    TRUE / FALSE, column names, and the functions IFNULL, COALESCE, IS_BOOLEAN, AS_BOOLEAN. Anything
    else raises, so a rewrite of the SQL that this model does not cover fails the test loudly.
    """

    TOKEN = re.compile(r"\s*(<=|>=|<>|[(),=<>]|\d+|[A-Za-z_][\w.:]*)")

    def __init__(self, text: str, env: dict):
        self.tokens, pos = [], 0
        text = text.strip()
        while pos < len(text):
            m = self.TOKEN.match(text, pos)
            assert m, f"cannot read SQL at {text[pos:]!r}"
            self.tokens.append(m.group(1))
            pos = m.end()
        self.i, self.env = 0, env

    def value(self):
        v = self._or()
        assert self.i == len(self.tokens), f"unread SQL: {self.tokens[self.i:]}"
        return v

    def _peek(self):
        return self.tokens[self.i].upper() if self.i < len(self.tokens) else None

    def _take(self, expected=None):
        tok = self.tokens[self.i]
        assert expected is None or tok.upper() == expected, f"expected {expected}, got {tok}"
        self.i += 1
        return tok

    def _or(self):
        v = self._and()
        while self._peek() == "OR":
            self._take()
            w = self._and()
            v = True if (v is True or w is True) else (None if (v is None or w is None) else False)
        return v

    def _and(self):
        v = self._not()
        while self._peek() == "AND":
            self._take()
            w = self._not()
            v = False if (v is False or w is False) else (None if (v is None or w is None) else True)
        return v

    def _not(self):
        if self._peek() == "NOT":
            self._take()
            v = self._not()
            return None if v is None else not v
        return self._compare()

    def _compare(self):
        left = self._primary()
        op = self._peek()
        if op == "IS":
            self._take()
            negate = self._peek() == "NOT"
            if negate:
                self._take()
            self._take("NULL")
            return (left is not None) if negate else (left is None)
        if op in (">", ">=", "<", "<=", "=", "<>"):
            self._take()
            right = self._primary()
            if left is None or right is None:
                return None
            assert all(isinstance(x, int) and not isinstance(x, bool) for x in (left, right))
            return {">": left > right, ">=": left >= right, "<": left < right,
                    "<=": left <= right, "=": left == right, "<>": left != right}[op]
        return left

    def _primary(self):
        tok = self._take()
        up = tok.upper()
        if tok == "(":
            v = self._or()
            self._take(")")
            return v
        if tok.isdigit():
            return int(tok)
        if up in ("TRUE", "FALSE"):
            return up == "TRUE"
        if up in ("IFNULL", "COALESCE", "IS_BOOLEAN", "AS_BOOLEAN"):
            self._take("(")
            args = [self._or()]
            while self._peek() == ",":
                self._take()
                args.append(self._or())
            self._take(")")
            if up in ("IFNULL", "COALESCE"):
                return next((a for a in args if a is not None), None)
            (arg,) = args
            if arg is None:
                return None                         # SQL NULL in, NULL out
            is_bool = isinstance(arg, bool)
            if up == "IS_BOOLEAN":
                return is_bool                      # a JSON null, a string or a number: FALSE
            return arg if is_bool else None         # AS_BOOLEAN: NULL unless it holds a boolean
        assert tok in self.env, f"unknown name {tok}"
        return self.env[tok]


def _check_condition() -> str:
    """The WHERE of check -20007: a config row is bad when this is TRUE."""
    code = _code(SIGNAL_SQL)
    start = code.index("positive_shares_unknown EXCEPTION (-20007")
    block = code[start:code.index("$$;", start)]
    where = block.index("FROM SQ_PARAMS p WHERE ") + len("FROM SQ_PARAMS p WHERE ")
    return block[where:block.index("); IF (n_bad > 0)", where)]


def _holders_condition() -> str:
    """The part of SQ_HOLDERS' WHERE that decides whether a row of the quarter counts."""
    holders = _statement(_code(SIGNAL_SQL), "CREATE OR REPLACE TEMPORARY TABLE SQ_HOLDERS AS")
    head = "WHERE h.quarter IN (p.quarter, p.prev_quarter) AND "
    return holders[holders.index(head) + len(head):holders.index(" GROUP BY")]


def _stops(version, value) -> bool:
    env = {"p.config_version": version, KEY: value}
    return _Sql(_check_condition(), env).value() is True


def _row_counts(version, value, shares) -> bool:
    env = {"p.config_version": version, KEY: value, "h.shares": shares}
    return _Sql(_holders_condition(), env).value() is True


# (config version, value of fund_buying.require_positive_shares, -20007 stops?, 0-share row counts?)
CASES = [
    (3, MISSING, False, True),       # v3 (the latest in OPS.SIGNAL_CONFIG): old rule, as before CLO-119
    (4, MISSING, False, True),
    (4, False, False, True),         # a v4 that names the key is read as written
    (4, True, False, False),
    (4, "true", True, None),         # there but not a boolean: stops at any version
    (4, JSON_NULL, True, None),
    (5, MISSING, True, None),        # from v5 the key must be named
    (6, MISSING, True, None),
    (5, "true", True, None),
    (5, 1, True, None),
    (5, JSON_NULL, True, None),
    (5, True, False, False),         # config/signals.yaml v5
    (5, False, False, True),
]


@pytest.mark.parametrize("version, value, stops, zero_counts", CASES)
def test_old_and_new_configs(version, value, stops, zero_counts):
    assert _stops(version, value) is stops
    if not stops:
        assert _row_counts(version, value, 0) is zero_counts
        assert _row_counts(version, value, 100) is True      # a row with shares counts either way


def test_the_repo_config_passes_the_check_and_filters_zero_shares():
    rule = CONFIG["fund_buying"]["require_positive_shares"]
    assert not _stops(CONFIG["version"], rule)
    assert not _row_counts(CONFIG["version"], rule, 0)


def test_the_sql_model_reads_null_logic_like_snowflake():
    # Guards for the model itself: NULL is neither true nor false, and a JSON null is not SQL NULL.
    assert _Sql("NOT (h.shares > 0)", {"h.shares": None}).value() is None
    assert _Sql("h.shares > 0 OR TRUE", {"h.shares": None}).value() is True
    assert _Sql("h.shares > 0 AND FALSE", {"h.shares": None}).value() is False
    assert _Sql("x IS NULL", {"x": JSON_NULL}).value() is False
    assert _Sql("IFNULL(IS_BOOLEAN(x), FALSE)", {"x": None}).value() is False
    assert _Sql("COALESCE(AS_BOOLEAN(x), 4 >= 5)", {"x": "true"}).value() is False
