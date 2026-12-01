-- snowflake/13_signal_event_view.sql
-- CLO-85 · MART.SIGNAL_EVENT_V: the one place the app and the MCP server read signal events from
-- (one row per candidate company x signal quarter: universe, the two signals, the 2x2 cell).
-- Decided by Frank in Linear CLO-65 (comment of 11/28, item 7): readers go through this view, so
-- moving them from the check-in table to the full backtest changes no reader.
--
-- Source today: MART.SIGNAL_COMPANY_QUARTER (06_signal_quarter.sql). 2025Q3 only, signals.yaml v3.
--   06 stays as the check-in v3 record; it is not rewritten for v4.
-- Source after the full backtest: MART.BACKTEST_EVENT (11_backtest.sql, CLO-72 / PR #56), every
--   quarter 2018Q1-2025Q3, signals.yaml v4. Once 11 has really run, the view is replaced with the
--   body in section 3 (same columns, same order, same names), so the app and the MCP server do not
--   change.
--
-- Columns: Frank's list (CLO-65 item 7), in that order. All 16 exist in both sources under the same
-- name, except ticker:
--   ticker  from SIGNAL_COMPANY_QUARTER.ticker: the id_map ticker of the company's primary CUSIP.
--           from BACKTEST_EVENT.price_ticker: the price-table ticker that had the entry close
--           (D10 rule B). The ticker to show next to a company, not a key for prices over time
--           (prices go by DIM_SECURITY.price_ticker valid on the date, data_model.md).
-- No column is NULL-filled or derived today: SIGNAL_COMPANY_QUARTER has all 16.
-- What changes for readers when the source switches (values, not columns):
--   * quarter: 2025Q3 only -> 2018Q1-2025Q3.
--   * exclude_reason: BACKTEST_EVENT adds no_price_security (no eligible CUSIP with a ticker last
--     quarter), checked before no_entry_price.
--   * n_holders / n_holders_prev: v3 counts the distinct 13F filers of one primary CUSIP; v4 counts
--     distinct funds over all of the company's eligible common shares (D10 rule A).
--   * config_version: 3 -> the version of signals.yaml v4 in OPS.SIGNAL_CONFIG.
-- Left out on purpose: SIGNAL_COMPANY_QUARTER.primary_cusip and passes_health_screen, and the
-- backtest-only columns (prev_quarter, growth_cutoff, entry_date, price_cusip, entry_price_usd, ...).
-- Neither the app nor the MCP server reads them; read the tables when you need them. Returns are in
-- MART.EVENT_RETURN, joined on (issuer_cik, quarter).
--
-- Run after 06_signal_quarter.sql (TRANSFORMER):
--   snow sql -c <connection_name> -f snowflake/13_signal_event_view.sql
-- Re-runnable: CREATE OR REPLACE VIEW. The AGENT role (read-only, app and MCP) reads the view through
-- the future grant on MART views in 00_setup.sql; a replaced view is a new object, so it applies again.
--
-- Run order: the number is after 11 because 09-12 are taken by open PRs, although today the view only
-- needs 06. When 11 starts repointing the view, this file must switch to the section 3 body in the
-- same change (or go away); otherwise running the files in number order would point the view back
-- at SIGNAL_COMPANY_QUARTER after 11 has run.

USE ROLE TRANSFORMER;
USE WAREHOUSE TEAM6_WH;


-- =====================================================================
-- 1. The view, over the check-in table.
-- =====================================================================
CREATE OR REPLACE VIEW INSIDERS.MART.SIGNAL_EVENT_V
  COMMENT = 'Signal events for the app and MCP: company x signal quarter, universe, signals, 2x2 cell (CLO-85; snowflake/13_signal_event_view.sql). Source: MART.SIGNAL_COMPANY_QUARTER (2025Q3, signals.yaml v3)'
AS
SELECT issuer_cik,
       quarter,
       ticker,
       in_universe,
       exclude_reason,
       n_insider_sellers,
       insider_signal_date,
       is_insider_selling,
       n_holders,
       n_holders_prev,
       holder_growth_pct,
       holder_growth_pctile,
       is_fund_buying,
       cell,
       event_date,
       config_version
FROM INSIDERS.MART.SIGNAL_COMPANY_QUARTER;


-- =====================================================================
-- 2. Check: the view has exactly the source's rows (expect n_view = n_source).
-- =====================================================================
SELECT (SELECT COUNT(*) FROM INSIDERS.MART.SIGNAL_EVENT_V)          AS n_view,
       (SELECT COUNT(*) FROM INSIDERS.MART.SIGNAL_COMPANY_QUARTER) AS n_source;


-- =====================================================================
-- 3. After 11_backtest.sql has really run (CLO-72): the same view over MART.BACKTEST_EVENT.
--    Not run by this file. Same 16 columns in the same order; only ticker is renamed.
-- =====================================================================
-- CREATE OR REPLACE VIEW INSIDERS.MART.SIGNAL_EVENT_V
--   COMMENT = 'Signal events for the app and MCP: company x signal quarter, universe, signals, 2x2 cell (CLO-85; snowflake/13_signal_event_view.sql). Source: MART.BACKTEST_EVENT (2018Q1-2025Q3, signals.yaml v4)'
-- AS
-- SELECT issuer_cik,
--        quarter,
--        price_ticker AS ticker,
--        in_universe,
--        exclude_reason,
--        n_insider_sellers,
--        insider_signal_date,
--        is_insider_selling,
--        n_holders,
--        n_holders_prev,
--        holder_growth_pct,
--        holder_growth_pctile,
--        is_fund_buying,
--        cell,
--        event_date,
--        config_version
-- FROM INSIDERS.MART.BACKTEST_EVENT;
