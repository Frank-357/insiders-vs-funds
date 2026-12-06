-- deploy/app/snowflake_service_user.sql
-- 2026-12-06 已用 SECURITYADMIN 跑过（Frank 的连接 team6_v2，Claude 执行）。重跑要有权限的角色（SECURITYADMIN；ACCOUNTADMIN 也可以）。
-- CLO-80 · The Snowflake side of the Cloud Run service insiders-app (deploy/app/): a read-only service user
-- that logs in with a key pair only and has one role, AGENT.
--
--   snow sql -c <admin_connection_name> -f deploy/app/snowflake_service_user.sql -D "PUBLIC_KEY=<one line>"
--
-- PUBLIC_KEY is the body of the public key file, without the BEGIN/END lines and without line breaks
-- (deploy/app/README.md step 1 makes the key pair and prints this line). It comes in with -D, like the user
-- name in snowflake/14_agent_access.sql; without -D the CLI stops with "SQL rendering error" before running
-- anything. The private key never goes to Snowflake.
--
-- Creates no role and grants AGENT nothing new: the app's service user uses AGENT itself, no separate app
-- role (Frank, PR #90). AGENT comes from snowflake/00_setup.sql section 2: USAGE on TEAM6_WH, INSIDERS and
-- INSIDERS.MART, SELECT on MART's tables and views (future grants). That is exactly what the app reads, all
-- in MART (deploy/tests/test_deploy_files.py checks every app module): SIGNAL_EVENT_V, DIM_COMPANY,
-- DIM_SECURITY, DIM_DATE, FACT_DAILY_PRICE, FACT_INSIDER_TXN, BRIDGE_FILING_OWNER, FACT_FUND_HOLDING
-- (app/queries.py), and RECON_CHECK_V (app/data_checks.py, the Data checks page; the view over
-- OPS.RECON_CHECK from snowflake/17_recon_check_view.sql). The signal rules come from config/signals.yaml in
-- the image. Checked read-only on 12/6: SHOW GRANTS TO ROLE AGENT lists only USAGE on the warehouse, the
-- database and MART, and SELECT on MART's 10 tables and the views MART.SIGNAL_EVENT_V and
-- MART.RECON_CHECK_V; a session with role AGENT and secondary roles off reads MART.RECON_CHECK_V.
--
-- Secondary roles (14_agent_access.sql): a session also gets the privileges of the user's other roles unless
-- secondary roles are off. This user has only AGENT, and DEFAULT_SECONDARY_ROLES = () turns them off anyway.
--
-- Re-runnable: IF NOT EXISTS on the user; ALTER USER sets the key again; the grant is idempotent.

USE ROLE SECURITYADMIN;


-- =====================================================================
-- 1. Service user: key pair only (TYPE = SERVICE has no password and no MFA prompt), role AGENT only,
--    secondary roles off. Queries capped at 120 s: the page queries are reads of MART; a runaway one
--    should not keep TEAM6_WH running.
-- =====================================================================
CREATE USER IF NOT EXISTS SVC_STREAMLIT_APP
  TYPE = SERVICE
  DEFAULT_ROLE = AGENT
  DEFAULT_WAREHOUSE = TEAM6_WH
  DEFAULT_NAMESPACE = INSIDERS.MART
  DEFAULT_SECONDARY_ROLES = ()
  COMMENT = 'CLO-80: Cloud Run service insiders-app, read-only; key pair in Secret Manager snowflake-app-key';
ALTER USER SVC_STREAMLIT_APP SET RSA_PUBLIC_KEY = '<% PUBLIC_KEY %>';
ALTER USER SVC_STREAMLIT_APP SET STATEMENT_TIMEOUT_IN_SECONDS = 120;
GRANT ROLE AGENT TO USER SVC_STREAMLIT_APP;


-- =====================================================================
-- 2. Checks.
-- =====================================================================
-- 2a. The key is set: RSA_PUBLIC_KEY_FP has a value (SHA256:...) that matches the fingerprint printed by
--     deploy/app/README.md step 1; TYPE is SERVICE; DEFAULT_ROLE is AGENT.
DESC USER SVC_STREAMLIT_APP;
SELECT "property", "value"
FROM TABLE(RESULT_SCAN(LAST_QUERY_ID()))
WHERE "property" IN ('TYPE', 'RSA_PUBLIC_KEY_FP', 'DEFAULT_ROLE', 'DEFAULT_SECONDARY_ROLES');
-- has_password false, has_rsa_public_key true.
SHOW USERS LIKE 'SVC_STREAMLIT_APP';
SELECT "name", "type", "has_password", "has_rsa_public_key", "disabled"
FROM TABLE(RESULT_SCAN(LAST_QUERY_ID()));

-- 2b. The user has exactly one role, AGENT. Expect 1 row.
SHOW GRANTS TO USER SVC_STREAMLIT_APP;

-- 2c. AGENT can still only read MART (same check as 14_agent_access.sql 2a). Expect 0 rows.
SHOW GRANTS TO ROLE AGENT;
SELECT "privilege", "granted_on", "name"
FROM TABLE(RESULT_SCAN(LAST_QUERY_ID()))
WHERE NOT ("privilege" = 'USAGE' AND "granted_on" IN ('WAREHOUSE', 'DATABASE'))
  AND NOT ("privilege" = 'USAGE' AND "granted_on" = 'SCHEMA' AND "name" = 'INSIDERS.MART')
  AND NOT ("privilege" = 'SELECT' AND "granted_on" IN ('TABLE', 'VIEW') AND "name" LIKE 'INSIDERS.MART.%');
