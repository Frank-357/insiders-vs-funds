"""SQL behind the data checks page (CLO-84). No Streamlit import, so it is tested without a connection.

Two parts:

* The reconciliation checks in OPS.RECON_CHECK, the P8 check table (snowflake/07_recon_checks.sql,
  CLO-66): one row per check per run, check_name = '<layer> | <what is compared>'. A batch is the rows
  one run wrote; they share one checked_at_utc. 07 writes its layers in one batch, while CLO-68's
  ingestion/recon/form4_three_way.py writes its layers as a batch of its own, so the newest batch is
  taken per layer: the rows with the latest checked_at_utc of their layer (PR #42 review, suggestion 4).
* The id_map coverage of one quarter, from MART (DIM_SECURITY is the id_map in MART).

The Check SQL is written apart from the page's SQL, so that a wrong filter on the page does not
show up on both sides: the newest batch is found with a GROUP BY join instead of a window function,
MATCH / DIFF are recounted from the two values instead of read from `result`, holdings are tied to
id_map by CUSIP and date instead of security_sk, and the quarter's dates come from the quarter string
instead of DIM_DATE. The quarter is written in as a literal after a format check, as on the other pages.
"""

import datetime as dt
from dataclasses import dataclass

from queries import _quarter_literal

RECON_TABLE = "INSIDERS.OPS.RECON_CHECK"
DATE_TABLE = "INSIDERS.MART.DIM_DATE"
SECURITY_TABLE = "INSIDERS.MART.DIM_SECURITY"
FUND_HOLDING_TABLE = "INSIDERS.MART.FACT_FUND_HOLDING"
INSIDER_TXN_TABLE = "INSIDERS.MART.FACT_INSIDER_TXN"


def _layer(check_name: str) -> str:
    """The layer of a check: the part of check_name before ' | ' (07_recon_checks.sql)."""
    return f"SPLIT_PART({check_name}, ' | ', 1)"


_NEWEST_BATCH_PER_LAYER = f"""WITH latest AS (   -- each layer's newest batch
  SELECT {_layer('check_name')} AS layer, check_name, source_value, warehouse_value, result, checked_at_utc
  FROM {RECON_TABLE}
  QUALIFY checked_at_utc = MAX(checked_at_utc) OVER (PARTITION BY layer)
)"""


def recon_layers_sql() -> str:
    """One row per layer: when its newest batch ran, and how many of the batch's checks are MATCH / DIFF."""
    return f"""{_NEWEST_BATCH_PER_LAYER}
SELECT layer,
       MAX(checked_at_utc) AS checked_at_utc,
       COUNT(*) AS n_checks,
       COUNT_IF(result = 'MATCH') AS n_match,
       COUNT_IF(result = 'DIFF') AS n_diff
FROM latest
GROUP BY layer
ORDER BY layer"""


def recon_diffs_sql() -> str:
    """One row per DIFF check in the newest batches."""
    return f"""{_NEWEST_BATCH_PER_LAYER}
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
JOIN (SELECT {_layer('check_name')} AS layer, MAX(checked_at_utc) AS last_at
      FROM {RECON_TABLE}
      GROUP BY layer) b
  ON b.layer = {_layer('c.check_name')} AND b.last_at = c.checked_at_utc"""


def recon_check_count_sql() -> str:
    """Checks in the newest batches, counted in SQL."""
    return _recon_recount_sql("COUNT(*)", "n_checks")


def recon_equal_count_sql() -> str:
    """Checks whose two numbers are equal, recounted from the values (07 and CLO-68 write MATCH then)."""
    return _recon_recount_sql("COUNT_IF(c.source_value = c.warehouse_value)", "n_equal")


def recon_unequal_count_sql() -> str:
    """Checks whose numbers differ or have a NULL side, recounted from the values (written as DIFF)."""
    return _recon_recount_sql("COUNT_IF(NOT IFNULL(c.source_value = c.warehouse_value, FALSE))", "n_unequal")


# ---------------------------------------------------------------------------------------------
# id_map coverage
# ---------------------------------------------------------------------------------------------

@dataclass(frozen=True)
class CoverageMeasure:
    key: str        # the value of `measure` in id_map_coverage_sql
    label: str      # what the page calls it
    one_row: str    # what one unit of the total is
    covered: str    # when a unit counts as covered


COVERAGE_MEASURES = (
    CoverageMeasure(
        "holding_rows", "13F holdings tied to an issuer CIK",
        "a fund × CUSIP holding of the quarter in MART.FACT_FUND_HOLDING "
        "(SH, no put/call, filed by the 13F deadline)",
        "the CUSIP's id_map row has an issuer CIK",
    ),
    CoverageMeasure(
        "holding_value_usd", "13F holding value tied to an issuer CIK (USD)",
        "the same holdings, each counted by its value_usd",
        "the CUSIP's id_map row has an issuer CIK",
    ),
    CoverageMeasure(
        "id_map_cusips", "id_map CUSIPs with an issuer CIK",
        "a CUSIP in the quarter's id_map (the MART.DIM_SECURITY version valid at the quarter end; "
        "id_map lists the CUSIPs held by at least 2 13F filers)",
        "issuer_cik is filled",
    ),
    CoverageMeasure(
        "form4_issuers", "Form 4 issuers that id_map ties to a CUSIP",
        "an issuer CIK with a Form 4 or 4/A line filed in the quarter in MART.FACT_INSIDER_TXN",
        "a CUSIP in the quarter's id_map has this issuer CIK",
    ),
)


def _id_map_ctes(q: str) -> str:
    return f"""q AS (
  SELECT MIN(date) AS q_start, MAX(date) AS q_end FROM {DATE_TABLE} WHERE quarter = {q}
), id_map AS (   -- the version valid at the quarter end: one row per CUSIP
  SELECT s.cusip, s.category, s.issuer_cik
  FROM {SECURITY_TABLE} s CROSS JOIN q
  WHERE q.q_end >= s.valid_from AND q.q_end < s.valid_to
)"""


def id_map_coverage_sql(quarter: str) -> str:
    """One row per coverage measure (COVERAGE_MEASURES): n_covered out of n_total."""
    q = _quarter_literal(quarter)
    return f"""WITH {_id_map_ctes(q)}, holding AS (   -- 13F: one row per fund x CUSIP of the quarter
  SELECT h.value_usd, s.issuer_cik
  FROM {FUND_HOLDING_TABLE} h
  LEFT JOIN {SECURITY_TABLE} s ON s.security_sk = h.security_sk
  WHERE h.quarter = {q}
), issuer AS (   -- Form 4: one row per issuer CIK with a Form 4 or 4/A line filed in the quarter
  SELECT DISTINCT t.issuer_cik
  FROM {INSIDER_TXN_TABLE} t CROSS JOIN q
  WHERE t.document_type IN ('4', '4/A') AND t.filing_date BETWEEN q.q_start AND q.q_end
), linked AS (   -- issuer CIKs that id_map ties a CUSIP to
  SELECT DISTINCT issuer_cik FROM id_map WHERE issuer_cik IS NOT NULL
)
SELECT 'holding_rows' AS measure, COUNT_IF(issuer_cik IS NOT NULL) AS n_covered, COUNT(*) AS n_total
FROM holding
UNION ALL
SELECT 'holding_value_usd', SUM(IFF(issuer_cik IS NOT NULL, value_usd, 0)), SUM(value_usd)
FROM holding
UNION ALL
SELECT 'id_map_cusips', COUNT(issuer_cik), COUNT(*)
FROM id_map
UNION ALL
SELECT 'form4_issuers', COUNT(l.issuer_cik), COUNT(*)
FROM issuer i LEFT JOIN linked l ON l.issuer_cik = i.issuer_cik"""


def id_map_categories_sql(quarter: str) -> str:
    """One row per id_map category: its CUSIPs, and how many of them have an issuer CIK."""
    q = _quarter_literal(quarter)
    return f"""WITH {_id_map_ctes(q)}
SELECT category, COUNT(*) AS n_cusips, COUNT(issuer_cik) AS n_with_cik
FROM id_map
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
    id_map = f"FROM {SECURITY_TABLE} s\nWHERE {valid}"
    filed = f"t.document_type IN ('4', '4/A')\n  AND YEAR(t.filing_date) || 'Q' || QUARTER(t.filing_date) = {q}"
    return {
        "holding_rows": (
            f"SELECT COUNT_IF(s.issuer_cik IS NOT NULL) AS n_covered\n{by_cusip}",
            f"SELECT COUNT(*) AS n_total\n{holdings}",
        ),
        "holding_value_usd": (
            f"SELECT SUM(IFF(s.issuer_cik IS NOT NULL, h.value_usd, 0)) AS n_covered\n{by_cusip}",
            f"SELECT SUM(value_usd) AS n_total\n{holdings}",
        ),
        "id_map_cusips": (
            f"SELECT COUNT(DISTINCT s.cusip) AS n_covered\n{id_map}\n  AND s.issuer_cik IS NOT NULL",
            f"SELECT COUNT(DISTINCT s.cusip) AS n_total\n{id_map}",
        ),
        "form4_issuers": (
            (f"SELECT COUNT(DISTINCT t.issuer_cik) AS n_covered\nFROM {INSIDER_TXN_TABLE} t\n"
             f"JOIN {SECURITY_TABLE} s ON s.issuer_cik = t.issuer_cik AND {valid}\nWHERE {filed}"),
            f"SELECT COUNT(DISTINCT t.issuer_cik) AS n_total\nFROM {INSIDER_TXN_TABLE} t\nWHERE {filed}",
        ),
    }
