-- snowflake/09_cloudsql_sync.sql
-- CLO-47 · P4-3: Cloud SQL (ops) -> Snowflake: target tables of the incremental sync.
--
--   snow sql -c <connection_name> -f snowflake/09_cloudsql_sync.sql      (TRANSFORMER role)
--
-- Re-runnable: CREATE ... IF NOT EXISTS, so running it again never drops synced rows.
--
-- Why RAW and not STAGING: STAGING.FILING etc. are rebuilt in full from the SEC data set every time
-- 02_staging.sql runs (CREATE OR REPLACE), so rows merged into them would be wiped. The sync therefore
-- mirrors Cloud SQL into RAW.CLOUDSQL_<table> (same columns as cloudsql/sql/001_schema.sql, Snowflake
-- types as in 02_staging.sql, + _synced_at_utc). Switching STAGING's Form 3/4/5 source to these tables is
-- the "only swap the source" step 02_staging.sql describes; it is not done here.
--
-- The sync (ingestion/sync/cloudsql_to_snowflake.py):
--   * watermark = filing.updated_at_utc; each run re-reads an overlap window before the last watermark
--     (a row's stamp is its statement time, not its commit time) and MERGEs on the primary key, so rows
--     read twice are not duplicated.
--   * child rows (owners, lines, footnotes) of every changed filing are replaced together with it.
--   * company / reporting_owner: the rows that the batch's filings reference (issuer, owners) travel with
--     the batch and are MERGEd; their own updated_at is not used, so a changed name arrives with that
--     company's or owner's next filing.
--   * one row per run in OPS.CLOUDSQL_SYNC_RUN, also when a run fails before its transaction (status
--     'failed'); the next run starts from the newest successful one.
-- is_current is not stored: RAW.CLOUDSQL_FILING_CURRENT recomputes it from amends_accession over the
-- whole table, so a 4/A that arrives later also retires an original synced long ago.

USE ROLE TRANSFORMER;
USE WAREHOUSE TEAM6_WH;
USE DATABASE INSIDERS;

CREATE TABLE IF NOT EXISTS RAW.CLOUDSQL_COMPANY (
  cik            VARCHAR(10)  NOT NULL,
  name           VARCHAR(255) NOT NULL,
  ticker         VARCHAR(20),
  updated_at     TIMESTAMP_NTZ,
  _synced_at_utc TIMESTAMP_NTZ(6) NOT NULL,
  PRIMARY KEY (cik)
) COMMENT = 'Mirror of Cloud SQL ops.company (CLO-47)';

CREATE TABLE IF NOT EXISTS RAW.CLOUDSQL_REPORTING_OWNER (
  owner_cik      VARCHAR(10)  NOT NULL,
  name           VARCHAR(255) NOT NULL,
  updated_at     TIMESTAMP_NTZ,
  _synced_at_utc TIMESTAMP_NTZ(6) NOT NULL,
  PRIMARY KEY (owner_cik)
) COMMENT = 'Mirror of Cloud SQL ops.reporting_owner (CLO-47)';

CREATE TABLE IF NOT EXISTS RAW.CLOUDSQL_FILING (
  accession                   VARCHAR(20)  NOT NULL,
  document_type               VARCHAR(4)   NOT NULL,
  issuer_cik                  VARCHAR(10)  NOT NULL,
  issuer_name_as_filed        VARCHAR(255),
  issuer_ticker_as_filed      VARCHAR(20),
  period_of_report            DATE,
  filing_date                 DATE,
  accepted_at_utc             TIMESTAMP_NTZ,
  date_of_original_submission DATE,
  amends_accession            VARCHAR(20),
  aff10b5_one                 BOOLEAN,
  not_subject_to_section16    BOOLEAN,
  schema_version              VARCHAR(10),
  remarks                     VARCHAR,
  signature_name              VARCHAR(255),
  signature_date              DATE,
  source                      VARCHAR(10)  NOT NULL,
  source_file                 VARCHAR(300),
  loaded_at_utc               TIMESTAMP_NTZ(6) NOT NULL,
  updated_at_utc              TIMESTAMP_NTZ(6) NOT NULL,
  _synced_at_utc              TIMESTAMP_NTZ(6) NOT NULL,
  PRIMARY KEY (accession)
) COMMENT = 'Mirror of Cloud SQL ops.filing (CLO-47)';

CREATE TABLE IF NOT EXISTS RAW.CLOUDSQL_FILING_OWNER (
  accession            VARCHAR(20) NOT NULL,
  owner_cik            VARCHAR(10) NOT NULL,
  owner_name_as_filed  VARCHAR(255),
  is_director          BOOLEAN NOT NULL,
  is_officer           BOOLEAN NOT NULL,
  is_ten_percent_owner BOOLEAN NOT NULL,
  is_other             BOOLEAN NOT NULL,
  officer_title        VARCHAR(255),
  other_text           VARCHAR(255),
  _synced_at_utc       TIMESTAMP_NTZ(6) NOT NULL,
  PRIMARY KEY (accession, owner_cik)
) COMMENT = 'Mirror of Cloud SQL ops.filing_owner (CLO-47)';

CREATE TABLE IF NOT EXISTS RAW.CLOUDSQL_TRANSACTION_LINE (
  accession                        VARCHAR(20) NOT NULL,
  table_kind                       VARCHAR(1)  NOT NULL,
  is_holding                       BOOLEAN     NOT NULL,
  line_no                          NUMBER(5,0) NOT NULL,
  security_title                   VARCHAR(255),
  transaction_date                 DATE,
  deemed_execution_date            DATE,
  transaction_code                 VARCHAR(1),
  transaction_form_type            VARCHAR(4),
  equity_swap_involved             BOOLEAN,
  transaction_timeliness           VARCHAR(1),
  shares                           NUMBER(28,6),
  price_per_share_usd              NUMBER(20,6),
  acquired_disposed                VARCHAR(1),
  shares_owned_after               NUMBER(28,6),
  value_owned_after_usd            NUMBER(24,2),
  direct_indirect                  VARCHAR(1),
  nature_of_ownership              VARCHAR(255),
  conversion_or_exercise_price_usd NUMBER(20,6),
  exercise_date                    DATE,
  expiration_date                  DATE,
  underlying_security_title        VARCHAR(255),
  underlying_shares                NUMBER(28,6),
  _synced_at_utc                   TIMESTAMP_NTZ(6) NOT NULL,
  PRIMARY KEY (accession, table_kind, is_holding, line_no)
) COMMENT = 'Mirror of Cloud SQL ops.transaction_line (CLO-47)';

CREATE TABLE IF NOT EXISTS RAW.CLOUDSQL_FOOTNOTE (
  accession      VARCHAR(20) NOT NULL,
  footnote_id    VARCHAR(10) NOT NULL,
  footnote_text  VARCHAR     NOT NULL,
  _synced_at_utc TIMESTAMP_NTZ(6) NOT NULL,
  PRIMARY KEY (accession, footnote_id)
) COMMENT = 'Mirror of Cloud SQL ops.footnote (CLO-47)';

CREATE TABLE IF NOT EXISTS RAW.CLOUDSQL_TRANSACTION_LINE_FOOTNOTE (
  accession      VARCHAR(20) NOT NULL,
  table_kind     VARCHAR(1)  NOT NULL,
  is_holding     BOOLEAN     NOT NULL,
  line_no        NUMBER(5,0) NOT NULL,
  footnote_id    VARCHAR(10) NOT NULL,
  field          VARCHAR(40) NOT NULL,
  _synced_at_utc TIMESTAMP_NTZ(6) NOT NULL,
  PRIMARY KEY (accession, table_kind, is_holding, line_no, footnote_id, field)
) COMMENT = 'Mirror of Cloud SQL ops.transaction_line_footnote (CLO-47)';

-- Same rule as the Cloud SQL view filing_current: a filing that no amendment replaces.
CREATE OR REPLACE VIEW RAW.CLOUDSQL_FILING_CURRENT AS
SELECT f.*
FROM RAW.CLOUDSQL_FILING f
WHERE NOT EXISTS (SELECT 1 FROM RAW.CLOUDSQL_FILING a WHERE a.amends_accession = f.accession);

CREATE TABLE IF NOT EXISTS OPS.CLOUDSQL_SYNC_RUN (
  run_id           VARCHAR(36)      NOT NULL,
  started_at_utc   TIMESTAMP_NTZ(6) NOT NULL,
  finished_at_utc  TIMESTAMP_NTZ(6),
  status           VARCHAR(10)      NOT NULL,     -- ok | failed
  watermark_from   TIMESTAMP_NTZ(6),              -- read filing.updated_at_utc >= this (overlap included)
  watermark_to     TIMESTAMP_NTZ(6),              -- newest updated_at_utc read; next run starts here
  rows_by_table    VARIANT,                       -- {"filing": 123, "transaction_line": 456, ...}
  seconds          NUMBER(10,1),
  error            VARCHAR,
  PRIMARY KEY (run_id)
) COMMENT = 'One row per Cloud SQL -> Snowflake sync run (CLO-47)';
