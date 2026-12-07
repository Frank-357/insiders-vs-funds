-- snowflake/17_recon_check_view.sql
-- CLO-84 · MART.RECON_CHECK_V: OPS.RECON_CHECK, the P8 check table, for the read-only AGENT role
-- (the data checks page, app/pages/2_Data_checks.py).
-- Decided by Frank in Linear CLO-84 (comment of 12/4): AGENT gets no USAGE on INSIDERS.OPS and keeps
-- reading MART only. It reads this view through the future grant on MART views in 00_setup.sql, as it
-- reads MART.SIGNAL_EVENT_V, so check 2a of 14_agent_access.sql stays as it is.
--
-- Same columns and same rows as OPS.RECON_CHECK, no filter. OPS.RECON_CHECK is written by
-- 07_recon_checks.sql and by ingestion/recon/form4_three_way.py (layers 5 and 6); which rows count as
-- the newest is up to the reader (app/data_checks.py takes each check's newest row).
--
-- Run after 07_recon_checks.sql has created OPS.RECON_CHECK (TRANSFORMER):
--   snow sql -c <connection_name> -f snowflake/17_recon_check_view.sql
-- Re-runnable: CREATE OR REPLACE VIEW. The view runs with the privileges of its owner (TRANSFORMER),
-- so AGENT needs SELECT on the view only; a replaced view is a new object and the future grant
-- applies again. The view reads OPS.RECON_CHECK at query time, so new batches show up without
-- re-running this file.
--
-- Run order: the number is after 16 because 09-16 were already taken when this file was added
-- (11, 12 and 16 by PRs that were still open then; all on main now); the view only needs 07.

USE ROLE TRANSFORMER;
USE WAREHOUSE TEAM6_WH;


-- =====================================================================
-- 1. The view.
-- =====================================================================
CREATE OR REPLACE VIEW INSIDERS.MART.RECON_CHECK_V
  COMMENT = 'OPS.RECON_CHECK for the read-only AGENT role: one row per check per run (CLO-84; snowflake/17_recon_check_view.sql)'
AS
SELECT check_name,
       source_value,
       warehouse_value,
       result,
       checked_at_utc
FROM INSIDERS.OPS.RECON_CHECK;


-- =====================================================================
-- 2. Check: the view has exactly the table's rows (expect n_view = n_source).
-- =====================================================================
SELECT (SELECT COUNT(*) FROM INSIDERS.MART.RECON_CHECK_V) AS n_view,
       (SELECT COUNT(*) FROM INSIDERS.OPS.RECON_CHECK)   AS n_source;
