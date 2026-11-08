-- snowflake/00_setup.sql
-- CLO-28 · P1-3 Snowflake account setup (schemas, warehouse, roles, storage integration)
--
-- Covers steps 1, 2, 4 and 6 of CLO-28. Step 3 (CREATE USER) contains temporary
-- passwords and is run separately; it is not in this file.
-- Every statement is idempotent (IF NOT EXISTS; repeated GRANTs are no-ops), so the
-- whole file can be re-run, e.g. when migrating to a new trial account (P7-8).
--
-- The bucket name is not hard-coded. It comes from GCS_BUCKET in your .env:
--   set -a; source .env; set +a
--   snow sql -c <connection_name> -f snowflake/00_setup.sql -D "GCS_BUCKET=$GCS_BUCKET"
-- Without -D the CLI stops with "SQL rendering error" before running anything.
-- Sections 4 and 6 need the CLO-27 bucket; section 6 also needs step 5 (GCP side) done.
-- Do not put the account identifier, user names or passwords in this file.


-- =====================================================================
-- 1. Database, schemas, warehouse, credit guard (ACCOUNTADMIN)
-- =====================================================================
USE ROLE ACCOUNTADMIN;
CREATE DATABASE IF NOT EXISTS INSIDERS;
CREATE SCHEMA IF NOT EXISTS INSIDERS.RAW;      -- loaded as-is
CREATE SCHEMA IF NOT EXISTS INSIDERS.STAGING;  -- cleaned, deduplicated
CREATE SCHEMA IF NOT EXISTS INSIDERS.MART;     -- star schema, signals
CREATE SCHEMA IF NOT EXISTS INSIDERS.OPS;      -- reconciliation, load logs
CREATE WAREHOUSE IF NOT EXISTS TEAM6_WH
  WAREHOUSE_SIZE = XSMALL AUTO_SUSPEND = 60 AUTO_RESUME = TRUE INITIALLY_SUSPENDED = TRUE;
CREATE RESOURCE MONITOR IF NOT EXISTS TEAM6_RM WITH CREDIT_QUOTA = 100  -- adjust to remaining trial credits
  TRIGGERS ON 80 PERCENT DO NOTIFY ON 100 PERCENT DO SUSPEND;
ALTER WAREHOUSE TEAM6_WH SET RESOURCE_MONITOR = TEAM6_RM;


-- =====================================================================
-- 2. Roles
--    TRANSFORMER inherits LOADER, so it can also read/write RAW and inherits
--    USAGE on the warehouse and database.
-- =====================================================================
CREATE ROLE IF NOT EXISTS LOADER;       -- loads into RAW
CREATE ROLE IF NOT EXISTS TRANSFORMER;  -- reads RAW, writes STAGING / MART / OPS
CREATE ROLE IF NOT EXISTS AGENT;        -- read-only on MART, for Streamlit and MCP
GRANT ROLE LOADER TO ROLE TRANSFORMER;
GRANT ROLE TRANSFORMER TO ROLE SYSADMIN;
GRANT ROLE AGENT TO ROLE SYSADMIN;

GRANT USAGE ON WAREHOUSE TEAM6_WH TO ROLE LOADER;
GRANT USAGE ON WAREHOUSE TEAM6_WH TO ROLE AGENT;
GRANT USAGE ON DATABASE INSIDERS TO ROLE LOADER;
GRANT USAGE ON DATABASE INSIDERS TO ROLE AGENT;
GRANT ALL ON SCHEMA INSIDERS.RAW TO ROLE LOADER;
GRANT ALL ON SCHEMA INSIDERS.STAGING TO ROLE TRANSFORMER;
GRANT ALL ON SCHEMA INSIDERS.MART TO ROLE TRANSFORMER;
GRANT ALL ON SCHEMA INSIDERS.OPS TO ROLE TRANSFORMER;
GRANT USAGE ON SCHEMA INSIDERS.MART TO ROLE AGENT;
GRANT SELECT ON FUTURE TABLES IN SCHEMA INSIDERS.MART TO ROLE AGENT;
GRANT SELECT ON FUTURE VIEWS IN SCHEMA INSIDERS.MART TO ROLE AGENT;


-- (Step 3: one user per person. Contains temporary passwords, so it is not in
--  this file; see CLO-28.)


-- =====================================================================
-- 4. GCS access, Snowflake side (ACCOUNTADMIN)
--    After running, note STORAGE_GCP_SERVICE_ACCOUNT in the DESC output and send
--    it to the GCP project Owner for step 5.
-- =====================================================================
USE ROLE ACCOUNTADMIN;
CREATE STORAGE INTEGRATION IF NOT EXISTS GCS_RAW_INT
  TYPE = EXTERNAL_STAGE STORAGE_PROVIDER = 'GCS' ENABLED = TRUE
  STORAGE_ALLOWED_LOCATIONS = ('gcs://<% GCS_BUCKET %>/');
DESC STORAGE INTEGRATION GCS_RAW_INT;
GRANT USAGE ON INTEGRATION GCS_RAW_INT TO ROLE LOADER;


-- (Step 5: IAM grant on the GCP side, done by the GCP project Owner with gcloud;
--  see CLO-28.)


-- =====================================================================
-- 6. External stage and test load (LOADER)
--    Requires step 5 done and gs://<GCS_BUCKET>/_test/test.csv uploaded
--    (two columns a,b and two data rows). COPY cannot read .zip files.
-- =====================================================================
USE ROLE LOADER;
USE WAREHOUSE TEAM6_WH;   -- COPY and SELECT need a running warehouse
CREATE STAGE IF NOT EXISTS INSIDERS.RAW.GCS_RAW
  URL = 'gcs://<% GCS_BUCKET %>/' STORAGE_INTEGRATION = GCS_RAW_INT;
LIST @INSIDERS.RAW.GCS_RAW/_test/;
CREATE TABLE IF NOT EXISTS INSIDERS.RAW.COPY_TEST (a STRING, b STRING);
COPY INTO INSIDERS.RAW.COPY_TEST FROM @INSIDERS.RAW.GCS_RAW/_test/
  FILE_FORMAT = (TYPE = CSV SKIP_HEADER = 1);
SELECT COUNT(*) FROM INSIDERS.RAW.COPY_TEST;   -- expect 2
