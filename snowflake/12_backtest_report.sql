-- snowflake/12_backtest_report.sql
-- CLO-72 · P9-3 The 2x2 tables of the full-history backtest, from MART.BACKTEST_EVENT and
-- MART.EVENT_RETURN (11_backtest.sql). Writes no MART table: only session temporary tables.
--
-- Spec section 8 order: the sample size of cell A is checked first, from counts only. If it is
-- below reporting.min_group_a_stock_quarters stock-quarters or reporting.min_group_a_quarters
-- quarters, the script stops before any return is shown: relax the threshold first, by the CLO-24
-- rules, without having seen returns.
--
-- Run (any role that reads MART and OPS.SIGNAL_CONFIG, e.g. TRANSFORMER):
--   snow sql -c <connection_name> -f snowflake/12_backtest_report.sql
-- Statement 1: universe and cells per quarter (counts only).
-- Statement 2: the cell A sample-size check, then the stop.
-- Statement 3: cell x window over every quarter (the main table).
-- Statement 4: A - C, A - B and (A - B) - (C - D), by window.
-- Statement 5: quarter x cell x window (input of the clustered tests in CLO-73).
-- Rows for analysis/backtest_check.py: SELECT * FROM INSIDERS.MART.EVENT_RETURN, saved as CSV.
--
-- Main result = every in-universe event, truncated ones included (data_model.md, spec 5.2);
-- no_price_after_entry rows count in n but have no return; window_not_available rows are left out
-- (11_backtest.sql 7c shows how many). Simple t and 95% interval are a reference only, shown when
-- the cell has at least reporting.min_cell_n returns; the real tests are in CLO-73.

USE WAREHOUSE TEAM6_WH;
USE SCHEMA INSIDERS.MART;

CREATE OR REPLACE TEMPORARY TABLE RP_P AS
SELECT version                                          AS config_version,
       config:reporting:min_cell_n::INT                 AS min_cell_n,
       config:reporting:min_group_a_stock_quarters::INT AS min_a_stock_quarters,
       config:reporting:min_group_a_quarters::INT       AS min_a_quarters
FROM INSIDERS.OPS.SIGNAL_CONFIG
QUALIFY ROW_NUMBER() OVER (ORDER BY version DESC) = 1;

-- The tables must come from the current config version.
EXECUTE IMMEDIATE $$
DECLARE
  stale EXCEPTION (-20111, 'MART.BACKTEST_EVENT or MART.EVENT_RETURN was built with another signals.yaml version than the latest in OPS.SIGNAL_CONFIG. Re-run 11_backtest.sql.');
BEGIN
  IF (EXISTS (SELECT 1 FROM BACKTEST_EVENT WHERE config_version <> (SELECT config_version FROM RP_P))
      OR EXISTS (SELECT 1 FROM EVENT_RETURN WHERE config_version <> (SELECT config_version FROM RP_P))) THEN
    RAISE stale;
  END IF;
  RETURN 'tables match config';
END;
$$;


-- Statement 1: universe and cells per quarter. fund_source: where 11 took the fund side from (gold, or
-- fact_fund_holding = fallback (c), P9-6); say which in any table shown.
SELECT quarter,
       LISTAGG(DISTINCT fund_source, ',') AS fund_source,
       COUNT_IF(in_universe)            AS in_universe,
       COUNT_IF(cell = 'sell_buy')      AS a_sell_buy,
       COUNT_IF(cell = 'sell_nobuy')    AS b_sell_nobuy,
       COUNT_IF(cell = 'nosell_buy')    AS c_nosell_buy,
       COUNT_IF(cell = 'nosell_nobuy')  AS d_nosell_nobuy,
       MAX(growth_cutoff)               AS growth_cutoff,
       MIN(entry_date)                  AS entry_date
FROM BACKTEST_EVENT
GROUP BY quarter
ORDER BY quarter;


-- Statement 2: cell A sample size (spec 8, D7), counts only.
CREATE OR REPLACE TEMPORARY TABLE RP_GATE AS
SELECT COUNT(e.issuer_cik)          AS a_stock_quarters,
       COUNT(DISTINCT e.quarter)    AS a_quarters,
       p.min_a_stock_quarters, p.min_a_quarters,
       COUNT(e.issuer_cik) >= p.min_a_stock_quarters AND COUNT(DISTINCT e.quarter) >= p.min_a_quarters AS passes
FROM RP_P p
LEFT JOIN BACKTEST_EVENT e ON e.cell = 'sell_buy'
GROUP BY p.min_a_stock_quarters, p.min_a_quarters;

SELECT * FROM RP_GATE;

EXECUTE IMMEDIATE $$
DECLARE
  too_few EXCEPTION (-20112, 'Cell A is below the reporting minimum (statement 2). Spec 8: relax the threshold by the CLO-24 rules before looking at returns, then re-run 11 and 12.');
BEGIN
  IF (EXISTS (SELECT 1 FROM RP_GATE WHERE NOT passes)) THEN
    RAISE too_few;
  END IF;
  RETURN 'cell A sample size ok';
END;
$$;


-- Statement 3: cell x window, every quarter.
CREATE OR REPLACE TEMPORARY TABLE RP_ROWS AS
SELECT * FROM EVENT_RETURN WHERE return_status <> 'window_not_available';

SELECT r.cell, r.window_trading_days,
       COUNT(*)                                                     AS n,
       COUNT(r.excess_return)                                       AS n_with_return,
       COUNT(DISTINCT r.quarter)                                    AS n_quarters,
       AVG(r.excess_return)                                         AS mean_excess,
       MEDIAN(r.excess_return)                                      AS median_excess,
       COUNT_IF(r.excess_return > 0)::FLOAT / NULLIF(COUNT(r.excess_return), 0) AS hit_rate,
       STDDEV(r.excess_return)                                      AS sd_excess,
       AVG(IFF(r.is_truncated, 1, 0))                               AS truncated_share,
       IFF(COUNT(r.excess_return) >= MAX(p.min_cell_n),
           AVG(r.excess_return) / (STDDEV(r.excess_return) / SQRT(COUNT(r.excess_return))), NULL) AS t_simple,
       IFF(COUNT(r.excess_return) >= MAX(p.min_cell_n),
           AVG(r.excess_return) - 1.96 * STDDEV(r.excess_return) / SQRT(COUNT(r.excess_return)), NULL) AS ci95_low,
       IFF(COUNT(r.excess_return) >= MAX(p.min_cell_n),
           AVG(r.excess_return) + 1.96 * STDDEV(r.excess_return) / SQRT(COUNT(r.excess_return)), NULL) AS ci95_high,
       IFF(COUNT(r.excess_return) < MAX(p.min_cell_n), 'small sample: n only', NULL) AS note
FROM RP_ROWS r CROSS JOIN RP_P p
GROUP BY r.cell, r.window_trading_days
ORDER BY DECODE(r.cell, 'sell_buy', 1, 'sell_nobuy', 2, 'nosell_buy', 3, 'nosell_nobuy', 4), r.window_trading_days;


-- Statement 4: the comparisons of spec 6, on means and on medians (difference of the cell medians).
WITH m AS (
  SELECT cell, window_trading_days, AVG(excess_return) AS mean_x, MEDIAN(excess_return) AS median_x
  FROM RP_ROWS GROUP BY cell, window_trading_days
), w AS (
  SELECT window_trading_days,
         MAX(IFF(cell = 'sell_buy', mean_x, NULL))       AS a_mean,
         MAX(IFF(cell = 'sell_nobuy', mean_x, NULL))     AS b_mean,
         MAX(IFF(cell = 'nosell_buy', mean_x, NULL))     AS c_mean,
         MAX(IFF(cell = 'nosell_nobuy', mean_x, NULL))   AS d_mean,
         MAX(IFF(cell = 'sell_buy', median_x, NULL))     AS a_median,
         MAX(IFF(cell = 'sell_nobuy', median_x, NULL))   AS b_median,
         MAX(IFF(cell = 'nosell_buy', median_x, NULL))   AS c_median,
         MAX(IFF(cell = 'nosell_nobuy', median_x, NULL)) AS d_median
  FROM m GROUP BY window_trading_days
)
SELECT window_trading_days,
       a_mean - c_mean                          AS a_minus_c_mean,      -- funds buying: does insider selling carry bad news?
       a_mean - b_mean                          AS a_minus_b_mean,      -- insiders selling: does fund buying help?
       (a_mean - b_mean) - (c_mean - d_mean)    AS interaction_mean,
       a_median - c_median                      AS a_minus_c_median,
       a_median - b_median                      AS a_minus_b_median,
       (a_median - b_median) - (c_median - d_median) AS interaction_median
FROM w
ORDER BY window_trading_days;


-- Statement 5: quarter x cell x window.
SELECT quarter, cell, window_trading_days,
       COUNT(*)                AS n,
       COUNT(excess_return)    AS n_with_return,
       AVG(excess_return)      AS mean_excess,
       MEDIAN(excess_return)   AS median_excess,
       AVG(IFF(is_truncated, 1, 0)) AS truncated_share
FROM RP_ROWS
GROUP BY quarter, cell, window_trading_days
ORDER BY quarter, DECODE(cell, 'sell_buy', 1, 'sell_nobuy', 2, 'nosell_buy', 3, 'nosell_nobuy', 4), window_trading_days;
