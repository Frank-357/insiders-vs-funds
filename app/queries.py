"""SQL behind the app's pages (CLO-80). No Streamlit import, so it is tested without a connection.

The quarter is written into the SQL as a literal (after a format check) instead of a bind
parameter, so the SQL shown in a Check expander is exactly what ran and can be pasted into
Snowsight as is.
"""

import re

# Check-in quarter (Linear CLO-24 / CLO-60). MART.SIGNAL_COMPANY_QUARTER only has this quarter so far.
QUARTER = "2025Q3"

# Cell A of the 2x2: insiders selling while funds are buying (docs/signal_spec.md, data_model.md).
FLAGGED_CELL = "sell_buy"

SIGNAL_TABLE = "INSIDERS.MART.SIGNAL_COMPANY_QUARTER"
COMPANY_TABLE = "INSIDERS.MART.DIM_COMPANY"

_QUARTER_RE = re.compile(r"\d{4}Q[1-4]")


def _quarter_literal(quarter: str) -> str:
    if not isinstance(quarter, str) or not _QUARTER_RE.fullmatch(quarter):
        raise ValueError(f"quarter must look like 2025Q3, got {quarter!r}")
    return f"'{quarter}'"


def flagged_companies_sql(quarter: str) -> str:
    """One row per flagged company (cell A, in the universe) of the quarter.

    The company name is the dim_company version valid on the event date; versions of one CIK do
    not overlap (valid_to = next valid_from), so the join adds no rows.
    """
    q = _quarter_literal(quarter)
    return f"""SELECT s.issuer_cik,
       s.ticker,
       c.name AS company_name,
       s.n_insider_sellers,
       s.insider_signal_date,
       s.n_holders_prev,
       s.n_holders,
       s.holder_growth_pct,
       s.holder_growth_pctile,
       s.event_date,
       s.config_version
FROM {SIGNAL_TABLE} s
LEFT JOIN {COMPANY_TABLE} c
  ON c.cik = s.issuer_cik
 AND s.event_date >= c.valid_from AND s.event_date < c.valid_to
WHERE s.quarter = {q}
  AND s.in_universe
  AND s.cell = '{FLAGGED_CELL}'
ORDER BY s.ticker, s.issuer_cik"""


def flagged_count_sql(quarter: str) -> str:
    """Number of flagged companies, counted in SQL (checks the row count of the page's table)."""
    q = _quarter_literal(quarter)
    return f"""SELECT COUNT(*) AS n_flagged
FROM {SIGNAL_TABLE}
WHERE quarter = {q}
  AND in_universe
  AND cell = '{FLAGGED_CELL}'"""


def universe_count_sql(quarter: str) -> str:
    """Number of companies in the quarter's universe."""
    q = _quarter_literal(quarter)
    return f"""SELECT COUNT(*) AS n_universe
FROM {SIGNAL_TABLE}
WHERE quarter = {q}
  AND in_universe"""
