"""CLO-64: static checks on snowflake/16_perf_clustering.sql (the clustering experiment).

The SQL cannot run offline, so these pin what can be read from the text: it changes nothing but its
own session (only TEMPORARY tables, no clustering key, no warehouse change); every query runs 5 times
on each of the three layouts with the same text apart from the table name; the quarter query is 06's
`lines` CTE unchanged; and the profile of run 1 is kept right after run 1.
"""
import re
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SQL = (ROOT / "snowflake" / "16_perf_clustering.sql").read_text(encoding="utf-8")
SIGNAL_SQL = (ROOT / "snowflake" / "06_signal_quarter.sql").read_text(encoding="utf-8")

LAYOUTS = {"mart": "INSIDERS.MART.FACT_INSIDER_TXN", "by_cik": "PERF_TXN_BY_CIK", "by_quarter": "PERF_TXN_BY_QUARTER"}
QUERIES = ["company", "quarter"]
RUNS = 5


def _code(sql: str) -> str:
    """The SQL without -- comments (no string literal in these files contains --)."""
    return "\n".join(line.split("--", 1)[0] for line in sql.splitlines())


def _statements(sql: str):
    return [" ".join(s.split()) for s in _code(sql).split(";") if s.strip()]


STATEMENTS = _statements(SQL)


def _runs():
    """(query, layout, run) -> the statement right after its QUERY_TAG, and the one after that."""
    out = {}
    for i, st in enumerate(STATEMENTS):
        m = re.fullmatch(r"ALTER SESSION SET QUERY_TAG = 'CLO-64\|(\w+)\|(\w+)\|(\d+)'", st)
        if m:
            out[(m.group(1), m.group(2), int(m.group(3)))] = (STATEMENTS[i + 1], STATEMENTS[i + 2])
    return out


def test_statements_are_session_reads_and_temporary_tables():
    for st in STATEMENTS:
        first = st.split()[0].upper()
        assert first in {"USE", "ALTER", "SHOW", "SELECT", "WITH", "CREATE"}, st[:60]
        if first == "ALTER":
            assert re.fullmatch(r"ALTER SESSION SET (USE_CACHED_RESULT = FALSE|QUERY_TAG = '[^']*')", st), st[:80]
        if first == "CREATE":
            assert st.startswith("CREATE OR REPLACE TEMPORARY TABLE PERF_"), st[:80]
        if first == "USE":
            assert st in {"USE ROLE TRANSFORMER", "USE WAREHOUSE TEAM6_WH", "USE SCHEMA INSIDERS.MART"}, st


def test_no_write_no_clustering_key_no_warehouse_change():
    code = _code(SQL)
    assert not re.search(r"\b(INSERT|UPDATE|DELETE|MERGE|DROP|GRANT|REVOKE|TRUNCATE|CALL|EXECUTE)\b", code, re.I)
    assert not re.search(r"\bCLUSTER\s+BY\b|\bRECLUSTER\b|\bALTER\s+(TABLE|WAREHOUSE)\b", code, re.I)
    assert not re.search(r"\bCREATE\s+(?!OR REPLACE TEMPORARY TABLE)", code, re.I)


def test_result_cache_is_off_before_the_first_run():
    first_tag = next(i for i, st in enumerate(STATEMENTS) if st.startswith("ALTER SESSION SET QUERY_TAG = 'CLO-64|company"))
    assert "ALTER SESSION SET USE_CACHED_RESULT = FALSE" in STATEMENTS[:first_tag]


def test_every_query_runs_five_times_on_every_layout_in_turn():
    runs = _runs()
    assert set(runs) == {(q, layout, r) for q in QUERIES for layout in LAYOUTS for r in range(1, RUNS + 1)}
    tags = [st for st in STATEMENTS if st.startswith("ALTER SESSION SET QUERY_TAG = 'CLO-64|company")
            or st.startswith("ALTER SESSION SET QUERY_TAG = 'CLO-64|quarter")]
    assert len(tags) == len(set(tags))
    # Interleaved: run r of every layout before run r + 1 of any, so drift hits all layouts alike.
    order = [tuple(re.search(r"\|(\w+)\|(\w+)\|(\d+)'", t).groups()) for t in tags]
    assert order == [(q, layout, str(r)) for q in QUERIES for r in range(1, RUNS + 1) for layout in LAYOUTS]


def test_same_text_on_every_layout_except_the_table():
    texts = defaultdict(set)
    for (query, layout, _), (statement, _) in _runs().items():
        assert re.search(rf"\bFROM {re.escape(LAYOUTS[layout])}\b", statement), (query, layout)
        texts[query].add(statement.replace(LAYOUTS[layout], "<TABLE>"))
    assert {q: len(t) for q, t in texts.items()} == {q: 1 for q in QUERIES}


def test_company_query_filters_one_templated_cik():
    statement, _ = _runs()[("company", "mart", 1)]
    assert "WHERE issuer_cik = '<% CIK %>' AND table_kind = 'N' AND is_current_version" in statement


def test_quarter_query_is_the_lines_cte_of_06():
    m = re.search(r"CREATE OR REPLACE TEMPORARY TABLE SQ_INSIDER_FILING AS WITH lines AS \((.*?)\) SELECT",
                  " ".join(_code(SIGNAL_SQL).split()))
    assert m, "06_signal_quarter.sql has no SQ_INSIDER_FILING ... WITH lines AS (...)"
    expected = m.group(1).replace("FROM FACT_INSIDER_TXN t CROSS JOIN SQ_PARAMS p",
                                  "FROM INSIDERS.MART.FACT_INSIDER_TXN t CROSS JOIN PERF_PARAMS p")
    statement, _ = _runs()[("quarter", "mart", 1)]
    assert statement.startswith(f"WITH lines AS ({expected}) SELECT")


def test_profile_is_kept_right_after_run_one():
    for (query, layout, run), (_, following) in _runs().items():
        if run == 1:
            assert following == (f"CREATE OR REPLACE TEMPORARY TABLE PERF_OPS_{query.upper()}_{layout.upper()} AS "
                                 f"SELECT '{query}' AS query_name, '{layout}' AS layout, s.* "
                                 "FROM TABLE(GET_QUERY_OPERATOR_STATS(LAST_QUERY_ID())) s")
        else:
            assert following.startswith("ALTER SESSION SET QUERY_TAG"), (query, layout, run)


def test_copies_are_sorted_copies_of_the_mart_table():
    assert ("CREATE OR REPLACE TEMPORARY TABLE PERF_TXN_BY_CIK AS "
            "SELECT * FROM INSIDERS.MART.FACT_INSIDER_TXN ORDER BY issuer_cik") in STATEMENTS
    assert ("CREATE OR REPLACE TEMPORARY TABLE PERF_TXN_BY_QUARTER AS "
            "SELECT * FROM INSIDERS.MART.FACT_INSIDER_TXN ORDER BY quarter") in STATEMENTS


def test_only_cik_and_quarter_are_templated():
    assert set(re.findall(r"<%\s*(\w+)\s*%>", _code(SQL))) == {"CIK", "QUARTER"}
