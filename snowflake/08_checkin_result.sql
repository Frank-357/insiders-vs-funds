-- snowflake/08_checkin_result.sql
-- CLO-71 · P9-2 First result for the check-in: one quarter (2025Q3), four 2x2 cells,
-- excess return over SPY at 30 / 90 / 180 trading days. Read-only: creates nothing.
--
-- Rules (docs/signal_spec.md, config/signals.yaml):
--   * universe and cell come from MART.SIGNAL_COMPANY_QUARTER (06_signal_quarter.sql).
--   * entry = close of the first trading day after event_date (spec 4, D3).
--   * exit  = close on trading_day_seq(entry) + N, N from returns.windows_trading_days (spec 5.1).
--     No price that day: latest close within returns.exit_price_lookback_days trading days before it.
--     Still none: truncate at the stock's last close after entry (spec 5.2, D5), is_truncated = TRUE.
--   * SPY uses the same entry date and the same (possibly truncated) exit date as the stock.
--   * excess = (P_exit / P_entry - 1) - (SPY_exit / SPY_entry - 1), simple buy-and-hold.
--   * prices: MART.FACT_DAILY_PRICE.close_adj_usd, ticker = DIM_SECURITY.price_ticker of the
--     quarter's primary CUSIP, valid on the entry date (spec 5.4).
-- Not done here (check-in shows n / mean / median only, spec 8): renames stitched across tickers
-- (spec 5.3), t-tests, winsorizing, delisting-return sensitivity (CLO-73).
--
-- Run (any role that reads MART and OPS.SIGNAL_CONFIG, e.g. TRANSFORMER):
--   snow sql -c <connection_name> -f snowflake/08_checkin_result.sql -D "QUARTER=2025Q3"
-- Statement 1: one row per company x window (for the per-company chart of cell A).
-- Statement 2: one row per cell x window (the summary table on the slide).

USE WAREHOUSE TEAM6_WH;
USE SCHEMA INSIDERS.MART;

CREATE OR REPLACE TEMPORARY TABLE CR_ROWS AS
WITH cfg AS (
  SELECT config FROM INSIDERS.OPS.SIGNAL_CONFIG QUALIFY ROW_NUMBER() OVER (ORDER BY version DESC) = 1
), win AS (
  SELECT w.value::INT AS n_days FROM cfg, LATERAL FLATTEN(input => cfg.config:returns:windows_trading_days) w
), lookback AS (
  SELECT cfg.config:returns:exit_price_lookback_days::INT AS n FROM cfg
), bench AS (
  SELECT cfg.config:benchmark:ticker::VARCHAR AS ticker FROM cfg
), sig AS (
  SELECT s.issuer_cik, s.quarter, s.primary_cusip, s.ticker, s.cell, s.event_date
  FROM SIGNAL_COMPANY_QUARTER s
  WHERE s.quarter = '<% QUARTER %>' AND s.in_universe
), entry AS (
  SELECT ev.event_date, d.date AS entry_date, d.trading_day_seq AS entry_seq
  FROM (SELECT DISTINCT event_date FROM sig) ev
  JOIN DIM_DATE d ON d.is_trading_day
  WHERE d.date > ev.event_date
  QUALIFY ROW_NUMBER() OVER (PARTITION BY ev.event_date ORDER BY d.date) = 1
), co AS (
  SELECT g.*, e.entry_date, e.entry_seq, sec.price_ticker
  FROM sig g
  JOIN entry e ON e.event_date = g.event_date
  LEFT JOIN DIM_SECURITY sec
    ON sec.cusip = g.primary_cusip AND e.entry_date >= sec.valid_from AND e.entry_date < sec.valid_to
), sched AS (   -- company x window: the scheduled exit day
  SELECT co.*, w.n_days, d.date AS exit_date, d.trading_day_seq AS exit_seq
  FROM co CROSS JOIN win w
  JOIN DIM_DATE d ON d.trading_day_seq = co.entry_seq + w.n_days
), px AS (
  SELECT p.ticker, p.date, p.close_adj_usd, d.trading_day_seq
  FROM FACT_DAILY_PRICE p JOIN DIM_DATE d ON d.date = p.date
  WHERE p.close_adj_usd IS NOT NULL
), spy AS (
  SELECT px.date, px.close_adj_usd FROM px JOIN bench b ON px.ticker = b.ticker
), stock_exit AS (
  SELECT s.issuer_cik, s.n_days,
         MAX(IFF(px.trading_day_seq >= s.exit_seq - lb.n, px.date, NULL)) AS near_exit_date,
         MAX(px.date) AS last_price_date
  FROM sched s
  CROSS JOIN lookback lb
  LEFT JOIN px ON px.ticker = s.price_ticker AND px.date > s.entry_date AND px.date <= s.exit_date
  GROUP BY s.issuer_cik, s.n_days
), eff AS (
  SELECT s.*, x.near_exit_date IS NULL AS is_truncated,
         COALESCE(x.near_exit_date, x.last_price_date, s.entry_date) AS eff_exit_date
  FROM sched s JOIN stock_exit x ON x.issuer_cik = s.issuer_cik AND x.n_days = s.n_days
), spy_exit AS (   -- SPY close on the stock's exit day, or the latest one before it
  SELECT e.issuer_cik, e.n_days, MAX(sp.date) AS spy_exit_date
  FROM eff e JOIN spy sp ON sp.date <= e.eff_exit_date
  GROUP BY e.issuer_cik, e.n_days
)
SELECT e.issuer_cik, e.quarter, e.ticker, e.price_ticker, e.cell, e.n_days,
       e.entry_date, e.exit_date, e.eff_exit_date, e.is_truncated,
       pe.close_adj_usd AS p_entry, pxx.close_adj_usd AS p_exit,
       se.close_adj_usd AS spy_entry, sx.close_adj_usd AS spy_exit,
       pxx.close_adj_usd / pe.close_adj_usd - 1 AS r_stock,
       sx.close_adj_usd / se.close_adj_usd - 1 AS r_spy,
       (pxx.close_adj_usd / pe.close_adj_usd - 1) - (sx.close_adj_usd / se.close_adj_usd - 1) AS excess
FROM eff e
JOIN spy_exit sxd ON sxd.issuer_cik = e.issuer_cik AND sxd.n_days = e.n_days
LEFT JOIN px pe  ON pe.ticker = e.price_ticker AND pe.date = e.entry_date
LEFT JOIN px pxx ON pxx.ticker = e.price_ticker AND pxx.date = e.eff_exit_date
LEFT JOIN spy se ON se.date = e.entry_date
LEFT JOIN spy sx ON sx.date = sxd.spy_exit_date;

-- Statement 1: company x window.
SELECT * FROM CR_ROWS ORDER BY cell, n_days, excess DESC;

-- Statement 2: cell x window. n_missing = rows with no excess (should be 0; entry price is required).
SELECT cell, n_days,
       COUNT(*)                                   AS n,
       COUNT(excess)                              AS n_with_return,
       COUNT(*) - COUNT(excess)                   AS n_missing,
       AVG(excess)                                AS mean_excess,
       MEDIAN(excess)                             AS median_excess,
       COUNT_IF(excess > 0) / NULLIF(COUNT(excess), 0) AS hit_rate,
       STDDEV(excess)                             AS sd_excess,
       AVG(IFF(is_truncated, 1, 0))               AS truncated_share,
       MIN(entry_date)                            AS entry_date,
       MIN(exit_date)                             AS exit_date
FROM CR_ROWS
GROUP BY cell, n_days
ORDER BY DECODE(cell, 'sell_buy', 1, 'sell_nobuy', 2, 'nosell_buy', 3, 'nosell_nobuy', 4), n_days;
