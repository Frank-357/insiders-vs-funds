-- deploy/sync/snowflake_service_user.sql
-- 2026-12-06 已用 SECURITYADMIN 跑过（Frank 的连接 team6_v2，Claude 执行）。重跑要有权限的角色（SECURITYADMIN；ACCOUNTADMIN 也可以）。
-- CLO-47 · The Snowflake side of the Cloud Run Job cloudsql-sync (deploy/sync/): a service user that logs in
-- with a key pair only, and a role that can do exactly what ingestion/sync/cloudsql_to_snowflake.py does.
--
--   snow sql -c <admin_connection_name> -f deploy/sync/snowflake_service_user.sql -D "PUBLIC_KEY=<one line>"
--
-- PUBLIC_KEY is the body of the public key file, without the BEGIN/END lines and without line breaks
-- (deploy/sync/README.md step 1 makes the key pair and prints this line). A public key is not a secret,
-- but it is still not written into this file; it comes in with -D. Without -D the CLI stops with
-- "SQL rendering error" before running anything. The private key never goes to Snowflake.
--
-- Re-runnable: IF NOT EXISTS on the role and the user; ALTER USER sets the key again; grants are idempotent.
--
-- What the sync does, and the privilege each step needs:
--   last_watermark / run rows   SELECT, INSERT on OPS.CLOUDSQL_SYNC_RUN
--   target_types                reads INFORMATION_SCHEMA.COLUMNS: shows only tables the role can use
--   USE SCHEMA INSIDERS.RAW     USAGE on the database and on RAW
--   upload()                    CREATE TABLE on RAW (TEMPORARY TMP_* tables), CREATE STAGE and CREATE FILE
--                               FORMAT on RAW (write_pandas makes a temporary stage and file format)
--   MERGE / DELETE + INSERT     SELECT, INSERT, UPDATE, DELETE on the 7 RAW.CLOUDSQL_* tables
--   live_latency                SELECT on RAW.CLOUDSQL_FILING
-- Nothing on STAGING or MART, no other RAW table. If a privilege turns out to be missing on the first run,
-- the run writes a 'failed' row with the Snowflake error (or, if that row cannot be written either, the
-- error is in the job's log). Fallback that is known to work (Tianrun's 11/30 and 12/2 runs used it):
-- GRANT ROLE TRANSFORMER TO USER SVC_CLOUDSQL_SYNC and deploy with SYNC_SNOWFLAKE_ROLE=TRANSFORMER.

USE ROLE SECURITYADMIN;


-- =====================================================================
-- 1. Role CLOUDSQL_SYNC: write the sync's own tables, nothing else.
-- =====================================================================
CREATE ROLE IF NOT EXISTS CLOUDSQL_SYNC COMMENT = 'CLO-47: Cloud Run Job cloudsql-sync (deploy/sync/)';
GRANT ROLE CLOUDSQL_SYNC TO ROLE SYSADMIN;

GRANT USAGE ON WAREHOUSE TEAM6_WH TO ROLE CLOUDSQL_SYNC;
GRANT USAGE ON DATABASE INSIDERS TO ROLE CLOUDSQL_SYNC;
GRANT USAGE ON SCHEMA INSIDERS.RAW TO ROLE CLOUDSQL_SYNC;
GRANT USAGE ON SCHEMA INSIDERS.OPS TO ROLE CLOUDSQL_SYNC;
GRANT CREATE TABLE, CREATE STAGE, CREATE FILE FORMAT ON SCHEMA INSIDERS.RAW TO ROLE CLOUDSQL_SYNC;

GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE INSIDERS.RAW.CLOUDSQL_FILING TO ROLE CLOUDSQL_SYNC;
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE INSIDERS.RAW.CLOUDSQL_COMPANY TO ROLE CLOUDSQL_SYNC;
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE INSIDERS.RAW.CLOUDSQL_REPORTING_OWNER TO ROLE CLOUDSQL_SYNC;
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE INSIDERS.RAW.CLOUDSQL_FILING_OWNER TO ROLE CLOUDSQL_SYNC;
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE INSIDERS.RAW.CLOUDSQL_TRANSACTION_LINE TO ROLE CLOUDSQL_SYNC;
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE INSIDERS.RAW.CLOUDSQL_FOOTNOTE TO ROLE CLOUDSQL_SYNC;
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE INSIDERS.RAW.CLOUDSQL_TRANSACTION_LINE_FOOTNOTE TO ROLE CLOUDSQL_SYNC;
GRANT SELECT, INSERT ON TABLE INSIDERS.OPS.CLOUDSQL_SYNC_RUN TO ROLE CLOUDSQL_SYNC;


-- =====================================================================
-- 2. Service user: key pair only (TYPE = SERVICE has no password and no MFA prompt), one role,
--    secondary roles off, statements capped at 30 minutes (the job's task timeout).
-- =====================================================================
CREATE USER IF NOT EXISTS SVC_CLOUDSQL_SYNC
  TYPE = SERVICE
  DEFAULT_ROLE = CLOUDSQL_SYNC
  DEFAULT_WAREHOUSE = TEAM6_WH
  DEFAULT_NAMESPACE = INSIDERS.RAW
  DEFAULT_SECONDARY_ROLES = ()
  COMMENT = 'CLO-47: Cloud Run Job cloudsql-sync; key pair in Secret Manager snowflake-sync-key';
ALTER USER SVC_CLOUDSQL_SYNC SET RSA_PUBLIC_KEY = '<% PUBLIC_KEY %>';
ALTER USER SVC_CLOUDSQL_SYNC SET STATEMENT_TIMEOUT_IN_SECONDS = 1800;
GRANT ROLE CLOUDSQL_SYNC TO USER SVC_CLOUDSQL_SYNC;


-- =====================================================================
-- 3. Checks.
-- =====================================================================
-- 3a. The key is set: RSA_PUBLIC_KEY_FP has a value (SHA256:...) that matches the fingerprint printed by
--     deploy/sync/README.md step 1; TYPE is SERVICE.
DESC USER SVC_CLOUDSQL_SYNC;
SELECT "property", "value"
FROM TABLE(RESULT_SCAN(LAST_QUERY_ID()))
WHERE "property" IN ('TYPE', 'RSA_PUBLIC_KEY_FP', 'DEFAULT_ROLE', 'DEFAULT_SECONDARY_ROLES');
-- has_password false, has_rsa_public_key true.
SHOW USERS LIKE 'SVC_CLOUDSQL_SYNC';
SELECT "name", "type", "has_password", "has_rsa_public_key", "disabled"
FROM TABLE(RESULT_SCAN(LAST_QUERY_ID()));

-- 3b. The role has only what section 1 grants. Expect 0 rows.
SHOW GRANTS TO ROLE CLOUDSQL_SYNC;
SELECT "privilege", "granted_on", "name"
FROM TABLE(RESULT_SCAN(LAST_QUERY_ID()))
WHERE NOT ("privilege" = 'USAGE' AND "granted_on" IN ('WAREHOUSE', 'DATABASE'))
  AND NOT ("privilege" = 'USAGE' AND "granted_on" = 'SCHEMA' AND "name" IN ('INSIDERS.RAW', 'INSIDERS.OPS'))
  AND NOT ("privilege" IN ('CREATE TABLE', 'CREATE STAGE', 'CREATE FILE FORMAT') AND "name" = 'INSIDERS.RAW')
  AND NOT ("granted_on" = 'TABLE' AND "name" LIKE 'INSIDERS.RAW.CLOUDSQL_%'
           AND "privilege" IN ('SELECT', 'INSERT', 'UPDATE', 'DELETE'))
  AND NOT ("granted_on" = 'TABLE' AND "name" = 'INSIDERS.OPS.CLOUDSQL_SYNC_RUN' AND "privilege" IN ('SELECT', 'INSERT'));
