"""CLO-69: the data tests in snowflake/15_data_tests.sql.

Offline (runs in CI): every MART table that main builds has a pk test on the primary key written in
docs/data_model.md and not_null tests on its key columns; every SCD2 dimension has its natural-key pk
and the four scd2 rules; every line of the ER diagram in data_model.md between tables main builds
has an fk test or a report; each test's label says what its SQL does; and the file changes nothing.

Online: with SNOWFLAKE_TEST_CONNECTION set to a connection name (role TRANSFORMER), the file runs on
MART and every test must have 0 bad rows. Skipped otherwise, so CI never connects:
    SNOWFLAKE_TEST_CONNECTION=<connection_name> python -m pytest -q snowflake/tests/test_data_tests.py
"""
import os
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SQL = (ROOT / "snowflake" / "15_data_tests.sql").read_text(encoding="utf-8")
DATA_MODEL = (ROOT / "docs" / "data_model.md").read_text(encoding="utf-8")
BUILDERS = [ROOT / "snowflake" / "05_mart.sql", ROOT / "snowflake" / "06_signal_quarter.sql"]

KINDS = {"pk", "not_null", "fk", "scd2"}
SCD2_COLUMNS = ["valid_from", "valid_to", "is_current", "hash_diff"]
# How many current versions a key has. dim_security (CLO-117, PR #80): a version ends one loaded quarter
# after its CUSIP leaves id_map, so only CUSIPs in the latest STAGING.ID_MAP quarter have one.
CURRENT_RULE = {
    "DIM_COMPANY": "exactly one current version per cik",
    "DIM_INSIDER": "exactly one current version per owner_cik",
    "DIM_SECURITY": "exactly one current version per cusip in the latest id_map quarter, none for the others",
}
LATEST_ID_MAP_CUSIPS = ("(SELECT DISTINCT cusip FROM INSIDERS.STAGING.ID_MAP "
                        "WHERE quarter = (SELECT MAX(quarter) FROM INSIDERS.STAGING.ID_MAP)) l ON l.cusip = d.cusip")


def _code(sql: str) -> str:
    """The SQL without -- comments."""
    return "\n".join(line.split("--", 1)[0] for line in sql.splitlines())


def _tests():
    """(kind, table_name, test, body) for every branch of the DATA_TESTS statement."""
    m = re.search(r"CREATE OR REPLACE TEMPORARY TABLE DATA_TESTS AS\s+(.*?);\s*$", _code(SQL), flags=re.S | re.M)
    assert m, "no CREATE OR REPLACE TEMPORARY TABLE DATA_TESTS AS ...;"
    head = re.compile(r"SELECT '(\w+)'(?: AS kind)?, '(\w+)'(?: AS table_name)?, '([^']+)'(?: AS test)?,\s*(.*)", re.S)
    out = []
    for branch in re.split(r"\s+UNION ALL\s+", m.group(1).strip()):
        h = head.fullmatch(branch.strip())
        assert h, f"branch is not SELECT '<kind>', '<table>', '<test>', <n_bad> ...: {branch[:80]!r}"
        out.append((h.group(1), h.group(2), h.group(3), " ".join(h.group(4).split())))
    return out


TESTS = _tests()
LABELS = {(k, t, x) for k, t, x, _ in TESTS}


def _reports():
    m = re.search(r"^SELECT 'report: .*?;", _code(SQL), flags=re.S | re.M)
    assert m, "no report SELECT"
    return re.findall(r"'report: ([^']+)'", m.group(0))


def _built_tables():
    """MART tables that main creates (05 and 06)."""
    names = set()
    for path in BUILDERS:
        names |= set(re.findall(r"CREATE TABLE IF NOT EXISTS (\w+)", _code(path.read_text(encoding="utf-8"))))
    return names


def _model_tables():
    """{TABLE: (primary key columns, natural key or None, 'SCD2' / 'SCD1' / None)} from data_model.md."""
    section = DATA_MODEL.split("## Snowflake", 1)[1]
    out = {}
    for m in re.finditer(r"^#### `MART\.(\w+)`(?:（(\w+)）)?\n(.*?)(?=^#{2,4} )", section, flags=re.S | re.M):
        name, tag, body = m.group(1).upper(), m.group(2), m.group(3)
        pk = re.search(r"\*\*主键\*\*：`\(?([\w, ]+?)\)?`", body)
        if not pk:          # the view: "(issuer_cik, quarter) 唯一 (来源表的主键)"
            continue
        nk = re.search(r"自然键 `(\w+)`", body)
        out[name] = ([c.strip() for c in pk.group(1).split(",")], nk.group(1) if nk else None, tag)
    return out


MODEL = _model_tables()
BUILT = _built_tables()


def test_parsed_what_is_there():
    # Guards the parsers: a renamed heading or a reformatted SQL file must not make the tests vacuous.
    assert {"DIM_DATE", "DIM_COMPANY", "DIM_INSIDER", "DIM_SECURITY", "DIM_FUND", "FACT_INSIDER_TXN",
            "BRIDGE_FILING_OWNER", "FACT_FUND_HOLDING", "FACT_DAILY_PRICE", "SIGNAL_COMPANY_QUARTER"} <= set(MODEL) & BUILT
    assert MODEL["FACT_INSIDER_TXN"][0] == ["accession", "table_kind", "is_holding", "line_no"]
    assert MODEL["DIM_COMPANY"] == (["company_sk"], "cik", "SCD2")
    assert MODEL["DIM_FUND"] == (["fund_sk"], "fund_cik", "SCD1")
    assert len(TESTS) == len(LABELS) > 50


def test_kinds_and_tables():
    for kind, table, test, _ in TESTS:
        assert kind in KINDS, (kind, table, test)
        assert table in BUILT, f"{table} is not created by 05 / 06"


def test_every_built_table_has_pk_and_not_null():
    for table, (pk, nk, tag) in MODEL.items():
        if table not in BUILT:          # documented, built later (event_return, fact_fundamental_pit)
            continue
        assert ("pk", table, ", ".join(pk)) in LABELS, f"no pk test on {table} ({', '.join(pk)})"
        for col in pk:
            assert ("not_null", table, col) in LABELS, f"no not_null test on {table}.{col}"
        if nk:
            key = f"{nk}, valid_from" if tag == "SCD2" else nk
            assert ("pk", table, key) in LABELS, f"no pk test on {table} ({key})"
            assert ("not_null", table, nk) in LABELS, f"no not_null test on {table}.{nk}"


def test_every_scd2_dimension_has_the_scd2_rules():
    scd2 = [t for t, (_, _, tag) in MODEL.items() if tag == "SCD2"]
    assert sorted(scd2) == ["DIM_COMPANY", "DIM_INSIDER", "DIM_SECURITY"]
    for table in scd2:
        nk = MODEL[table][1]
        for col in SCD2_COLUMNS:
            assert ("not_null", table, col) in LABELS, f"no not_null test on {table}.{col}"
        for rule in ("valid_from < valid_to", f"no overlap with the next version of the same {nk}",
                     CURRENT_RULE[table], "is_current = (valid_to = 9999-12-31)"):
            assert ("scd2", table, rule) in LABELS, f"no scd2 test {rule!r} on {table}"


def test_every_er_line_has_an_fk_test_or_a_report():
    # Lines of the mermaid erDiagram whose two tables main builds. "A ||--o{ B": B needs its A;
    # "A }o--|{ B": A needs its B; "}o..o{" and "|o--o{" (both sides optional) need nothing. The two
    # "|o--o{" lines to dim_company (Frank, 12/2, PR #74) are kept as reports in 15, section 3.
    diagram = re.search(r"```mermaid\nerDiagram\n(.*?)```", DATA_MODEL, flags=re.S).group(1)
    edges = re.findall(r"^\s*(\w+) (\S+) (\w+) :", diagram, flags=re.M)
    assert len(edges) >= 10
    reports = _reports()
    checked = 0
    for left, rel, right in edges:
        left, right = left.upper(), right.upper()
        if left not in BUILT or right not in BUILT or rel.count("o") == 2:
            continue
        child, parent = (right, left) if rel.startswith("||") else (left, right)
        has_fk = any(k == "fk" and t == child and f"-> {parent}." in x for k, t, x, _ in TESTS)
        has_report = any(child in r and parent in r for r in reports)
        assert has_fk or has_report, f"ER line {left} {rel} {right}: no fk test on {child} -> {parent} and no report"
        checked += 1
    assert checked >= 8


def test_bridge_insider_sk_uses_the_public_date_of_05():
    # Frank, PR #74 review (12/2): the bridge has no date column, so its insider_sk test takes the
    # filing's public date with the same SQL as 05's FILING_PUBLIC_DATE (CLO-47, PR #75) and requires
    # the version valid on it. Changing the rule on one side only fails here.
    mart = " ".join(_code(BUILDERS[0].read_text(encoding="utf-8")).split())
    m = re.search(r"CREATE OR REPLACE TEMPORARY TABLE FILING_PUBLIC_DATE AS (SELECT accession, .*? FROM INSIDERS\.STAGING\.FILING);", mart)
    assert m, "05_mart.sql has no FILING_PUBLIC_DATE (CLO-47, PR #75)"
    body = next(b for k, t, x, b in TESTS if (k, t) == ("fk", "BRIDGE_FILING_OWNER") and x.startswith("insider_sk "))
    assert f"FROM BRIDGE_FILING_OWNER b JOIN ({m.group(1)}) p ON p.accession = b.accession WHERE" in body
    assert "p.public_date >= i.valid_from AND p.public_date < i.valid_to" in body


def test_labels_say_what_the_sql_does():
    for kind, table, test, body in TESTS:
        if kind == "pk":
            m = re.search(r"FROM (\w+) GROUP BY ([\w, ]+?) HAVING COUNT\(\*\) > 1", body)
            assert m and (m.group(1), m.group(2)) == (table, test), (kind, table, test, body)
        elif kind == "not_null":
            assert body == f"COUNT_IF({test} IS NULL) FROM {table}", (kind, table, test, body)
        elif kind == "fk":
            col, target = re.match(r"([\w, ]+?) -> (\w+)\.", test).groups()
            # the only join allowed before WHERE: the filing's public date, for a table with no date column
            assert re.search(rf"FROM {table} (\w+) (?:JOIN \(SELECT accession, .*?\) p ON p\.accession = \1\.accession )?WHERE",
                             body), (table, test, body)
            assert f"FROM {target} " in body, (table, test, body)
            for c in col.split(", "):
                assert re.search(rf"\.{c}\b", body), (table, test, c)
        elif kind == "scd2":
            assert re.search(rf"FROM {table}\b", body), (table, test, body)
            nk = MODEL[table][1]
            if test.startswith("no overlap"):
                assert f"PARTITION BY {nk} ORDER BY valid_from" in body, (table, test)
            if test == CURRENT_RULE[table] and table == "DIM_SECURITY":
                assert f"FROM DIM_SECURITY d FULL OUTER JOIN {LATEST_ID_MAP_CUSIPS}" in body, (table, test)
                assert ("GROUP BY COALESCE(d.cusip, l.cusip) "
                        "HAVING COUNT_IF(d.is_current) <> IFF(MAX(l.cusip) IS NULL, 0, 1)") in body, (table, test)
            elif test.startswith("exactly one current"):
                assert f"GROUP BY {nk} HAVING COUNT_IF(is_current) <> 1" in body, (table, test)


def _bad_cusips(current: dict, latest: set) -> set:
    """The dim_security rule of 15 in Python: {cusip: number of current versions}, the latest quarter's CUSIPs."""
    return {c for c in set(current) | latest if current.get(c, 0) != (1 if c in latest else 0)}


def test_dim_security_current_versions_follow_clo117():
    # Since #80, a CUSIP that left id_map has no current version, so "exactly one per cusip" fails on a
    # correct MART once id_map has more than one quarter (Frank, CLO-117, 12/5).
    labels = {x for k, t, x, _ in TESTS if (k, t) == ("scd2", "DIM_SECURITY")}
    assert "exactly one current version per cusip" not in labels
    body = next(b for k, t, x, b in TESTS if (k, t, x) == ("scd2", "DIM_SECURITY", CURRENT_RULE["DIM_SECURITY"]))
    assert "HAVING COUNT_IF(is_current) <> 1" not in body
    # 15 takes the latest quarter the way 05's check in section 9 does, so the two cannot drift apart.
    checks = " ".join(_code((ROOT / "snowflake" / "05_mart.sql").read_text(encoding="utf-8")).split())
    assert f"LEFT JOIN {LATEST_ID_MAP_CUSIPS}" in checks
    # The rule on made-up CUSIPs: in the latest quarter with one current version, or gone with none: fine.
    latest = {"STAYS0000", "BACK00000", "NOVERSION"}
    current = {"STAYS0000": 1, "BACK00000": 1, "LEFT00000": 0, "GONE00000": 0,
               "STILLCUR0": 1, "TWOCUR000": 2}
    assert _bad_cusips(current, latest) == {"NOVERSION", "STILLCUR0", "TWOCUR000"}
    assert _bad_cusips({"STAYS0000": 1, "LEFT00000": 0}, {"STAYS0000"}) == set()
    # The old rule (exactly one per CUSIP in DIM_SECURITY) calls the CUSIP that left id_map bad.
    assert {c for c, n in current.items() if n != 1} >= {"LEFT00000", "GONE00000"}


def test_changes_nothing_and_fails_on_bad_rows():
    code = re.sub(r"'(?:[^']|'')*'", "''", _code(SQL))
    outer = re.sub(r"\$\$.*?\$\$", "$$ $$", code, flags=re.S)     # the scripting block is one statement
    statements = [s.strip() for s in re.split(r";\s*$", outer, flags=re.M) if s.strip()]
    assert len(statements) >= 6
    for s in statements:
        first = " ".join(s.split()[:6]).upper()
        assert (first.startswith(("USE ", "SELECT ", "EXECUTE IMMEDIATE "))
                or first == "CREATE OR REPLACE TEMPORARY TABLE DATA_TESTS"), first
    assert not re.search(r"\b(INSERT|UPDATE|DELETE|MERGE|DROP|ALTER|GRANT|TRUNCATE)\b", code, flags=re.I)
    assert re.search(r"EXCEPTION \(-20006,.*?n_failed := \(SELECT COUNT\(\*\) FROM DATA_TESTS WHERE n_bad <> 0\);"
                     r"\s*IF \(n_failed > 0\) THEN\s*RAISE data_test_failed;", SQL, flags=re.S)
    others = [p for p in (ROOT / "snowflake").glob("*.sql") if p.name != "15_data_tests.sql"]
    assert not any("(-20006," in p.read_text(encoding="utf-8") for p in others), "-20006 is used elsewhere"


CONNECTION = os.environ.get("SNOWFLAKE_TEST_CONNECTION")


@pytest.mark.skipif(not CONNECTION, reason="set SNOWFLAKE_TEST_CONNECTION to a Snowflake connection name to run the data tests on MART")
def test_data_tests_pass_on_mart():
    connector = pytest.importorskip("snowflake.connector")
    conn = connector.connect(connection_name=CONNECTION)
    try:
        try:
            conn.execute_string(SQL)
        except connector.errors.ProgrammingError as e:
            if e.errno != -20006:       # any other error (no table, no access) fails the test as it is
                raise
        failed = conn.cursor().execute(
            "SELECT kind, table_name, test, n_bad FROM DATA_TESTS WHERE n_bad <> 0 ORDER BY 1, 2, 3").fetchall()
    finally:
        conn.close()
    assert failed == []
