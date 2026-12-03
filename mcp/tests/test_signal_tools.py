"""CLO-85: the MCP server's SQL guard and its three tools, run against a faked cursor (no Snowflake)."""
import re
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

import signal_tools as T

ROOT = Path(__file__).resolve().parents[2]


# ---------------------------------------------------------------- a faked Snowflake connection
class FakeCursor:
    def __init__(self, db):
        self.db, self.description, self.sfqid, self._rows = db, None, None, []

    def execute(self, sql, params=None):
        self.db.calls.append((sql, params))
        columns, rows = self.db.answer(sql)
        self.description = [(c.upper(), None) for c in columns]
        self._rows = list(rows)
        self.sfqid = f"query-{len(self.db.calls)}"

    def fetchmany(self, n):
        self.db.fetch_sizes.append(n)
        return self._rows[:n]

    def fetchone(self):
        return self._rows[0] if self._rows else None

    def close(self):
        self.db.closed += 1


class FakeConnection:
    """Answers each statement with the first (pattern, columns, rows) whose pattern is in the SQL."""

    def __init__(self, answers):
        self.answers, self.calls, self.fetch_sizes, self.closed = answers, [], [], 0

    def cursor(self):
        return FakeCursor(self)

    def answer(self, sql):
        for pattern, columns, rows in self.answers:
            if re.search(pattern, sql):
                return columns, rows
        raise AssertionError(f"unexpected SQL: {sql[:80]}")


def runner(answers):
    conn = FakeConnection(answers)
    return T.connection_runner(lambda: conn), conn


# ---------------------------------------------------------------- the SQL guard (run_readonly_sql)
@pytest.mark.parametrize("sql", [
    "SELECT 1",
    "select 1;",
    "  SELECT 1 ;  ",
    "WITH x AS (SELECT 1 AS a) SELECT a FROM x",
    "-- a note first\nSELECT 1",
    "SELECT 1 /* DROP TABLE t */",
    "SELECT 'a;b' AS s",
    "SELECT 'DROP TABLE x; DELETE FROM y' AS s",
    "SELECT 'it''s; INSERT' AS s",
    "SELECT 'it\\'s; INSERT' AS s",
    "SELECT $$; DELETE FROM t$$ AS s",
    'SELECT "UPDATE" FROM t',
    "SELECT transaction_code, last_update, putcall FROM t",
    "SELECT * FROM t WHERE name LIKE 'A%' ORDER BY name DESC",
    "SELECT 'http://x//y' AS url",
    # a$$ is a name, not the start of a $$ string
    "SELECT 1 AS a$$",
    "SELECT a$b, _x$ FROM t",
    # Claude looks up column names here; these views are filtered by role
    "SELECT column_name, data_type FROM INSIDERS.INFORMATION_SCHEMA.COLUMNS WHERE table_schema = 'MART'",
    "SELECT table_name FROM INSIDERS.INFORMATION_SCHEMA.TABLES WHERE table_schema = 'MART'",
    # strings may mention what the name check refuses
    "SELECT 'a@b.com' AS s, 'QUERY_HISTORY' AS q, $$RESULT_SCAN SYSTEM$X$$ AS r",
    # table functions that take no name from a string stay allowed (Frank's review, 12/2)
    "SELECT f.value FROM INSIDERS.MART.DIM_DATE d, TABLE(FLATTEN(INPUT => ARRAY_CONSTRUCT(1, 2))) f",
    "SELECT SEQ4() AS n FROM TABLE(GENERATOR(ROWCOUNT => 3))",
    "SELECT 1 FROM TABLE ( FLATTEN(INPUT => PARSE_JSON('[1]')) )",
])
def test_guard_accepts_one_read_only_statement(sql):
    T.check_readonly(sql)


@pytest.mark.parametrize("sql", [
    "", "   ", ";", "-- only a comment", "/* only */",
    "SELECT 1; SELECT 2",
    "SELECT 1; DROP TABLE t",
    "select 1 ; ;",
    "SELECT 1 -- note\n; DROP TABLE t",
    "SELECT 1 // note\n; DROP TABLE t",
    "DELETE FROM t",
    "INSERT INTO t VALUES (1)",
    "UPDATE t SET a = 1",
    "MERGE INTO t USING s ON t.a = s.a WHEN MATCHED THEN DELETE",
    "CREATE TABLE t AS SELECT 1",
    "CREATE OR REPLACE VIEW v AS SELECT 1",
    "WITH x AS (SELECT 1) DELETE FROM t",
    "WITH x AS (SELECT 1) INSERT INTO t SELECT * FROM x",
    "/* hide */ DROP TABLE t",
    "TRUNCATE TABLE t",
    "ALTER SESSION SET QUERY_TAG = 'x'",
    "SHOW TABLES",
    "DESCRIBE TABLE t",
    "EXPLAIN SELECT 1",
    "USE ROLE ACCOUNTADMIN",
    "USE SECONDARY ROLES ALL",
    "SET x = 1",
    "CALL p()",
    "EXECUTE IMMEDIATE 'DROP TABLE t'",
    "GRANT ROLE AGENT TO USER u",
    "COPY INTO t FROM @s",
    "BEGIN",
    "COMMIT",
    "SELECT SYSTEM$CANCEL_ALL_QUERIES(1)",
    # Frank's review of PR #70 (12/1): $$ after a name character is part of the name, and a quoted
    # name still calls the function
    "SELECT 1 AS a$$, SYSTEM$TYPEOF(1) AS b$$",
    'SELECT "SYSTEM$TYPEOF"(1)',
    "SELECT 1 AS a$$; DROP TABLE t; SELECT 2 AS b$$",
    "SELECT 1 AS a$$, 2 AS b$$; SELECT 3",
    # these follow the user, not the AGENT role
    "SELECT * FROM TABLE(INSIDERS.INFORMATION_SCHEMA.QUERY_HISTORY())",
    "SELECT query_text FROM TABLE(information_schema.query_history_by_user()) LIMIT 5",
    'SELECT * FROM TABLE(INFORMATION_SCHEMA."QUERY_HISTORY"())',
    "SELECT * FROM TABLE(INFORMATION_SCHEMA.LOGIN_HISTORY())",
    "SELECT * FROM TABLE(INFORMATION_SCHEMA.COPY_HISTORY(TABLE_NAME => 'T', START_TIME => CURRENT_DATE))",
    "SELECT * FROM SNOWFLAKE.ACCOUNT_USAGE.QUERY_HISTORY",
    "SELECT * FROM TABLE(RESULT_SCAN('01b8c2d4-0000-0000-0000-000000000000'))",
    "SELECT * FROM TABLE(result_scan(LAST_QUERY_ID()))",
    "SELECT * FROM TABLE(\"RESULT_SCAN\"('x'))",
    "SELECT 1 AS a$$, * FROM TABLE(RESULT_SCAN('x')) AS b$$",
    "SELECT $1 FROM @~",
    "SELECT $1 FROM @%fact_insider_txn",
    "SELECT $1 FROM @INSIDERS.RAW.SEC_STAGE (FILE_FORMAT => 'f')",
    # Frank's review of PR #70 (12/2): IDENTIFIER and TABLE('...') take a name from a string
    "SELECT IDENTIFIER('SYSTEM$TYPEOF')(1)",
    "SELECT * FROM TABLE(IDENTIFIER('INFORMATION_SCHEMA.QUERY_HISTORY')())",
    "SELECT * FROM TABLE(IDENTIFIER('RESULT_SCAN')('<id>'))",
    "SELECT * FROM TABLE('SNOWFLAKE.ACCOUNT_USAGE.QUERY_HISTORY')",
    "SELECT * FROM TABLE ( $$X$$ )",
    "SELECT * FROM TABLE(/*c*/'X')",
    "SELECT \"IDENTIFIER\"('X')",
    "SELECT * FROM identifier($$INSIDERS.STAGING.FILING$$)",
    "SELECT 1 /* unterminated",
    "SELECT 'unterminated",
    'SELECT "unterminated',
    "SELECT $$unterminated",
])
def test_guard_refuses(sql):
    with pytest.raises(ValueError):
        T.check_readonly(sql)


@pytest.mark.parametrize("bad", [None, 1, b"SELECT 1"])
def test_guard_refuses_non_strings(bad):
    with pytest.raises(ValueError):
        T.check_readonly(bad)


def test_guard_runs_the_statement_without_comments_or_trailing_semicolon():
    assert T.check_readonly("SELECT 1 -- hi\n;") == "SELECT 1"
    assert T.check_readonly("/* note */ SELECT 'a -- b' AS s;") == "SELECT 'a -- b' AS s"


def test_guard_error_names_the_keyword():
    with pytest.raises(ValueError, match="'DELETE' is not allowed"):
        T.check_readonly("WITH x AS (SELECT 1) DELETE FROM t")
    with pytest.raises(ValueError, match="only one statement"):
        T.check_readonly("SELECT 1; SELECT 2")
    with pytest.raises(ValueError, match=r"'SYSTEM\$' is not allowed"):
        T.check_readonly('SELECT "SYSTEM$TYPEOF"(1)')
    with pytest.raises(ValueError, match="'QUERY_HISTORY' is not allowed"):
        T.check_readonly("SELECT * FROM TABLE(INSIDERS.INFORMATION_SCHEMA.QUERY_HISTORY())")
    with pytest.raises(ValueError, match="'@' is not allowed"):
        T.check_readonly("SELECT $1 FROM @~")
    with pytest.raises(ValueError, match="'IDENTIFIER' is not allowed.*take a name from a string"):
        T.check_readonly("SELECT IDENTIFIER('SYSTEM$TYPEOF')(1)")
    with pytest.raises(ValueError, match=r"'TABLE\(''' is not allowed"):
        T.check_readonly("SELECT * FROM TABLE('SNOWFLAKE.ACCOUNT_USAGE.QUERY_HISTORY')")


def test_scan_keeps_quoted_names_only_for_the_name_check():
    code, names, clean = T._scan("SELECT \"SYSTEM$X\"(1), '@~' AS s, a$$ -- c")
    assert code == "SELECT \"\"(1), '' AS s, a$$  "
    assert names == "SELECT \"SYSTEM$X\"(1), '' AS s, a$$  "
    assert clean == "SELECT \"SYSTEM$X\"(1), '@~' AS s, a$$  "


# ---------------------------------------------------------------- row limit
def test_sql_tool_caps_rows_and_says_it_was_cut():
    run, conn = runner([("FROM t", ["a"], [[i] for i in range(600)])])
    res = T.run_readonly_sql(run, "SELECT a FROM t", max_rows=10_000)
    assert res["row_count"] == T.MAX_ROWS and res["truncated"] is True
    assert conn.fetch_sizes == [T.MAX_ROWS + 1]      # never pulls more than one row past the cap


def test_sql_tool_row_limit_bounds():
    run, conn = runner([("FROM t", ["a"], [[1], [2], [3]])])
    assert T.run_readonly_sql(run, "SELECT a FROM t", max_rows=0)["row_count"] == 1
    res = T.run_readonly_sql(run, "SELECT a FROM t", max_rows=3)
    assert res["row_count"] == 3 and res["truncated"] is False


def test_sql_tool_runs_the_checked_statement_without_binds():
    run, conn = runner([("FROM t", ["a"], [[1]])])
    res = T.run_readonly_sql(run, "-- why\nSELECT a FROM t WHERE b LIKE 'x%';")
    assert conn.calls == [("SELECT a FROM t WHERE b LIKE 'x%'", None)]
    assert res["columns"] == ["a"] and res["query_id"] == "query-1" and conn.closed == 1


def test_sql_tool_refuses_before_touching_snowflake():
    run, conn = runner([])
    with pytest.raises(ValueError):
        T.run_readonly_sql(run, "DROP TABLE INSIDERS.MART.DIM_DATE")
    assert conn.calls == []


def test_clean_values():
    assert T._clean(Decimal("12")) == 12 and isinstance(T._clean(Decimal("12")), int)
    assert T._clean(Decimal("0.25")) == 0.25
    assert T._clean(date(2025, 11, 14)) == "2025-11-14"
    assert T._clean(b"abc") == "<3 bytes>"


# ---------------------------------------------------------------- tool 1: flagged_companies
SUMMARY_COLUMNS = ["n_candidates", "n_universe", "n_sell_buy", "n_sell_nobuy", "n_nosell_buy",
                   "n_nosell_nobuy", "event_date", "config_version"]
COMPANY_COLUMNS = ["issuer_cik", "ticker", "company_name", "n_insider_sellers", "insider_signal_date",
                   "n_holders_prev", "n_holders", "holder_growth_pct", "holder_growth_pctile",
                   "event_date", "config_version"]


def test_flagged_companies_summary_then_list():
    run, conn = runner([
        (r"COUNT\(\*\) AS n_candidates", SUMMARY_COLUMNS, [[10, 6, 2, 1, 1, 2, date(2025, 11, 14), 3]]),
        (r"s\.cell = %\(cell\)s", COMPANY_COLUMNS,
         [["0000000001", "AAA", "A Inc", 3, date(2025, 8, 1), 10, 12, 0.2, 0.9, date(2025, 11, 14), 3],
          ["0000000002", "BBB", "B Inc", 4, date(2025, 8, 2), 20, 25, 0.25, 0.95, date(2025, 11, 14), 3]]),
    ])
    res = T.flagged_companies(run, "2025Q3", limit=1)
    assert res["summary"]["n_sell_buy"] == 2 and res["summary"]["event_date"] == "2025-11-14"
    assert res["companies"]["row_count"] == 1 and res["companies"]["truncated"] is True
    assert [p for _, p in conn.calls] == [{"quarter": "2025Q3"}, {"quarter": "2025Q3", "cell": "sell_buy"}]
    assert res["note"].startswith("companies lists 1 of the 2 in-universe companies in cell sell_buy")


def test_flagged_companies_quarter_without_data_lists_the_quarters():
    run, conn = runner([
        (r"GROUP BY quarter", ["quarter", "n_candidates", "n_universe"], [["2025Q3", 10, 6]]),
        (r"COUNT\(\*\) AS n_candidates", SUMMARY_COLUMNS, [[0, 0, 0, 0, 0, 0, None, None]]),
    ])
    res = T.flagged_companies(run, "2024Q4")
    assert "companies" not in res
    assert res["available_quarters"] == [{"quarter": "2025Q3", "n_candidates": 10, "n_universe": 6}]
    assert "not zero" in res["note"]


@pytest.mark.parametrize("quarter,cell", [("2025Q5", "sell_buy"), ("2025q3", "sell_buy"),
                                          ("2025Q3' OR '1'='1", "sell_buy"), (2025, "sell_buy"),
                                          ("2025Q3", "A"), ("2025Q3", "sell_buy' OR 1=1")])
def test_flagged_companies_checks_arguments_first(quarter, cell):
    run, conn = runner([])
    with pytest.raises(ValueError):
        T.flagged_companies(run, quarter, cell)
    assert conn.calls == []


def test_flagged_list_filters_like_the_app():
    sql = T.flagged_companies_sql()
    for part in ("FROM INSIDERS.MART.SIGNAL_EVENT_V s", "s.quarter = %(quarter)s", "s.in_universe",
                 "s.cell = %(cell)s", "s.event_date >= c.valid_from AND s.event_date < c.valid_to",
                 "ORDER BY s.ticker, s.issuer_cik"):
        assert part in sql


# ---------------------------------------------------------------- tool 2: company_timeline
TIMELINE_ANSWERS = [
    (r"WITH m AS", ["issuer_cik", "company_name"], [["0001018724", "AMAZON COM INC"]]),
    (r"ticker AS ticker_as_filed", ["cik", "name"], [["0001018724", "AMAZON COM INC"]]),
    (r"FROM INSIDERS\.MART\.SIGNAL_EVENT_V\s+WHERE issuer_cik", ["quarter", "cell"], [["2025Q3", "sell_nobuy"]]),
    (r"GROUP BY transaction_code", ["transaction_code", "n_lines"], [["S", 40], ["M", 5]]),
    (r"WITH t AS", ["transaction_date", "transaction_code"], [[date(2025, 9, 1), "S"]] * 3),
]


def test_company_timeline_by_ticker():
    run, conn = runner(TIMELINE_ANSWERS)
    res = T.company_timeline(run, " amzn ", limit=2)
    assert res["cik"] == "0001018724"
    assert conn.calls[0][1] == {"ticker": "AMZN"}
    assert all(p == {"cik": "0001018724"} for _, p in conn.calls[1:])
    assert res["signal_quarters"]["rows"] == [["2025Q3", "sell_nobuy"]]
    assert res["transactions"]["row_count"] == 2 and res["transactions"]["truncated"] is True


def test_company_timeline_by_cik_pads_and_skips_the_ticker_lookup():
    run, conn = runner(TIMELINE_ANSWERS)
    res = T.company_timeline(run, "1018724", transaction_code="s")
    assert res["cik"] == "0001018724"
    assert not any("WITH m AS" in sql for sql, _ in conn.calls)
    sql, params = conn.calls[-1]
    assert "transaction_code = %(code)s" in sql and params == {"cik": "0001018724", "code": "S"}


def test_company_timeline_ambiguous_ticker_returns_candidates():
    run, conn = runner([(r"WITH m AS", ["issuer_cik", "company_name"], [["0000000001", "A"], ["0000000002", "B"]])])
    res = T.company_timeline(run, "ABC")
    assert res["ambiguous"] is True and len(res["candidates"]) == 2 and len(conn.calls) == 1


def test_company_timeline_unknown_company():
    run, conn = runner([(r"WITH m AS", ["issuer_cik", "company_name"], [])])
    with pytest.raises(ValueError, match="no company has ticker ZZZZ"):
        T.company_timeline(run, "ZZZZ")
    run, conn = runner([(r"ticker AS ticker_as_filed", ["cik"], []),
                        (r"SIGNAL_EVENT_V\s+WHERE issuer_cik", ["quarter"], [])])
    with pytest.raises(ValueError, match="no company with CIK 0000000042"):
        T.company_timeline(run, "42")


@pytest.mark.parametrize("company", ["", "  ", "AAPL; DROP TABLE t", "TOOLONGTICKER", "12345678901", 320193, None])
def test_company_must_be_a_ticker_or_cik(company):
    run, conn = runner([])
    with pytest.raises(ValueError):
        T.company_timeline(run, company)
    assert conn.calls == []


@pytest.mark.parametrize("code", ["SS", "1", "S'"])
def test_transaction_code_is_one_letter(code):
    run, conn = runner([])
    with pytest.raises(ValueError):
        T.company_timeline(run, "AMZN", transaction_code=code)
    assert conn.calls == []


def test_parse_company():
    assert T.parse_company("brk.b") == ("ticker", "BRK.B")
    assert T.parse_company("BF-B") == ("ticker", "BF-B")
    assert T.parse_company("0000320193") == ("cik", "0000320193")


# ---------------------------------------------------------------- what the tools' own SQL reads
TOOL_SQL = {
    "flagged_summary": T.flagged_summary_sql(),
    "flagged_list": T.flagged_companies_sql(),
    "quarters": T.quarters_sql(),
    "resolve_ticker": T.resolve_ticker_sql(),
    "company_versions": T.company_versions_sql(),
    "company_signals": T.company_signals_sql(),
    "txn_summary": T.txn_summary_sql(),
    "txn_list": T.txn_list_sql(False),
    "txn_list_code": T.txn_list_sql(True),
}


@pytest.mark.parametrize("name", list(TOOL_SQL))
def test_tool_sql_passes_the_guard_and_reads_only_mart(name):
    sql = TOOL_SQL[name]
    T.check_readonly(sql)
    tables = re.findall(r"\b(?:FROM|JOIN)\s+([A-Za-z_][\w.]*)", sql)
    named = [t for t in tables if "." in t]
    assert named and all(t.startswith("INSIDERS.MART.") for t in named), tables


def _view_columns():
    sql = (ROOT / "snowflake" / "13_signal_event_view.sql").read_text(encoding="utf-8")
    code = "\n".join(line.split("--", 1)[0] for line in sql.splitlines())
    body = re.search(r"AS\s+SELECT\s+(.*?)\s+FROM\s+INSIDERS\.MART\.SIGNAL_COMPANY_QUARTER\s*;", code, re.S).group(1)
    return {item.split()[-1].lower() for item in body.split(",")}


def test_tools_read_only_columns_the_view_has():
    view = _view_columns()
    assert len(view) == 16
    used = set(re.findall(r"\bs\.([a-z_]+)", T.flagged_companies_sql()))
    signals = T.company_signals_sql()
    used |= {c.strip() for c in signals.split("FROM")[0].replace("SELECT", "").split(",")}
    assert used and used <= view, used - view
