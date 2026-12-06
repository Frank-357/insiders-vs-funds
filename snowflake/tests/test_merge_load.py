"""CLO-61: 02_staging.sql and 05_mart.sql load by MERGE and can be re-run.

These read the SQL text; they do not connect to Snowflake. They pin the parts of the pattern that a
later edit could break without any error on the first run:
  * every table is computed into a temporary <TABLE>_NEW, then MERGEd and pruned on the same key;
  * the MERGE / DELETE statements sit in one transaction with no DDL inside it (DDL commits it);
  * in 02 the MERGE key is the table's PRIMARY KEY, and the Cloud SQL branch selects exactly the
    table's columns, so switching FORM345_SOURCE cannot drop or reorder a column;
  * in 05 a _NEW reads the _NEW of the tables built before it, never the old MART table.
"""
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SQL = {name: (ROOT / "snowflake" / name).read_text(encoding="utf-8")
       for name in ["01_raw_copy.sql", "02_staging.sql", "05_mart.sql", "07_recon_checks.sql"]}

STAGING_TABLES = ["FILING", "FILING_OWNER", "TRANSACTION_LINE", "FOOTNOTE",
                  "FORM13F_SUBMISSION", "FORM13F_COVERPAGE", "FORM13F_INFOTABLE", "FORM13F_SUMMARYPAGE",
                  "ID_MAP"]
MART_TABLES = ["DIM_DATE", "DIM_COMPANY", "DIM_INSIDER", "DIM_SECURITY", "DIM_FUND",
               "FACT_INSIDER_TXN", "BRIDGE_FILING_OWNER", "FACT_FUND_HOLDING", "FACT_DAILY_PRICE"]
# Keys in docs/data_model.md: surrogate key for the dimensions (one row per version), natural key otherwise.
MART_KEYS = {
    "DIM_DATE": ["date"], "DIM_COMPANY": ["company_sk"], "DIM_INSIDER": ["insider_sk"],
    "DIM_SECURITY": ["security_sk"], "DIM_FUND": ["fund_cik"],
    "FACT_INSIDER_TXN": ["accession", "table_kind", "is_holding", "line_no"],
    "BRIDGE_FILING_OWNER": ["accession", "owner_cik"],
    "FACT_FUND_HOLDING": ["fund_cik", "cusip", "quarter"], "FACT_DAILY_PRICE": ["ticker", "date"],
}
FORM345_TABLES = ["FILING", "FILING_OWNER", "TRANSACTION_LINE", "FOOTNOTE"]


def _code(text: str) -> str:
    """The SQL without -- comments (string literals here never contain --)."""
    return "\n".join(line.split("--", 1)[0] for line in text.splitlines())


def _transaction(text: str) -> list[str]:
    body = re.search(r"\nBEGIN;\n(.*?)\nCOMMIT;\n", _code(text), re.S)
    assert body, "no BEGIN; ... COMMIT; block"
    return [" ".join(s.split()) for s in body.group(1).split(";") if s.strip()]


def _merges(text: str) -> dict[str, tuple[set[str], str]]:
    """table -> (key columns of MERGE ... ON, the whole MERGE statement)."""
    out = {}
    for st in _transaction(text):
        m = re.match(r"MERGE INTO (\w+) t USING (\w+) s ON (.*?) WHEN MATCHED", st)
        if m:
            table, source, on = m.groups()
            assert source == f"{table}_NEW", st
            keys = set(re.findall(r"t\.(\w+) = s\.\1", on))
            assert keys and len(keys) == on.count(" = "), st
            out[table] = (keys, st)
    return out


def _deletes(text: str) -> dict[str, set[str]]:
    out = {}
    for st in _transaction(text):
        m = re.match(r"DELETE FROM (\w+) t WHERE NOT EXISTS \(SELECT 1 FROM (\w+) s WHERE (.*)\)$", st)
        if m:
            table, source, cond = m.groups()
            assert source == f"{table}_NEW", st
            out[table] = set(re.findall(r"s\.(\w+) = t\.\1", cond))
    return out


def _ddl(text: str, table: str) -> str:
    m = re.search(rf"CREATE TABLE IF NOT EXISTS {table} \((.*?)\n\) COMMENT", text, re.S)
    assert m, f"no CREATE TABLE IF NOT EXISTS {table}"
    return m.group(1)


def _ddl_columns(text: str, table: str) -> list[str]:
    cols = []
    for line in _code(_ddl(text, table)).splitlines():
        m = re.match(r"\s+(\w+)\s+(VARCHAR|NUMBER|DATE|TIMESTAMP|BOOLEAN)", line)
        if m and m.group(1) != "PRIMARY":
            cols.append(m.group(1).lower())
    return cols


def _primary_key(text: str, table: str) -> set[str]:
    m = re.search(r"PRIMARY KEY \(([^)]*)\)", _ddl(text, table))
    return {c.strip() for c in m.group(1).split(",")}


@pytest.mark.parametrize("name, tables", [("02_staging.sql", STAGING_TABLES), ("05_mart.sql", MART_TABLES)])
def test_every_table_is_merged_and_pruned_on_one_key(name, tables):
    text = SQL[name]
    merges, deletes = _merges(text), _deletes(text)
    assert sorted(merges) == sorted(tables)
    assert sorted(deletes) == sorted(tables)
    for t in tables:
        keys, st = merges[t]
        assert deletes[t] == keys, t
        # Only changed rows are rewritten, and columns are matched by name, not position.
        assert "WHEN MATCHED AND HASH(t.*) <> HASH(s.*) THEN UPDATE ALL BY NAME" in st, t
        assert st.endswith("WHEN NOT MATCHED THEN INSERT ALL BY NAME"), t


@pytest.mark.parametrize("name", ["02_staging.sql", "05_mart.sql"])
def test_no_table_is_replaced_and_no_ddl_inside_the_transaction(name):
    code = _code(SQL[name])
    assert not re.search(r"CREATE OR REPLACE TABLE", code), "a permanent table is still CREATE OR REPLACE"
    for st in _transaction(SQL[name]):
        assert st.split()[0] in ("MERGE", "DELETE"), st


def test_staging_merge_key_is_the_primary_key():
    merges = _merges(SQL["02_staging.sql"])
    for t in STAGING_TABLES:
        assert merges[t][0] == _primary_key(SQL["02_staging.sql"], t), t


def test_mart_merge_keys_are_the_data_model_keys():
    merges = _merges(SQL["05_mart.sql"])
    for t, keys in MART_KEYS.items():
        assert merges[t][0] == set(keys), t


def test_staging_new_tables_are_like_their_table():
    code = _code(SQL["02_staging.sql"])
    for t in STAGING_TABLES:
        assert f"CREATE OR REPLACE TEMPORARY TABLE {t}_NEW LIKE {t};\nINSERT INTO {t}_NEW\n" in code, t


@pytest.mark.parametrize("table", FORM345_TABLES)
def test_cloudsql_branch_selects_exactly_the_table_columns(table):
    text = SQL["02_staging.sql"]
    insert = re.search(rf"INSERT INTO {table}_NEW\n(.*?);\n", _code(text), re.S).group(1)
    branch = f"\nFROM INSIDERS.RAW.CLOUDSQL_{table}\nWHERE '<% FORM345_SOURCE %>' = 'cloudsql'\n"
    assert branch in insert, f"{table}: no Cloud SQL branch"
    before = insert[:insert.index(branch)]
    selected = [c.strip() for c in before[before.rindex("SELECT ") + len("SELECT "):].split(",")]
    assert selected == _ddl_columns(text, table)
    # ... and every data-set read of the same table is switched off unless FORM345_SOURCE=dataset.
    raw_reads = re.findall(r"FROM INSIDERS\.RAW\.FORM345_\w+\n(\s*WHERE [^\n]*)?", insert)
    assert raw_reads and all("'<% FORM345_SOURCE %>' = 'dataset'" in w for w in raw_reads), table


def test_cloudsql_reads_every_version_not_only_current():
    # Signals need the version current on the event date (signal_spec 3.1), so not the _CURRENT view.
    assert "CLOUDSQL_FILING_CURRENT\n" not in _code(SQL["02_staging.sql"])


def test_source_check_runs_before_anything_is_written():
    code = _code(SQL["02_staging.sql"])
    check = code.index("bad_source EXCEPTION (-20004")
    assert check < code.index("CREATE TABLE IF NOT EXISTS FILING")
    assert "empty_mirror EXCEPTION (-20005" in code


def test_mart_new_tables_read_the_new_versions():
    code = _code(SQL["05_mart.sql"])
    builds = re.findall(r"CREATE OR REPLACE TEMPORARY TABLE (\w+)_NEW AS\n(.*?);\n", code, re.S)
    assert [t for t, _ in builds] == MART_TABLES   # built in this order
    built = []
    for table, body in builds:
        for other in MART_TABLES:
            if other in built:
                assert not re.search(rf"\b{other}\b(?!_NEW)", body), f"{table}_NEW reads MART.{other}, not {other}_NEW"
        built.append(table)
        assert f"CREATE TABLE IF NOT EXISTS {table} LIKE {table}_NEW;" in code, table


@pytest.mark.parametrize("name, variables", [
    ("01_raw_copy.sql", {"STAGED", "FORM345_PERIODS", "FORM13F_PERIODS", "ID_MAP_QUARTERS",
                         "ID_MAP_EXPECTED"}),
    ("02_staging.sql", {"FORM345_SOURCE"}),
    ("05_mart.sql", {"HOLDING_QUARTERS"}),
    ("07_recon_checks.sql", {"FORM345_PERIODS", "FORM13F_PERIODS"}),
])
def test_run_command_in_the_header_names_every_variable(name, variables):
    text = SQL[name]
    used = set(re.findall(r"<% (\w+) %>", _code(text)))
    assert used == variables
    header = text.split("\nUSE ROLE", 1)[0]
    for v in variables:
        assert f'-D "{v}=' in header, v


@pytest.mark.parametrize("name", sorted(SQL))
def test_the_run_command_in_the_header_can_be_copied_into_a_shell(name):
    """A comment line that continues the command must end in "\\", not in "-- " + another flag.

    Frank, #83 review: `-D "A=1" --     -D "B=2"` on one line makes the shell read `--` as
    end-of-options and snow sql fails with "Got unexpected extra arguments".
    """
    header = SQL[name].split("\nUSE ROLE", 1)[0]
    for line in header.splitlines():
        body = line[2:] if line.startswith("--") else line
        assert "--     -D" not in body, f"{name}: a line break is missing before -D in: {line}"
        assert not re.search(r'-D "\w+=[^"]*" +--', body), f"{name}: stray -- before -D in: {line}"


def test_header_check_accepts_the_13_column_submission():
    code = _code(SQL["01_raw_copy.sql"])
    assert re.search(r"WHEN s\.raw_table = 'FORM345_SUBMISSION' AND s\.file_header \|\| '\\tAFF10B5ONE' = e\.expected_header"
                     r"\s+THEN 'ok: no AFF10B5ONE'", code)
    # The run stops only on MISMATCH; the 13-column files count as ok.
    assert "WHERE status = 'MISMATCH'" in code and "STARTSWITH(status, 'ok')" in code
