"""CLO-84: static checks on snowflake/17_recon_check_view.sql (MART.RECON_CHECK_V).

The SQL cannot run offline, so these pin what can be read from the text: the view has the columns of
OPS.RECON_CHECK as 07_recon_checks.sql creates it, in that order and unchanged, with no filter; it is
the table the data checks page reads (app/data_checks.py); and the file creates nothing but the view
(Frank, Linear CLO-84, 12/4: no grant on OPS for AGENT).
"""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
VIEW_SQL = (ROOT / "snowflake" / "17_recon_check_view.sql").read_text(encoding="utf-8")
RECON_SQL = (ROOT / "snowflake" / "07_recon_checks.sql").read_text(encoding="utf-8")


def _code(sql: str) -> str:
    """The SQL without -- comments."""
    return "\n".join(line.split("--", 1)[0] for line in sql.splitlines())


def _statements(sql: str):
    """Statements of the SQL, string literals blanked."""
    code = re.sub(r"'(?:[^']|'')*'", "''", _code(sql))
    return [s.strip() for s in code.split(";") if s.strip()]


def _view_body():
    m = re.search(r"CREATE OR REPLACE VIEW INSIDERS\.MART\.RECON_CHECK_V\b.*?\bAS\s+SELECT\s+(.*?)\s+FROM\s+(\S+?)\s*;",
                  _code(VIEW_SQL), flags=re.S | re.I)
    assert m, "no CREATE VIEW INSIDERS.MART.RECON_CHECK_V ... AS SELECT ... FROM ...;"
    return [c.strip().lower() for c in m.group(1).split(",")], m.group(2)


def _recon_check_columns():
    m = re.search(r"CREATE TABLE IF NOT EXISTS INSIDERS\.OPS\.RECON_CHECK \((.*?)\n\) COMMENT", _code(RECON_SQL), re.S)
    assert m, "no CREATE TABLE INSIDERS.OPS.RECON_CHECK in 07"
    return [line.split()[0].lower() for line in m.group(1).splitlines()
            if line.strip() and not line.strip().upper().startswith("PRIMARY KEY")]


def test_view_has_the_columns_of_recon_check_in_order():
    columns, source = _view_body()
    assert source == "INSIDERS.OPS.RECON_CHECK"
    assert columns == _recon_check_columns() == [
        "check_name", "source_value", "warehouse_value", "result", "checked_at_utc"]


def test_view_has_no_filter():
    # Which rows are the newest is the page's choice (app/data_checks.py); the view has every row.
    body = re.search(r"CREATE OR REPLACE VIEW .*?;", _code(VIEW_SQL), flags=re.S).group(0)
    assert not re.search(r"\b(WHERE|QUALIFY|JOIN|GROUP BY|LIMIT)\b", body, re.I)


def test_file_creates_only_the_view():
    for statement in _statements(VIEW_SQL):
        first = statement.split()[0].upper()
        assert first in {"USE", "CREATE", "SELECT"}, statement[:60]
        if first == "CREATE":
            assert statement.upper().startswith("CREATE OR REPLACE VIEW INSIDERS.MART.RECON_CHECK_V")
    assert not re.search(r"\b(INSERT|UPDATE|DELETE|MERGE|DROP|ALTER|GRANT|TRUNCATE)\b", _code(VIEW_SQL), re.I)


def test_the_data_checks_page_reads_the_view():
    page_sql = (ROOT / "app" / "data_checks.py").read_text(encoding="utf-8")
    m = re.search(r'^RECON_TABLE = "([^"]+)"', page_sql, flags=re.M)
    assert m and m.group(1) == "INSIDERS.MART.RECON_CHECK_V"
