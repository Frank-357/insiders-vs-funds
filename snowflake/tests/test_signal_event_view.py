"""CLO-85: static checks on snowflake/13_signal_event_view.sql (MART.SIGNAL_EVENT_V).

The SQL cannot run offline, so these pin what can be read from the text: the view has the 16 columns
agreed in Linear CLO-65 (Frank, 11/28, item 7) in that order; every column it reads exists in
06_signal_quarter.sql's SIGNAL_COMPANY_QUARTER; the BACKTEST_EVENT body kept for later has the same
columns with ticker taken from price_ticker; and the file creates nothing but the view.
"""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
VIEW_SQL = (ROOT / "snowflake" / "13_signal_event_view.sql").read_text(encoding="utf-8")
SIGNAL_SQL = (ROOT / "snowflake" / "06_signal_quarter.sql").read_text(encoding="utf-8")

# Linear CLO-65, Frank's comment of 11/28, item 7. The app and the MCP server read these names.
COLUMNS = [
    "issuer_cik", "quarter", "ticker", "in_universe", "exclude_reason", "n_insider_sellers",
    "insider_signal_date", "is_insider_selling", "n_holders", "n_holders_prev", "holder_growth_pct",
    "holder_growth_pctile", "is_fund_buying", "cell", "event_date", "config_version",
]


def _code(sql: str) -> str:
    """The SQL without -- comments."""
    return "\n".join(line.split("--", 1)[0] for line in sql.splitlines())


def _commented_code(sql: str) -> str:
    """Only the lines that are commented-out SQL (start with '-- '), with the '-- ' removed."""
    return "\n".join(line[3:] for line in sql.splitlines() if line.startswith("-- "))


def _statements(sql: str):
    """Statements of the SQL, string literals blanked (the view comment has a ';' in it)."""
    code = re.sub(r"'(?:[^']|'')*'", "''", _code(sql))
    return [s.strip() for s in code.split(";") if s.strip()]


def _view_select(sql: str, source: str):
    """(output name, source column) pairs of the CREATE VIEW ... SELECT ... FROM <source>."""
    m = re.search(
        r"CREATE OR REPLACE VIEW INSIDERS\.MART\.SIGNAL_EVENT_V\b.*?\bAS\s+SELECT\s+(.*?)\s+FROM\s+"
        + re.escape(source) + r"\s*;",
        sql, flags=re.S | re.I)
    assert m, f"no CREATE VIEW over {source}"
    pairs = []
    for item in m.group(1).split(","):
        parts = item.split()
        if len(parts) == 1:
            pairs.append((parts[0].lower(), parts[0].lower()))
        else:
            assert len(parts) == 3 and parts[1].upper() == "AS", f"unexpected select item {item!r}"
            pairs.append((parts[2].lower(), parts[0].lower()))
    return pairs


def _table_columns(sql: str, table: str):
    m = re.search(r"CREATE TABLE IF NOT EXISTS " + table + r" \((.*?)\n\) COMMENT", _code(sql), flags=re.S)
    assert m, f"no CREATE TABLE {table}"
    return {line.split()[0].lower() for line in m.group(1).splitlines()
            if line.strip() and not line.strip().upper().startswith("PRIMARY KEY")}


def test_view_has_the_agreed_columns_in_order():
    pairs = _view_select(_code(VIEW_SQL), "INSIDERS.MART.SIGNAL_COMPANY_QUARTER")
    assert [name for name, _ in pairs] == COLUMNS


def test_every_column_read_exists_in_signal_company_quarter():
    have = _table_columns(SIGNAL_SQL, "SIGNAL_COMPANY_QUARTER")
    for _, source in _view_select(_code(VIEW_SQL), "INSIDERS.MART.SIGNAL_COMPANY_QUARTER"):
        assert source in have, f"SIGNAL_COMPANY_QUARTER has no column {source}"


def test_no_column_is_null_filled_or_computed_today():
    # The header says so; if a column ever has to be NULL-filled, the header and this test change together.
    for name, source in _view_select(_code(VIEW_SQL), "INSIDERS.MART.SIGNAL_COMPANY_QUARTER"):
        assert name == source


def test_backtest_body_has_the_same_columns_with_ticker_from_price_ticker():
    pairs = _view_select(_commented_code(VIEW_SQL), "INSIDERS.MART.BACKTEST_EVENT")
    assert [name for name, _ in pairs] == COLUMNS
    renamed = {name: source for name, source in pairs if name != source}
    assert renamed == {"ticker": "price_ticker"}


def test_backtest_body_is_not_run_by_this_file():
    assert "BACKTEST_EVENT" not in _code(VIEW_SQL)


def test_file_creates_only_the_view():
    for statement in _statements(VIEW_SQL):
        first = statement.split()[0].upper()
        assert first in {"USE", "CREATE", "SELECT"}, statement[:60]
        if first == "CREATE":
            assert statement.upper().startswith("CREATE OR REPLACE VIEW INSIDERS.MART.SIGNAL_EVENT_V")
    assert not re.search(r"\b(INSERT|UPDATE|DELETE|MERGE|DROP|ALTER|GRANT|TRUNCATE)\b", _code(VIEW_SQL), re.I)


def test_view_comment_names_the_source():
    # SHOW VIEWS / the MCP server can tell which source is live from the comment.
    m = re.search(r"COMMENT = '([^']*)'", _code(VIEW_SQL))
    assert m and "Source: MART.SIGNAL_COMPANY_QUARTER" in m.group(1)
