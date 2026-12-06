"""CLO-66: layer 8 of 07_recon_checks.sql, STAGING -> MART totals (OPS.RECON_MART_TOTALS).

These read the SQL text; they do not connect to Snowflake. They pin:
  * the 13F side recomputes the INFOTABLE lines with the same CTEs as 05_mart.sql section 5, so an
    edit to 05's selection that is not copied to 07 fails here instead of turning into a DIFF later;
  * the 13F quarters are the ones FACT_FUND_HOLDING holds (07 takes no HOLDING_QUARTERS);
  * both sides are joined FULL OUTER on their whole key, so a total on one side only is NULL -> DIFF;
  * the Form 4 quarter is computed the way 05 sets FACT_INSIDER_TXN.quarter;
  * 0-share 13F rows are not filtered out (CLO-119: the fact keeps them);
  * every view row becomes a layer 8 check in the INSERT.
"""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
RECON = (ROOT / "snowflake" / "07_recon_checks.sql").read_text(encoding="utf-8")
MART = (ROOT / "snowflake" / "05_mart.sql").read_text(encoding="utf-8")

# The CTEs both files share, in order. quarters differs on purpose (HOLDING_QUARTERS vs the fact's).
SHARED = ["cfg", "q", "sub", "base0", "orphan_base", "base", "used", "lines"]


def _code(text: str) -> str:
    """The SQL without -- comments (no string literal in these statements contains --)."""
    return "\n".join(line.split("--", 1)[0].rstrip() for line in text.splitlines())


def _statement(text: str, head: str) -> str:
    code = _code(text)
    start = code.index(head)
    return code[start:code.index(";\n", start)]


def _ctes(statement: str) -> dict[str, str]:
    """name -> body (whitespace collapsed) of each CTE in 'WITH a AS (...), b AS (...)\\n)\\nSELECT'."""
    chain = statement[statement.index("\nWITH ") + len("\nWITH "):]
    chain = chain[:re.search(r"\n\)\nSELECT ", chain).start()]
    # '\n), ' in front of the first CTE too, so every CTE starts the same way: ['', name1, body1, ...]
    parts = re.split(r"\n\), (\w+) AS \(", "\n), " + chain)
    assert parts[0] == "", parts[0][:80]
    return {name: " ".join(body.split()) for name, body in zip(parts[1::2], parts[2::2])}


VIEW = _statement(RECON, "CREATE OR REPLACE VIEW INSIDERS.OPS.RECON_MART_TOTALS")
VIEW_CTES = _ctes(VIEW)
FACT_CTES = _ctes(_statement(MART, "CREATE OR REPLACE TEMPORARY TABLE FACT_FUND_HOLDING_NEW AS"))


def test_13f_lines_are_05s_selection():
    for name in SHARED:
        assert name in FACT_CTES, f"05 has no CTE {name}: update SHARED and 07 together"
        assert name in VIEW_CTES, f"07's RECON_MART_TOTALS has no CTE {name}"
        expected = FACT_CTES[name].replace("DIM_DATE_NEW", "INSIDERS.MART.DIM_DATE")
        assert VIEW_CTES[name] == expected, f"CTE {name} in 07 differs from 05_mart.sql section 5"
    # 05's chain is exactly quarters + the shared CTEs, so nothing 05 added is left out of 07.
    assert list(FACT_CTES) == ["cfg", "quarters"] + SHARED[1:]


def test_13f_quarters_are_the_facts_quarters():
    body = VIEW_CTES["quarters"]
    assert "FROM INSIDERS.MART.DIM_DATE" in body
    assert "quarter IN (SELECT DISTINCT quarter FROM INSIDERS.MART.FACT_FUND_HOLDING)" in body
    assert "<%" not in VIEW   # no new -D variable for 07


def test_13f_totals_compare_rows_shares_and_value_per_quarter():
    staging, mart = VIEW_CTES["fund_staging"], VIEW_CTES["fund_mart"]
    assert "FROM lines GROUP BY quarter" in staging
    assert "COUNT(*) AS n_rows" in staging and "SUM(n_infotable_rows) AS n_rows" in mart
    for col in ("shares", "value_usd"):
        assert f"COALESCE(SUM({col}), 0) AS {col}" in staging
        assert f"COALESCE(SUM({col}), 0) AS {col}" in mart
    assert "FROM INSIDERS.MART.FACT_FUND_HOLDING GROUP BY quarter" in mart
    assert "FULL OUTER JOIN fund_mart m ON m.quarter = s.quarter" in VIEW_CTES["fund"]
    # CLO-119: the fact keeps 0-share rows, so the recon must not drop them on either side.
    assert not re.search(r"shares\s*>\s*0", VIEW)


def test_form4_totals_per_quarter_and_code():
    staging, mart = VIEW_CTES["txn_staging"], VIEW_CTES["txn_mart"]
    assert "FROM INSIDERS.STAGING.TRANSACTION_LINE WHERE NOT is_holding GROUP BY 1, 2" in staging
    assert "FROM INSIDERS.MART.FACT_INSIDER_TXN GROUP BY 1, 2" in mart
    # the same quarter expression as 05 section 4, so a quarter mismatch is a real one
    expr = "YEAR(transaction_date) || 'Q' || QUARTER(transaction_date)"
    assert "YEAR(t.transaction_date) || 'Q' || QUARTER(t.transaction_date) AS quarter" in _code(MART)
    assert f"COALESCE({expr}, '(none)') AS quarter" in staging
    assert "COALESCE(quarter, '(none)') AS quarter" in mart
    for side in (staging, mart):
        assert "COALESCE(transaction_code, '(none)') AS transaction_code" in side
        assert "COALESCE(SUM(shares), 0) AS shares" in side
    final = " ".join(VIEW[VIEW.rindex("\n)\nSELECT "):].split())
    assert ("FULL OUTER JOIN txn_mart m ON m.quarter = s.quarter AND m.transaction_code = s.transaction_code"
            in final)


def test_view_columns_and_measures():
    final = " ".join(VIEW[VIEW.rindex("\n)\nSELECT "):].split())
    assert final.count(" UNION ALL ") == 3
    assert "AS mart_table" in final and "AS source_value" in final and "AS mart_value" in final
    for measure in ("'rows', s_rows, m_rows", "'SUM(shares)', s_shares, m_shares", "'SUM(value_usd)', s_value, m_value"):
        assert measure in final, measure
    assert "'SUM(shares)' AS measure, s.shares AS source_value, m.shares AS mart_value" in final


def test_every_view_row_is_a_layer_8_check():
    insert = " ".join(_statement(RECON, "INSERT INTO INSIDERS.OPS.RECON_CHECK").split())
    m = re.search(r"SELECT '8 STAGING -> MART \(totals\) \| ' \|\| (.*?) FROM INSIDERS\.OPS\.RECON_MART_TOTALS \)", insert)
    assert m, "no layer 8 branch reading OPS.RECON_MART_TOTALS"
    branch = m.group(1)
    # every key column of the view is in the check name, so names stay unique within a run
    for col in ("mart_table", "quarter", "transaction_code", "measure", "source"):
        assert re.search(rf"\b{col}\b", branch), col
    assert branch.endswith("source_value, mart_value"), branch
    # the view is created before the INSERT that reads it
    code = _code(RECON)
    assert code.index("CREATE OR REPLACE VIEW INSIDERS.OPS.RECON_MART_TOTALS") < code.index("INSERT INTO INSIDERS.OPS.RECON_CHECK")


def test_header_lists_layer_8():
    header = RECON.split("\nUSE ROLE", 1)[0]
    assert "--   8 STAGING -> MART (totals)" in header
    assert "OPS.RECON_MART_TOTALS" in header
