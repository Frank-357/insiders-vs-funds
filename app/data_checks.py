"""SQL behind the data checks page (CLO-84). No Streamlit import, so it is tested without a connection.

Two parts:

* The reconciliation checks of OPS.RECON_CHECK, the P8 check table (snowflake/07_recon_checks.sql,
  CLO-66), read through MART.RECON_CHECK_V (snowflake/17_recon_check_view.sql), because the AGENT
  role reads only MART (Frank, Linear CLO-84, 12/4). One row per check per run,
  check_name = '<layer> | <what is compared>'. Each check's newest row is taken (PR #76 review,
  item 2): 07 and CLO-68's ingestion/recon/form4_three_way.py write their layers in separate runs,
  and form4_three_way.py writes only the quarters of its --zip, so a whole-table or a per-layer
  newest batch would drop checks that are still the latest word on their quarter. A check that no
  run writes any more (renamed, or a source not loaded again) keeps its last row, so the page shows
  each layer's oldest and newest check time.
* The id_map coverage of one quarter, from MART. The CUSIPs counted are the ones held in the
  quarter's 13F (MART.FACT_FUND_HOLDING), each with the DIM_SECURITY version its holdings point to
  (security_sk: valid on the quarter end), not every DIM_SECURITY version valid at the quarter end,
  which once id_map has many quarters also holds CUSIPs that the quarter's 13F no longer has
  (PR #76 review, item 3).

The Check SQL is written apart from the page's SQL, so that a wrong filter on the page does not
show up on both sides: each check's newest row is found with a GROUP BY join instead of a window
function, MATCH / DIFF are recounted from the two values instead of read from `result`, holdings
are tied to id_map by CUSIP and date instead of security_sk, and the quarter's dates come from the
quarter string instead of DIM_DATE. The quarter is written in as a literal after a format check, as
on the other pages. Every number the page shows comes out of SQL as 0, not NULL, when there are no rows
(SUM and, in Snowflake, COUNT_IF give NULL then; PR #76 review, item 4).
"""

import datetime as dt
from dataclasses import dataclass

from queries import _quarter_literal

RECON_TABLE = "INSIDERS.MART.RECON_CHECK_V"   # OPS.RECON_CHECK, as AGENT reads it (17_recon_check_view.sql)
DATE_TABLE = "INSIDERS.MART.DIM_DATE"
SECURITY_TABLE = "INSIDERS.MART.DIM_SECURITY"
FUND_HOLDING_TABLE = "INSIDERS.MART.FACT_FUND_HOLDING"
INSIDER_TXN_TABLE = "INSIDERS.MART.FACT_INSIDER_TXN"


def _layer(check_name: str) -> str:
    """The layer of a check: the part of check_name before ' | ' (07_recon_checks.sql)."""
    return f"SPLIT_PART({check_name}, ' | ', 1)"


_NEWEST_PER_CHECK = f"""WITH latest AS (   -- each check's newest row
  SELECT {_layer('check_name')} AS layer, check_name, source_value, warehouse_value, result, checked_at_utc
  FROM {RECON_TABLE}
  QUALIFY checked_at_utc = MAX(checked_at_utc) OVER (PARTITION BY check_name)
)"""


def recon_layers_sql() -> str:
    """One row per layer: how many checks it has, how many are MATCH / DIFF, and the oldest and newest check time."""
    return f"""{_NEWEST_PER_CHECK}
SELECT layer,
       COUNT(*) AS n_checks,
       COUNT_IF(result = 'MATCH') AS n_match,
       COUNT_IF(result = 'DIFF') AS n_diff,
       MIN(checked_at_utc) AS oldest_at_utc,
       MAX(checked_at_utc) AS newest_at_utc
FROM latest
GROUP BY layer
ORDER BY layer"""


def recon_diffs_sql() -> str:
    """One row per check whose newest row is DIFF, with the time of that row."""
    return f"""{_NEWEST_PER_CHECK}
SELECT layer,
       check_name,
       source_value,
       warehouse_value,
       warehouse_value - source_value AS difference,
       checked_at_utc
FROM latest
WHERE result = 'DIFF'
ORDER BY check_name"""


def _recon_recount_sql(count: str, alias: str) -> str:
    return f"""SELECT {count} AS {alias}
FROM {RECON_TABLE} c
JOIN (SELECT check_name, MAX(checked_at_utc) AS last_at
      FROM {RECON_TABLE}
      GROUP BY check_name) b
  ON b.check_name = c.check_name AND b.last_at = c.checked_at_utc"""


def recon_check_count_sql() -> str:
    """Checks (each one's newest row), counted in SQL."""
    return _recon_recount_sql("COUNT(*)", "n_checks")


def recon_equal_count_sql() -> str:
    """Checks whose two numbers are equal, recounted from the values (07 and CLO-68 write MATCH then)."""
    return _recon_recount_sql("COALESCE(COUNT_IF(c.source_value = c.warehouse_value), 0)", "n_equal")


def recon_unequal_count_sql() -> str:
    """Checks whose numbers differ or have a NULL side, recounted from the values (written as DIFF)."""
    return _recon_recount_sql("COALESCE(COUNT_IF(NOT IFNULL(c.source_value = c.warehouse_value, FALSE)), 0)",
                              "n_unequal")


# ---------------------------------------------------------------------------------------------
# id_map coverage
# ---------------------------------------------------------------------------------------------

@dataclass(frozen=True)
class CoverageMeasure:
    key: str        # the value of `measure` in id_map_coverage_sql
    label: str      # what the page calls it
    one_row: str    # what one unit of the total is
    covered: str    # when a unit counts as covered


NO_ID_MAP = "(no id_map version)"   # the category row of 13F CUSIPs that id_map has no version for


COVERAGE_MEASURES = (
    CoverageMeasure(
        "holding_rows", "13F holdings tied to an issuer CIK",
        "a fund × CUSIP holding of the quarter in MART.FACT_FUND_HOLDING "
        "(SH, no put/call, filed by the 13F deadline)",
        "the holding's id_map version (security_sk, valid on the quarter end) has an issuer CIK",
    ),
    CoverageMeasure(
        "holding_value_usd", "13F holding value tied to an issuer CIK (USD)",
        "the same holdings, each counted by its value_usd",
        "the holding's id_map version (security_sk, valid on the quarter end) has an issuer CIK",
    ),
    CoverageMeasure(
        "cusips", "13F CUSIPs tied to an issuer CIK",
        "a CUSIP held in the quarter's 13F (the holdings above, distinct CUSIPs; id_map lists only "
        "the CUSIPs held by at least 2 13F filers, so some have no id_map version)",
        "its id_map version (security_sk, valid on the quarter end) has an issuer CIK",
    ),
    CoverageMeasure(
        "form4_issuers", "Form 4 issuers tied to a 13F CUSIP",
        "an issuer CIK with a Form 4 or 4/A line filed in the quarter in MART.FACT_INSIDER_TXN",
        "one of the quarter's 13F CUSIPs has this issuer CIK in its id_map version",
    ),
)


def _holding_ctes(q: str) -> str:
    return f"""holding AS (   -- 13F: one row per fund x CUSIP of the quarter, with its id_map version
  SELECT h.cusip, h.value_usd, s.security_sk, s.category, s.issuer_cik
  FROM {FUND_HOLDING_TABLE} h
  LEFT JOIN {SECURITY_TABLE} s ON s.security_sk = h.security_sk
  WHERE h.quarter = {q}
), cusip AS (   -- one row per CUSIP held in the quarter's 13F; security_sk is NULL when id_map has no version
  SELECT DISTINCT cusip, security_sk, category, issuer_cik FROM holding
)"""


def id_map_coverage_sql(quarter: str) -> str:
    """One row per coverage measure (COVERAGE_MEASURES): n_covered out of n_total."""
    q = _quarter_literal(quarter)
    return f"""WITH q AS (
  SELECT MIN(date) AS q_start, MAX(date) AS q_end FROM {DATE_TABLE} WHERE quarter = {q}
), {_holding_ctes(q)}, issuer AS (   -- Form 4: one row per issuer CIK with a Form 4 or 4/A line filed in the quarter
  SELECT DISTINCT t.issuer_cik
  FROM {INSIDER_TXN_TABLE} t CROSS JOIN q
  WHERE t.document_type IN ('4', '4/A') AND t.filing_date BETWEEN q.q_start AND q.q_end
    AND t.issuer_cik IS NOT NULL
), linked AS (   -- issuer CIKs that the quarter's 13F CUSIPs are tied to
  SELECT DISTINCT issuer_cik FROM cusip WHERE issuer_cik IS NOT NULL
)
SELECT 'holding_rows' AS measure, COALESCE(COUNT_IF(issuer_cik IS NOT NULL), 0) AS n_covered, COUNT(*) AS n_total
FROM holding
UNION ALL
SELECT 'holding_value_usd', COALESCE(SUM(IFF(issuer_cik IS NOT NULL, value_usd, 0)), 0), COALESCE(SUM(value_usd), 0)
FROM holding
UNION ALL
SELECT 'cusips', COUNT(issuer_cik), COUNT(*)
FROM cusip
UNION ALL
SELECT 'form4_issuers', COUNT(l.issuer_cik), COUNT(*)
FROM issuer i LEFT JOIN linked l ON l.issuer_cik = i.issuer_cik"""


def id_map_categories_sql(quarter: str) -> str:
    """One row per id_map category of the quarter's 13F CUSIPs: its CUSIPs, and how many have an issuer CIK."""
    q = _quarter_literal(quarter)
    return f"""WITH {_holding_ctes(q)}
SELECT category, COUNT(*) AS n_cusips, COUNT(issuer_cik) AS n_with_cik
FROM (SELECT IFF(security_sk IS NULL, '{NO_ID_MAP}', category) AS category, issuer_cik FROM cusip)
GROUP BY category
ORDER BY n_cusips DESC, category"""


def _quarter_end_literal(quarter: str) -> str:
    """'2025Q3' -> '2025-09-30'::DATE, from the quarter string alone (not from DIM_DATE)."""
    _quarter_literal(quarter)   # raises ValueError unless it looks like 2025Q3
    year, n = int(quarter[:4]), int(quarter[5])
    first_of_next = dt.date(year + n // 4, n % 4 * 3 + 1, 1)
    return f"'{first_of_next - dt.timedelta(days=1)}'::DATE"


def coverage_check_sqls(quarter: str) -> dict[str, tuple[str, str]]:
    """For each coverage measure, (SQL for n_covered, SQL for n_total), written apart from id_map_coverage_sql."""
    q, end = _quarter_literal(quarter), _quarter_end_literal(quarter)
    valid = f"s.valid_from <= {end} AND s.valid_to > {end}"
    by_cusip = (f"FROM {FUND_HOLDING_TABLE} h\nLEFT JOIN {SECURITY_TABLE} s ON s.cusip = h.cusip AND {valid}\n"
                f"WHERE h.period_end_date = {end}")
    holdings = f"FROM {FUND_HOLDING_TABLE}\nWHERE period_end_date = {end}"
    tied_ciks = (f"SELECT s.issuer_cik\n  FROM {FUND_HOLDING_TABLE} h\n"
                 f"  JOIN {SECURITY_TABLE} s ON s.cusip = h.cusip AND {valid}\n  WHERE h.period_end_date = {end}")
    filed = f"t.document_type IN ('4', '4/A')\n  AND YEAR(t.filing_date) || 'Q' || QUARTER(t.filing_date) = {q}"
    return {
        "holding_rows": (
            f"SELECT COALESCE(COUNT_IF(s.issuer_cik IS NOT NULL), 0) AS n_covered\n{by_cusip}",
            f"SELECT COUNT(*) AS n_total\n{holdings}",
        ),
        "holding_value_usd": (
            f"SELECT COALESCE(SUM(IFF(s.issuer_cik IS NOT NULL, h.value_usd, 0)), 0) AS n_covered\n{by_cusip}",
            f"SELECT COALESCE(SUM(value_usd), 0) AS n_total\n{holdings}",
        ),
        "cusips": (
            f"SELECT COUNT(DISTINCT h.cusip) AS n_covered\n{by_cusip}\n  AND s.issuer_cik IS NOT NULL",
            f"SELECT COUNT(DISTINCT cusip) AS n_total\n{holdings}",
        ),
        "form4_issuers": (
            (f"SELECT COUNT(DISTINCT t.issuer_cik) AS n_covered\nFROM {INSIDER_TXN_TABLE} t\nWHERE {filed}\n"
             f"  AND t.issuer_cik IN (\n  {tied_ciks})"),
            f"SELECT COUNT(DISTINCT t.issuer_cik) AS n_total\nFROM {INSIDER_TXN_TABLE} t\nWHERE {filed}",
        ),
    }
