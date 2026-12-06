-- snowflake/02_staging.sql
-- CLO-59 · P7-2 RAW -> STAGING: typed, IDs normalized, Form 3/4/5 in the Cloud SQL shape.
-- CLO-61 · P7-4 all history, MERGEd by natural key; Form 3/4/5 from the Cloud SQL sync or the data set.
--
-- Run after 01_raw_copy.sql and 09_cloudsql_sync.sql (TRANSFORMER):
--   snow sql -c <connection_name> -f snowflake/02_staging.sql -D "FORM345_SOURCE=cloudsql"
-- FORM345_SOURCE says where STAGING's Form 3/4/5 tables come from:
--   cloudsql  RAW.CLOUDSQL_* (09_cloudsql_sync.sql, filled by ingestion/sync/cloudsql_to_snowflake.py,
--             CLO-47): everything the Cloud SQL ops database has, all versions of every filing. The run
--             stops before writing anything if RAW.CLOUDSQL_FILING is empty (sync not run yet).
--   dataset   RAW.FORM345_* (01_raw_copy.sql): the SEC data set periods 01 loaded. This is the check-in
--             source, and the one to use until the sync has filled RAW.CLOUDSQL_*.
-- Both build the same tables with the same columns (load_dataset.py maps the data set exactly as this
-- file does), so switching from one to the other is an ordinary MERGE: rows are added, changed (e.g.
-- amends_accession and signature_name, which only Cloud SQL fills) or deleted; MART does not change.
-- 13F and id_map always come from RAW.FORM13F_* / RAW.ID_MAP_V1, for the periods 01 loaded.
-- Without the -D value the CLI stops with "SQL rendering error" before running anything.
--
-- Re-runnable (docs/data_model.md, M2: MERGE by natural key): each table is computed in full into a
-- temporary <TABLE>_NEW (sections 1-3), then section 4 applies the difference in one transaction:
-- MERGE on the primary key (insert new keys, update rows whose values changed), and DELETE the rows
-- whose key is no longer there. A second run with the same RAW and the same FORM345_SOURCE inserts,
-- updates and deletes 0 rows. If a statement fails, snow sql stops before COMMIT, so nothing is
-- committed. STAGING tables are CREATE IF NOT EXISTS, so a column change needs DROP TABLE and a re-run
-- (that run inserts every row).
-- If a staged file was re-uploaded and loaded twice, only its newest version is used (the QUALIFY on
-- _FILE_LAST_MODIFIED in every SELECT from RAW.FORM345_* / FORM13F_* / ID_MAP_V1).
--
-- What goes where (docs/data_model.md, Snowflake section; the shape was decided in CLO-59):
--   Form 3/4/5  Cloud SQL shape, same table and column names as cloudsql/sql/001_schema.sql, so
--               that swapping the source (CLO-47, Cloud SQL -> Snowflake) does not change MART:
--               SUBMISSION -> FILING, REPORTINGOWNER -> FILING_OWNER,
--               NONDERIV_TRANS / NONDERIV_HOLDING / DERIV_TRANS / DERIV_HOLDING -> TRANSACTION_LINE,
--               FOOTNOTES -> FOOTNOTE. From Cloud SQL, every version of a filing is kept (not only
--               RAW.CLOUDSQL_FILING_CURRENT): signals need the version that was current on the event
--               date (docs/signal_spec.md 3.1), and fact_insider_txn keeps them all (Q2).
--   13F         one table per SEC table, SEC column names, typed: FORM13F_SUBMISSION,
--               FORM13F_COVERPAGE, FORM13F_INFOTABLE, FORM13F_SUMMARYPAGE (CLO-67). Late filings
--               and amendments are kept.
--   id_map      ID_MAP, the CLO-49 file's columns, typed.
--
-- Casts are strict (TO_DATE, TO_NUMBER, TO_BOOLEAN): a value that does not parse stops the run
-- instead of turning into NULL. All values in the check-in files parse (checked 2026-11-12 on the
-- CLO-37 files in GCS). RAW.CLOUDSQL_* is already typed (09_cloudsql_sync.sql), so it is read as is.
--
-- With FORM345_SOURCE=dataset these are not in the SEC data set, so NULL here (Cloud SQL fills them):
--   FILING.accepted_at_utc, amends_accession, schema_version, signature_name, signature_date.
--   MART links a 4/A to its original through date_of_original_submission, not amends_accession
--   (docs/data_model.md, fact_insider_txn), so the chain rule is the same whichever source is used.
-- Not built: transaction_line_footnote (which footnote belongs to which field). Nothing in MART
-- reads it; the footnote text itself is in FOOTNOTE, and RAW.CLOUDSQL_TRANSACTION_LINE_FOOTNOTE has it.
--
-- line_no: Cloud SQL numbers the lines of each (table_kind, is_holding) from 0. For the data set,
-- STAGING and ingestion/form4/load_dataset.py both follow the data set's surrogate key per table
-- (NONDERIV_TRANS_SK, ...), so the two sources give the same keys. Whether that is the order of the
-- XML has not been checked; it only matters for filings that came in live (source = 'live').

USE ROLE TRANSFORMER;
USE WAREHOUSE TEAM6_WH;
USE SCHEMA INSIDERS.STAGING;


-- =====================================================================
-- 0. FORM345_SOURCE. Stops the run (snow sql exits at the first error) before anything is written.
-- =====================================================================
EXECUTE IMMEDIATE $$
DECLARE
  bad_source EXCEPTION (-20004, 'FORM345_SOURCE must be cloudsql or dataset. Nothing was written.');
  empty_mirror EXCEPTION (-20005, 'FORM345_SOURCE=cloudsql, but RAW.CLOUDSQL_FILING has no rows: run the Cloud SQL sync (CLO-47) first, or use FORM345_SOURCE=dataset. Nothing was written.');
  n_filings INTEGER;
BEGIN
  IF ('<% FORM345_SOURCE %>' NOT IN ('cloudsql', 'dataset')) THEN
    RAISE bad_source;
  END IF;
  IF ('<% FORM345_SOURCE %>' = 'cloudsql') THEN
    n_filings := (SELECT COUNT(*) FROM INSIDERS.RAW.CLOUDSQL_FILING);
    IF (n_filings = 0) THEN
      RAISE empty_mirror;
    END IF;
  END IF;
  RETURN 'Form 3/4/5 source: <% FORM345_SOURCE %>';
END;
$$;


-- =====================================================================
-- 1. Form 3/4/5, Cloud SQL shape
-- =====================================================================

-- One row per filing (accession), every version (a 4/A is its own row).
CREATE TABLE IF NOT EXISTS FILING (
  accession                   VARCHAR(20)  NOT NULL,
  document_type               VARCHAR(4)   NOT NULL,   -- 3, 3/A, 4, 4/A, 5, 5/A
  issuer_cik                  VARCHAR(10)  NOT NULL,
  issuer_name_as_filed        VARCHAR(255),
  issuer_ticker_as_filed      VARCHAR(20),             -- upper case, as the live parser does
  period_of_report            DATE,
  filing_date                 DATE,
  accepted_at_utc             TIMESTAMP_NTZ,           -- live feed only
  date_of_original_submission DATE,                    -- set on amendments
  amends_accession            VARCHAR(20),             -- not in the data set
  aff10b5_one                 BOOLEAN,                 -- Rule 10b5-1 box; NULL when the filing has none
  not_subject_to_section16    BOOLEAN,
  schema_version              VARCHAR(10),
  remarks                     VARCHAR,
  signature_name              VARCHAR(255),
  signature_date              DATE,
  source                      VARCHAR(10)  NOT NULL,   -- 'dataset' here
  source_file                 VARCHAR(100),            -- SEC zip the staged file came from, e.g. 2025q3_form345.zip
  loaded_at_utc               TIMESTAMP_NTZ(6) NOT NULL,
  updated_at_utc              TIMESTAMP_NTZ(6) NOT NULL,
  PRIMARY KEY (accession)
) COMMENT = 'Form 3/4/5 filings, Cloud SQL filing shape (CLO-59); from RAW.CLOUDSQL_FILING or the SEC data set (CLO-61)';

CREATE OR REPLACE TEMPORARY TABLE FILING_NEW LIKE FILING;
INSERT INTO FILING_NEW
SELECT accession, document_type, issuer_cik, issuer_name_as_filed, issuer_ticker_as_filed, period_of_report,
       filing_date, accepted_at_utc, date_of_original_submission, amends_accession, aff10b5_one,
       not_subject_to_section16, schema_version, remarks, signature_name, signature_date, source, source_file,
       loaded_at_utc, updated_at_utc
FROM INSIDERS.RAW.CLOUDSQL_FILING
WHERE '<% FORM345_SOURCE %>' = 'cloudsql'
UNION ALL
SELECT TRIM(ACCESSION_NUMBER),
       TRIM(DOCUMENT_TYPE),
       LPAD(TRIM(ISSUERCIK), 10, '0'),
       ISSUERNAME,
       NULLIF(UPPER(TRIM(ISSUERTRADINGSYMBOL)), ''),
       TO_DATE(PERIOD_OF_REPORT, 'DD-MON-YYYY'),
       TO_DATE(FILING_DATE, 'DD-MON-YYYY'),
       NULL,
       TO_DATE(DATE_OF_ORIG_SUB, 'DD-MON-YYYY'),
       NULL,
       TO_BOOLEAN(AFF10B5ONE),
       TO_BOOLEAN(NOT_SUBJECT_SEC16),
       NULL,
       REMARKS,
       NULL,
       NULL,
       'dataset',
       REGEXP_SUBSTR(_SOURCE_FILE, 'form345/([^/]+)/', 1, 1, 'e') || '_form345.zip',
       CONVERT_TIMEZONE('UTC', _LOADED_AT)::TIMESTAMP_NTZ(6),
       CONVERT_TIMEZONE('UTC', _LOADED_AT)::TIMESTAMP_NTZ(6)
FROM INSIDERS.RAW.FORM345_SUBMISSION
WHERE '<% FORM345_SOURCE %>' = 'dataset'
QUALIFY _FILE_LAST_MODIFIED = MAX(_FILE_LAST_MODIFIED) OVER (PARTITION BY _SOURCE_FILE);

-- One row per (filing, reporting owner). The data set gives the roles as one comma list
-- (RPTOWNER_RELATIONSHIP = 'Director,Officer'); the four flags come from it.
CREATE TABLE IF NOT EXISTS FILING_OWNER (
  accession             VARCHAR(20)  NOT NULL,
  owner_cik             VARCHAR(10)  NOT NULL,
  owner_name_as_filed   VARCHAR(255),
  is_director           BOOLEAN      NOT NULL,
  is_officer            BOOLEAN      NOT NULL,
  is_ten_percent_owner  BOOLEAN      NOT NULL,
  is_other              BOOLEAN      NOT NULL,
  officer_title         VARCHAR(255),
  other_text            VARCHAR(255),
  PRIMARY KEY (accession, owner_cik)
) COMMENT = 'Reporting owners per filing, Cloud SQL filing_owner shape (CLO-59)';

CREATE OR REPLACE TEMPORARY TABLE FILING_OWNER_NEW LIKE FILING_OWNER;
INSERT INTO FILING_OWNER_NEW
SELECT accession, owner_cik, owner_name_as_filed, is_director, is_officer, is_ten_percent_owner, is_other,
       officer_title, other_text
FROM INSIDERS.RAW.CLOUDSQL_FILING_OWNER
WHERE '<% FORM345_SOURCE %>' = 'cloudsql'
UNION ALL
SELECT TRIM(ACCESSION_NUMBER),
       LPAD(TRIM(RPTOWNERCIK), 10, '0'),
       RPTOWNERNAME,
       ARRAY_CONTAINS('Director'::VARIANT, roles),
       ARRAY_CONTAINS('Officer'::VARIANT, roles),
       ARRAY_CONTAINS('TenPercentOwner'::VARIANT, roles),
       ARRAY_CONTAINS('Other'::VARIANT, roles),
       RPTOWNER_TITLE,
       RPTOWNER_TXT
FROM (SELECT *, SPLIT(COALESCE(RPTOWNER_RELATIONSHIP, ''), ',') AS roles
      FROM INSIDERS.RAW.FORM345_REPORTINGOWNER
      WHERE '<% FORM345_SOURCE %>' = 'dataset'
      QUALIFY _FILE_LAST_MODIFIED = MAX(_FILE_LAST_MODIFIED) OVER (PARTITION BY _SOURCE_FILE));

-- One row per line of Table I ('N') or Table II ('D'), transactions and holdings alike.
CREATE TABLE IF NOT EXISTS TRANSACTION_LINE (
  accession                        VARCHAR(20)   NOT NULL,
  table_kind                       VARCHAR(1)    NOT NULL,   -- 'N' non-derivative, 'D' derivative
  is_holding                       BOOLEAN       NOT NULL,   -- holding line (no transaction)
  line_no                          NUMBER(5,0)   NOT NULL,   -- from 0 within (accession, table_kind, is_holding)
  security_title                   VARCHAR(255),
  transaction_date                 DATE,
  deemed_execution_date            DATE,
  transaction_code                 VARCHAR(1),               -- S, P, F, G, M, A, D, ...; NULL for holdings
  transaction_form_type            VARCHAR(4),
  equity_swap_involved             BOOLEAN,
  transaction_timeliness           VARCHAR(1),               -- E early, L late, NULL on time
  shares                           NUMBER(28,6),
  price_per_share_usd              NUMBER(20,6),             -- NULL when only given in a footnote
  acquired_disposed                VARCHAR(1),               -- A | D
  shares_owned_after               NUMBER(28,6),
  value_owned_after_usd            NUMBER(24,2),
  direct_indirect                  VARCHAR(1),               -- D | I
  nature_of_ownership              VARCHAR(255),
  conversion_or_exercise_price_usd NUMBER(20,6),             -- Table II only
  exercise_date                    DATE,
  expiration_date                  DATE,
  underlying_security_title        VARCHAR(255),
  underlying_shares                NUMBER(28,6),
  PRIMARY KEY (accession, table_kind, is_holding, line_no)
) COMMENT = 'Table I / II lines, Cloud SQL transaction_line shape (CLO-59); from RAW.CLOUDSQL_TRANSACTION_LINE or the SEC data set (CLO-61)';

CREATE OR REPLACE TEMPORARY TABLE TRANSACTION_LINE_NEW LIKE TRANSACTION_LINE;
INSERT INTO TRANSACTION_LINE_NEW
WITH nt AS (
  SELECT * FROM INSIDERS.RAW.FORM345_NONDERIV_TRANS
  WHERE '<% FORM345_SOURCE %>' = 'dataset'
  QUALIFY _FILE_LAST_MODIFIED = MAX(_FILE_LAST_MODIFIED) OVER (PARTITION BY _SOURCE_FILE)
), nh AS (
  SELECT * FROM INSIDERS.RAW.FORM345_NONDERIV_HOLDING
  WHERE '<% FORM345_SOURCE %>' = 'dataset'
  QUALIFY _FILE_LAST_MODIFIED = MAX(_FILE_LAST_MODIFIED) OVER (PARTITION BY _SOURCE_FILE)
), dt AS (
  SELECT * FROM INSIDERS.RAW.FORM345_DERIV_TRANS
  WHERE '<% FORM345_SOURCE %>' = 'dataset'
  QUALIFY _FILE_LAST_MODIFIED = MAX(_FILE_LAST_MODIFIED) OVER (PARTITION BY _SOURCE_FILE)
), dh AS (
  SELECT * FROM INSIDERS.RAW.FORM345_DERIV_HOLDING
  WHERE '<% FORM345_SOURCE %>' = 'dataset'
  QUALIFY _FILE_LAST_MODIFIED = MAX(_FILE_LAST_MODIFIED) OVER (PARTITION BY _SOURCE_FILE)
)
SELECT accession, table_kind, is_holding, line_no, security_title, transaction_date, deemed_execution_date,
       transaction_code, transaction_form_type, equity_swap_involved, transaction_timeliness, shares,
       price_per_share_usd, acquired_disposed, shares_owned_after, value_owned_after_usd, direct_indirect,
       nature_of_ownership, conversion_or_exercise_price_usd, exercise_date, expiration_date,
       underlying_security_title, underlying_shares
FROM INSIDERS.RAW.CLOUDSQL_TRANSACTION_LINE
WHERE '<% FORM345_SOURCE %>' = 'cloudsql'
UNION ALL
SELECT TRIM(ACCESSION_NUMBER), 'N', FALSE,
       ROW_NUMBER() OVER (PARTITION BY TRIM(ACCESSION_NUMBER) ORDER BY TO_NUMBER(NONDERIV_TRANS_SK)) - 1,
       SECURITY_TITLE, TO_DATE(TRANS_DATE, 'DD-MON-YYYY'), TO_DATE(DEEMED_EXECUTION_DATE, 'DD-MON-YYYY'),
       TRANS_CODE, TRANS_FORM_TYPE, TO_BOOLEAN(EQUITY_SWAP_INVOLVED), TRANS_TIMELINESS,
       TO_NUMBER(TRANS_SHARES, 28, 6), TO_NUMBER(TRANS_PRICEPERSHARE, 20, 6), TRANS_ACQUIRED_DISP_CD,
       TO_NUMBER(SHRS_OWND_FOLWNG_TRANS, 28, 6), TO_NUMBER(VALU_OWND_FOLWNG_TRANS, 24, 2),
       DIRECT_INDIRECT_OWNERSHIP, NATURE_OF_OWNERSHIP,
       NULL, NULL, NULL, NULL, NULL
FROM nt
UNION ALL
SELECT TRIM(ACCESSION_NUMBER), 'N', TRUE,
       ROW_NUMBER() OVER (PARTITION BY TRIM(ACCESSION_NUMBER) ORDER BY TO_NUMBER(NONDERIV_HOLDING_SK)) - 1,
       SECURITY_TITLE, NULL, NULL,
       NULL, TRANS_FORM_TYPE, NULL, NULL,
       NULL, NULL, NULL,
       TO_NUMBER(SHRS_OWND_FOLWNG_TRANS, 28, 6), TO_NUMBER(VALU_OWND_FOLWNG_TRANS, 24, 2),
       DIRECT_INDIRECT_OWNERSHIP, NATURE_OF_OWNERSHIP,
       NULL, NULL, NULL, NULL, NULL
FROM nh
UNION ALL
SELECT TRIM(ACCESSION_NUMBER), 'D', FALSE,
       ROW_NUMBER() OVER (PARTITION BY TRIM(ACCESSION_NUMBER) ORDER BY TO_NUMBER(DERIV_TRANS_SK)) - 1,
       SECURITY_TITLE, TO_DATE(TRANS_DATE, 'DD-MON-YYYY'), TO_DATE(DEEMED_EXECUTION_DATE, 'DD-MON-YYYY'),
       TRANS_CODE, TRANS_FORM_TYPE, TO_BOOLEAN(EQUITY_SWAP_INVOLVED), TRANS_TIMELINESS,
       TO_NUMBER(TRANS_SHARES, 28, 6), TO_NUMBER(TRANS_PRICEPERSHARE, 20, 6), TRANS_ACQUIRED_DISP_CD,
       TO_NUMBER(SHRS_OWND_FOLWNG_TRANS, 28, 6), TO_NUMBER(VALU_OWND_FOLWNG_TRANS, 24, 2),
       DIRECT_INDIRECT_OWNERSHIP, NATURE_OF_OWNERSHIP,
       TO_NUMBER(CONV_EXERCISE_PRICE, 20, 6),
       TO_DATE(EXCERCISE_DATE, 'DD-MON-YYYY'),   -- sic: the data set spells it EXCERCISE here
       TO_DATE(EXPIRATION_DATE, 'DD-MON-YYYY'),
       UNDLYNG_SEC_TITLE, TO_NUMBER(UNDLYNG_SEC_SHARES, 28, 6)
FROM dt
UNION ALL
SELECT TRIM(ACCESSION_NUMBER), 'D', TRUE,
       ROW_NUMBER() OVER (PARTITION BY TRIM(ACCESSION_NUMBER) ORDER BY TO_NUMBER(DERIV_HOLDING_SK)) - 1,
       SECURITY_TITLE, NULL, NULL,
       NULL, TRANS_FORM_TYPE, NULL, NULL,
       NULL, NULL, NULL,
       TO_NUMBER(SHRS_OWND_FOLWNG_TRANS, 28, 6), TO_NUMBER(VALU_OWND_FOLWNG_TRANS, 24, 2),
       DIRECT_INDIRECT_OWNERSHIP, NATURE_OF_OWNERSHIP,
       TO_NUMBER(CONV_EXERCISE_PRICE, 20, 6),
       TO_DATE(EXERCISE_DATE, 'DD-MON-YYYY'),
       TO_DATE(EXPIRATION_DATE, 'DD-MON-YYYY'),
       UNDLYNG_SEC_TITLE, TO_NUMBER(UNDLYNG_SEC_SHARES, 28, 6)
FROM dh;

-- One row per footnote of a filing (F1, F2, ...).
CREATE TABLE IF NOT EXISTS FOOTNOTE (
  accession     VARCHAR(20) NOT NULL,
  footnote_id   VARCHAR(10) NOT NULL,
  footnote_text VARCHAR     NOT NULL,
  PRIMARY KEY (accession, footnote_id)
) COMMENT = 'Footnotes, Cloud SQL footnote shape (CLO-59); from RAW.CLOUDSQL_FOOTNOTE or the SEC data set (CLO-61)';

CREATE OR REPLACE TEMPORARY TABLE FOOTNOTE_NEW LIKE FOOTNOTE;
INSERT INTO FOOTNOTE_NEW
SELECT accession, footnote_id, footnote_text
FROM INSIDERS.RAW.CLOUDSQL_FOOTNOTE
WHERE '<% FORM345_SOURCE %>' = 'cloudsql'
UNION ALL
SELECT TRIM(ACCESSION_NUMBER), TRIM(FOOTNOTE_ID), FOOTNOTE_TXT
FROM INSIDERS.RAW.FORM345_FOOTNOTES
WHERE '<% FORM345_SOURCE %>' = 'dataset'
QUALIFY _FILE_LAST_MODIFIED = MAX(_FILE_LAST_MODIFIED) OVER (PARTITION BY _SOURCE_FILE);


-- =====================================================================
-- 2. 13F, one table per SEC table. SOURCE_PERIOD is the data set the row came from
--    (e.g. 01jun2025-31aug2025); it is not the report period (PERIODOFREPORT).
-- =====================================================================
CREATE TABLE IF NOT EXISTS FORM13F_SUBMISSION (
  ACCESSION_NUMBER VARCHAR(20) NOT NULL,
  FILING_DATE      DATE        NOT NULL,
  SUBMISSIONTYPE   VARCHAR(10) NOT NULL,   -- 13F-HR, 13F-HR/A, 13F-NT, 13F-NT/A
  CIK              VARCHAR(10) NOT NULL,   -- filer (fund manager), zero-padded here
  PERIODOFREPORT   DATE        NOT NULL,
  SOURCE_PERIOD    VARCHAR     NOT NULL,
  PRIMARY KEY (ACCESSION_NUMBER)
) COMMENT = '13F SUBMISSION, typed (CLO-59)';

CREATE OR REPLACE TEMPORARY TABLE FORM13F_SUBMISSION_NEW LIKE FORM13F_SUBMISSION;
INSERT INTO FORM13F_SUBMISSION_NEW
SELECT TRIM(ACCESSION_NUMBER), TO_DATE(FILING_DATE, 'DD-MON-YYYY'), TRIM(SUBMISSIONTYPE),
       LPAD(TRIM(CIK), 10, '0'), TO_DATE(PERIODOFREPORT, 'DD-MON-YYYY'),
       REGEXP_SUBSTR(_SOURCE_FILE, '13f/([^/]+)/', 1, 1, 'e')
FROM INSIDERS.RAW.FORM13F_SUBMISSION
QUALIFY _FILE_LAST_MODIFIED = MAX(_FILE_LAST_MODIFIED) OVER (PARTITION BY _SOURCE_FILE);

CREATE TABLE IF NOT EXISTS FORM13F_COVERPAGE (
  ACCESSION_NUMBER             VARCHAR(20) NOT NULL,
  REPORTCALENDARORQUARTER      DATE        NOT NULL,
  ISAMENDMENT                  BOOLEAN,              -- from Y / N
  AMENDMENTNO                  NUMBER(3,0),
  AMENDMENTTYPE                VARCHAR(20),          -- RESTATEMENT | NEW HOLDINGS
  CONFDENIEDEXPIRED            BOOLEAN,              -- from Y / N
  DATEDENIEDEXPIRED            DATE,
  DATEREPORTED                 DATE,
  REASONFORNONCONFIDENTIALITY  VARCHAR,
  FILINGMANAGER_NAME           VARCHAR,
  FILINGMANAGER_STREET1        VARCHAR,
  FILINGMANAGER_STREET2        VARCHAR,
  FILINGMANAGER_CITY           VARCHAR,
  FILINGMANAGER_STATEORCOUNTRY VARCHAR,
  FILINGMANAGER_ZIPCODE        VARCHAR,
  REPORTTYPE                   VARCHAR,              -- 13F HOLDINGS REPORT | 13F NOTICE | 13F COMBINATION REPORT
  FORM13FFILENUMBER            VARCHAR,
  CRDNUMBER                    VARCHAR,
  SECFILENUMBER                VARCHAR,
  PROVIDEINFOFORINSTRUCTION5   BOOLEAN,              -- from Y / N
  ADDITIONALINFORMATION        VARCHAR,
  SOURCE_PERIOD                VARCHAR     NOT NULL,
  PRIMARY KEY (ACCESSION_NUMBER)
) COMMENT = '13F COVERPAGE, typed (CLO-59)';

CREATE OR REPLACE TEMPORARY TABLE FORM13F_COVERPAGE_NEW LIKE FORM13F_COVERPAGE;
INSERT INTO FORM13F_COVERPAGE_NEW
SELECT TRIM(ACCESSION_NUMBER), TO_DATE(REPORTCALENDARORQUARTER, 'DD-MON-YYYY'),
       TO_BOOLEAN(ISAMENDMENT), TO_NUMBER(AMENDMENTNO, 3, 0), AMENDMENTTYPE,
       TO_BOOLEAN(CONFDENIEDEXPIRED), TO_DATE(DATEDENIEDEXPIRED, 'DD-MON-YYYY'), TO_DATE(DATEREPORTED, 'DD-MON-YYYY'),
       REASONFORNONCONFIDENTIALITY, FILINGMANAGER_NAME, FILINGMANAGER_STREET1, FILINGMANAGER_STREET2,
       FILINGMANAGER_CITY, FILINGMANAGER_STATEORCOUNTRY, FILINGMANAGER_ZIPCODE, REPORTTYPE,
       FORM13FFILENUMBER, CRDNUMBER, SECFILENUMBER, TO_BOOLEAN(PROVIDEINFOFORINSTRUCTION5), ADDITIONALINFORMATION,
       REGEXP_SUBSTR(_SOURCE_FILE, '13f/([^/]+)/', 1, 1, 'e')
FROM INSIDERS.RAW.FORM13F_COVERPAGE
QUALIFY _FILE_LAST_MODIFIED = MAX(_FILE_LAST_MODIFIED) OVER (PARTITION BY _SOURCE_FILE);

CREATE TABLE IF NOT EXISTS FORM13F_INFOTABLE (
  ACCESSION_NUMBER     VARCHAR(20) NOT NULL,
  INFOTABLE_SK         NUMBER(38,0) NOT NULL,
  NAMEOFISSUER         VARCHAR,
  TITLEOFCLASS         VARCHAR,
  CUSIP                VARCHAR(9)  NOT NULL,   -- upper case, trimmed
  FIGI                 VARCHAR(12),
  VALUE                NUMBER(38,0),           -- as filed: thousands of USD before 2023-01-03, USD after (by filing date; converted in MART)
  SSHPRNAMT            NUMBER(38,0),
  SSHPRNAMTTYPE        VARCHAR(10),            -- SH | PRN
  PUTCALL              VARCHAR(10),            -- Put | Call | NULL
  INVESTMENTDISCRETION VARCHAR(10),
  OTHERMANAGER         VARCHAR,
  VOTING_AUTH_SOLE     NUMBER(38,0),
  VOTING_AUTH_SHARED   NUMBER(38,0),
  VOTING_AUTH_NONE     NUMBER(38,0),
  SOURCE_PERIOD        VARCHAR     NOT NULL,
  PRIMARY KEY (ACCESSION_NUMBER, INFOTABLE_SK)
) COMMENT = '13F INFOTABLE, typed (CLO-59)';

CREATE OR REPLACE TEMPORARY TABLE FORM13F_INFOTABLE_NEW LIKE FORM13F_INFOTABLE;
INSERT INTO FORM13F_INFOTABLE_NEW
SELECT TRIM(ACCESSION_NUMBER), TO_NUMBER(INFOTABLE_SK, 38, 0), NAMEOFISSUER, TITLEOFCLASS,
       UPPER(TRIM(CUSIP)), NULLIF(TRIM(FIGI), ''), TO_NUMBER(VALUE, 38, 0), TO_NUMBER(SSHPRNAMT, 38, 0),
       SSHPRNAMTTYPE, PUTCALL, INVESTMENTDISCRETION, OTHERMANAGER,
       TO_NUMBER(VOTING_AUTH_SOLE, 38, 0), TO_NUMBER(VOTING_AUTH_SHARED, 38, 0), TO_NUMBER(VOTING_AUTH_NONE, 38, 0),
       REGEXP_SUBSTR(_SOURCE_FILE, '13f/([^/]+)/', 1, 1, 'e')
FROM INSIDERS.RAW.FORM13F_INFOTABLE
QUALIFY _FILE_LAST_MODIFIED = MAX(_FILE_LAST_MODIFIED) OVER (PARTITION BY _SOURCE_FILE);

-- One row per filing that has a summary page (most 13F-NT notices have none). The two totals are what
-- the filer says its information table holds; 07_recon_checks.sql (layer 7, CLO-67) compares them with
-- FORM13F_INFOTABLE. Checked 2026-11-30 on all 54 staged periods (326,126 rows): every value parses with
-- these casts and no accession repeats; blanks stay NULL (TABLEENTRYTOTAL 4, TABLEVALUETOTAL 6,
-- OTHERINCLUDEDMANAGERSCOUNT 4, ISCONFIDENTIALOMITTED 98,241 rows).
CREATE TABLE IF NOT EXISTS FORM13F_SUMMARYPAGE (
  ACCESSION_NUMBER           VARCHAR(20) NOT NULL,
  OTHERINCLUDEDMANAGERSCOUNT NUMBER(38,0),
  TABLEENTRYTOTAL            NUMBER(38,0),           -- information table rows
  TABLEVALUETOTAL            NUMBER(38,0),           -- as filed, same unit as that filing's INFOTABLE.VALUE
  ISCONFIDENTIALOMITTED      BOOLEAN,                -- from Y / N; NULL when blank
  SOURCE_PERIOD              VARCHAR     NOT NULL,
  PRIMARY KEY (ACCESSION_NUMBER)
) COMMENT = '13F SUMMARYPAGE, typed (CLO-67)';

CREATE OR REPLACE TEMPORARY TABLE FORM13F_SUMMARYPAGE_NEW LIKE FORM13F_SUMMARYPAGE;
INSERT INTO FORM13F_SUMMARYPAGE_NEW
SELECT TRIM(ACCESSION_NUMBER), TO_NUMBER(OTHERINCLUDEDMANAGERSCOUNT, 38, 0), TO_NUMBER(TABLEENTRYTOTAL, 38, 0),
       TO_NUMBER(TABLEVALUETOTAL, 38, 0), TO_BOOLEAN(ISCONFIDENTIALOMITTED),
       REGEXP_SUBSTR(_SOURCE_FILE, '13f/([^/]+)/', 1, 1, 'e')
FROM INSIDERS.RAW.FORM13F_SUMMARYPAGE
QUALIFY _FILE_LAST_MODIFIED = MAX(_FILE_LAST_MODIFIED) OVER (PARTITION BY _SOURCE_FILE);


-- =====================================================================
-- 3. id_map (CLO-49 output file), typed. "rows" is a reserved word in Snowflake, so that one
--    column is renamed to n_infotable_rows (the name MART.fact_fund_holding uses).
-- =====================================================================
CREATE TABLE IF NOT EXISTS ID_MAP (
  quarter          VARCHAR(6)  NOT NULL,   -- '2025Q3'
  cusip            VARCHAR(9)  NOT NULL,
  cusip6           VARCHAR(6),
  cik              VARCHAR(10),            -- NULL = not mapped (kept for coverage)
  ticker           VARCHAR(20),
  category         VARCHAR(16),            -- common, adr, etf_fund, debt, preferred, warrant_right, unknown
  method           VARCHAR(16),
  name_13f         VARCHAR,
  title_13f        VARCHAR,
  cik_name         VARCHAR,
  name_sim         NUMBER(4,3),
  needs_review     BOOLEAN     NOT NULL,
  check_digit_ok   BOOLEAN,                -- CUSIP check digit is valid (spec D9); MART does not use it yet (05_mart.sql)
  figi_name        VARCHAR,
  security_type    VARCHAR,
  composite_figi   VARCHAR(12),
  holders          NUMBER(38,0),           -- filings holding it, incl. PRN; not the signal's holder count (data_model.md)
  n_infotable_rows NUMBER(38,0),           -- "rows" in the file
  value            NUMBER(38,0),
  ticker_source    VARCHAR(16),            -- how ticker was found: resolved, figi_format, cik_form4_asof, cik_form4, figi, cik_sec, override (CLO-49/50)
  PRIMARY KEY (cusip, quarter)
) COMMENT = 'CUSIP -> CIK -> ticker per quarter, from staged/id_map (CLO-49)';

CREATE OR REPLACE TEMPORARY TABLE ID_MAP_NEW LIKE ID_MAP;
INSERT INTO ID_MAP_NEW
SELECT TRIM(QUARTER), UPPER(TRIM(CUSIP)), UPPER(TRIM(CUSIP6)), LPAD(NULLIF(TRIM(CIK), ''), 10, '0'),
       NULLIF(UPPER(TRIM(TICKER)), ''), CATEGORY, METHOD, NAME_13F, TITLE_13F, CIK_NAME,
       TO_NUMBER(NAME_SIM, 4, 3), TO_BOOLEAN(NEEDS_REVIEW), TO_BOOLEAN(CHECK_DIGIT_OK),
       FIGI_NAME, SECURITY_TYPE, NULLIF(TRIM(COMPOSITE_FIGI), ''),
       TO_NUMBER(HOLDERS, 38, 0), TO_NUMBER("ROWS", 38, 0), TO_NUMBER(VALUE, 38, 0), TICKER_SOURCE
FROM INSIDERS.RAW.ID_MAP_V1
QUALIFY _FILE_LAST_MODIFIED = MAX(_FILE_LAST_MODIFIED) OVER (PARTITION BY _SOURCE_FILE);


-- =====================================================================
-- 4. Apply: MERGE each <TABLE>_NEW into its table on the primary key, then delete the keys that
--    are gone. One transaction (no DDL inside it: DDL would commit it): if a statement fails,
--    snow sql stops before COMMIT and none of the changes is committed. snow sql prints, per
--    statement, the rows inserted / updated / deleted; on a re-run with the same RAW every one of
--    them is 0. HASH(t.*) <> HASH(s.*) compares whole rows (same columns, same order: _NEW is LIKE
--    its table), so unchanged rows are not rewritten.
-- =====================================================================
BEGIN;

MERGE INTO FILING t USING FILING_NEW s
  ON t.accession = s.accession
  WHEN MATCHED AND HASH(t.*) <> HASH(s.*) THEN UPDATE ALL BY NAME
  WHEN NOT MATCHED THEN INSERT ALL BY NAME;
DELETE FROM FILING t
  WHERE NOT EXISTS (SELECT 1 FROM FILING_NEW s WHERE s.accession = t.accession);

MERGE INTO FILING_OWNER t USING FILING_OWNER_NEW s
  ON t.accession = s.accession AND t.owner_cik = s.owner_cik
  WHEN MATCHED AND HASH(t.*) <> HASH(s.*) THEN UPDATE ALL BY NAME
  WHEN NOT MATCHED THEN INSERT ALL BY NAME;
DELETE FROM FILING_OWNER t
  WHERE NOT EXISTS (SELECT 1 FROM FILING_OWNER_NEW s WHERE s.accession = t.accession AND s.owner_cik = t.owner_cik);

MERGE INTO TRANSACTION_LINE t USING TRANSACTION_LINE_NEW s
  ON t.accession = s.accession AND t.table_kind = s.table_kind AND t.is_holding = s.is_holding AND t.line_no = s.line_no
  WHEN MATCHED AND HASH(t.*) <> HASH(s.*) THEN UPDATE ALL BY NAME
  WHEN NOT MATCHED THEN INSERT ALL BY NAME;
DELETE FROM TRANSACTION_LINE t
  WHERE NOT EXISTS (SELECT 1 FROM TRANSACTION_LINE_NEW s
                    WHERE s.accession = t.accession AND s.table_kind = t.table_kind
                      AND s.is_holding = t.is_holding AND s.line_no = t.line_no);

MERGE INTO FOOTNOTE t USING FOOTNOTE_NEW s
  ON t.accession = s.accession AND t.footnote_id = s.footnote_id
  WHEN MATCHED AND HASH(t.*) <> HASH(s.*) THEN UPDATE ALL BY NAME
  WHEN NOT MATCHED THEN INSERT ALL BY NAME;
DELETE FROM FOOTNOTE t
  WHERE NOT EXISTS (SELECT 1 FROM FOOTNOTE_NEW s WHERE s.accession = t.accession AND s.footnote_id = t.footnote_id);

MERGE INTO FORM13F_SUBMISSION t USING FORM13F_SUBMISSION_NEW s
  ON t.ACCESSION_NUMBER = s.ACCESSION_NUMBER
  WHEN MATCHED AND HASH(t.*) <> HASH(s.*) THEN UPDATE ALL BY NAME
  WHEN NOT MATCHED THEN INSERT ALL BY NAME;
DELETE FROM FORM13F_SUBMISSION t
  WHERE NOT EXISTS (SELECT 1 FROM FORM13F_SUBMISSION_NEW s WHERE s.ACCESSION_NUMBER = t.ACCESSION_NUMBER);

MERGE INTO FORM13F_COVERPAGE t USING FORM13F_COVERPAGE_NEW s
  ON t.ACCESSION_NUMBER = s.ACCESSION_NUMBER
  WHEN MATCHED AND HASH(t.*) <> HASH(s.*) THEN UPDATE ALL BY NAME
  WHEN NOT MATCHED THEN INSERT ALL BY NAME;
DELETE FROM FORM13F_COVERPAGE t
  WHERE NOT EXISTS (SELECT 1 FROM FORM13F_COVERPAGE_NEW s WHERE s.ACCESSION_NUMBER = t.ACCESSION_NUMBER);

MERGE INTO FORM13F_INFOTABLE t USING FORM13F_INFOTABLE_NEW s
  ON t.ACCESSION_NUMBER = s.ACCESSION_NUMBER AND t.INFOTABLE_SK = s.INFOTABLE_SK
  WHEN MATCHED AND HASH(t.*) <> HASH(s.*) THEN UPDATE ALL BY NAME
  WHEN NOT MATCHED THEN INSERT ALL BY NAME;
DELETE FROM FORM13F_INFOTABLE t
  WHERE NOT EXISTS (SELECT 1 FROM FORM13F_INFOTABLE_NEW s
                    WHERE s.ACCESSION_NUMBER = t.ACCESSION_NUMBER AND s.INFOTABLE_SK = t.INFOTABLE_SK);

MERGE INTO FORM13F_SUMMARYPAGE t USING FORM13F_SUMMARYPAGE_NEW s
  ON t.ACCESSION_NUMBER = s.ACCESSION_NUMBER
  WHEN MATCHED AND HASH(t.*) <> HASH(s.*) THEN UPDATE ALL BY NAME
  WHEN NOT MATCHED THEN INSERT ALL BY NAME;
DELETE FROM FORM13F_SUMMARYPAGE t
  WHERE NOT EXISTS (SELECT 1 FROM FORM13F_SUMMARYPAGE_NEW s WHERE s.ACCESSION_NUMBER = t.ACCESSION_NUMBER);

MERGE INTO ID_MAP t USING ID_MAP_NEW s
  ON t.cusip = s.cusip AND t.quarter = s.quarter
  WHEN MATCHED AND HASH(t.*) <> HASH(s.*) THEN UPDATE ALL BY NAME
  WHEN NOT MATCHED THEN INSERT ALL BY NAME;
DELETE FROM ID_MAP t
  WHERE NOT EXISTS (SELECT 1 FROM ID_MAP_NEW s WHERE s.cusip = t.cusip AND s.quarter = t.quarter);

COMMIT;


-- =====================================================================
-- 5. Reconciliation: rows per source in RAW against STAGING. Every line should have diff = 0.
--    The RAW side is what this run read: per staged file (newest version) for the data set, 13F
--    and id_map; for FORM345_SOURCE=cloudsql, Form 3/4/5 rows in RAW.CLOUDSQL_* per data set the
--    filing came from (filing.source_file; 'live' for filings the poller wrote), with source =
--    'cloudsql'. The value of FORM345_SOURCE is written into the view. Compare raw_rows with the
--    counts in the staged manifests (07_recon_checks.sql, layer 1) and, for Cloud SQL, with CLO-68.
-- =====================================================================
CREATE OR REPLACE VIEW INSIDERS.OPS.RECON_STAGING_ROWS
  COMMENT = 'CLO-59 / CLO-61: rows per staged file or Cloud SQL data set, RAW vs STAGING (expect diff = 0)'
AS
WITH raw_files AS (
  SELECT 'SUBMISSION' AS sec_table, _SOURCE_FILE, COUNT(*) AS raw_rows FROM INSIDERS.RAW.FORM345_SUBMISSION
  GROUP BY _SOURCE_FILE, _FILE_LAST_MODIFIED QUALIFY ROW_NUMBER() OVER (PARTITION BY _SOURCE_FILE ORDER BY _FILE_LAST_MODIFIED DESC) = 1
  UNION ALL
  SELECT 'REPORTINGOWNER', _SOURCE_FILE, COUNT(*) FROM INSIDERS.RAW.FORM345_REPORTINGOWNER
  GROUP BY _SOURCE_FILE, _FILE_LAST_MODIFIED QUALIFY ROW_NUMBER() OVER (PARTITION BY _SOURCE_FILE ORDER BY _FILE_LAST_MODIFIED DESC) = 1
  UNION ALL
  SELECT 'NONDERIV_TRANS', _SOURCE_FILE, COUNT(*) FROM INSIDERS.RAW.FORM345_NONDERIV_TRANS
  GROUP BY _SOURCE_FILE, _FILE_LAST_MODIFIED QUALIFY ROW_NUMBER() OVER (PARTITION BY _SOURCE_FILE ORDER BY _FILE_LAST_MODIFIED DESC) = 1
  UNION ALL
  SELECT 'NONDERIV_HOLDING', _SOURCE_FILE, COUNT(*) FROM INSIDERS.RAW.FORM345_NONDERIV_HOLDING
  GROUP BY _SOURCE_FILE, _FILE_LAST_MODIFIED QUALIFY ROW_NUMBER() OVER (PARTITION BY _SOURCE_FILE ORDER BY _FILE_LAST_MODIFIED DESC) = 1
  UNION ALL
  SELECT 'DERIV_TRANS', _SOURCE_FILE, COUNT(*) FROM INSIDERS.RAW.FORM345_DERIV_TRANS
  GROUP BY _SOURCE_FILE, _FILE_LAST_MODIFIED QUALIFY ROW_NUMBER() OVER (PARTITION BY _SOURCE_FILE ORDER BY _FILE_LAST_MODIFIED DESC) = 1
  UNION ALL
  SELECT 'DERIV_HOLDING', _SOURCE_FILE, COUNT(*) FROM INSIDERS.RAW.FORM345_DERIV_HOLDING
  GROUP BY _SOURCE_FILE, _FILE_LAST_MODIFIED QUALIFY ROW_NUMBER() OVER (PARTITION BY _SOURCE_FILE ORDER BY _FILE_LAST_MODIFIED DESC) = 1
  UNION ALL
  SELECT 'FOOTNOTES', _SOURCE_FILE, COUNT(*) FROM INSIDERS.RAW.FORM345_FOOTNOTES
  GROUP BY _SOURCE_FILE, _FILE_LAST_MODIFIED QUALIFY ROW_NUMBER() OVER (PARTITION BY _SOURCE_FILE ORDER BY _FILE_LAST_MODIFIED DESC) = 1
  UNION ALL
  SELECT 'SUBMISSION', _SOURCE_FILE, COUNT(*) FROM INSIDERS.RAW.FORM13F_SUBMISSION
  GROUP BY _SOURCE_FILE, _FILE_LAST_MODIFIED QUALIFY ROW_NUMBER() OVER (PARTITION BY _SOURCE_FILE ORDER BY _FILE_LAST_MODIFIED DESC) = 1
  UNION ALL
  SELECT 'COVERPAGE', _SOURCE_FILE, COUNT(*) FROM INSIDERS.RAW.FORM13F_COVERPAGE
  GROUP BY _SOURCE_FILE, _FILE_LAST_MODIFIED QUALIFY ROW_NUMBER() OVER (PARTITION BY _SOURCE_FILE ORDER BY _FILE_LAST_MODIFIED DESC) = 1
  UNION ALL
  SELECT 'INFOTABLE', _SOURCE_FILE, COUNT(*) FROM INSIDERS.RAW.FORM13F_INFOTABLE
  GROUP BY _SOURCE_FILE, _FILE_LAST_MODIFIED QUALIFY ROW_NUMBER() OVER (PARTITION BY _SOURCE_FILE ORDER BY _FILE_LAST_MODIFIED DESC) = 1
  UNION ALL
  SELECT 'SUMMARYPAGE', _SOURCE_FILE, COUNT(*) FROM INSIDERS.RAW.FORM13F_SUMMARYPAGE
  GROUP BY _SOURCE_FILE, _FILE_LAST_MODIFIED QUALIFY ROW_NUMBER() OVER (PARTITION BY _SOURCE_FILE ORDER BY _FILE_LAST_MODIFIED DESC) = 1
  UNION ALL
  SELECT 'ID_MAP_V1', _SOURCE_FILE, COUNT(*) FROM INSIDERS.RAW.ID_MAP_V1
  GROUP BY _SOURCE_FILE, _FILE_LAST_MODIFIED QUALIFY ROW_NUMBER() OVER (PARTITION BY _SOURCE_FILE ORDER BY _FILE_LAST_MODIFIED DESC) = 1
),
cloudsql_period AS (   -- same period rule as filing_period below
  SELECT accession, IFF(source = 'dataset', REPLACE(source_file, '_form345.zip', ''), source) AS period
  FROM INSIDERS.RAW.CLOUDSQL_FILING
  WHERE '<% FORM345_SOURCE %>' = 'cloudsql'
),
raw_rows AS (
  SELECT source, period, sec_table, raw_rows
  FROM (SELECT REGEXP_SUBSTR(_SOURCE_FILE, '(form345|13f|id_map)/', 1, 1, 'e') AS source,
               REGEXP_SUBSTR(_SOURCE_FILE, '(form345|13f|id_map)/([^/]+)/', 1, 1, 'e', 2) AS period,
               sec_table, raw_rows
        FROM raw_files)
  WHERE NOT (source = 'form345' AND '<% FORM345_SOURCE %>' = 'cloudsql')   -- STAGING did not read these
  UNION ALL
  SELECT 'cloudsql', p.period, 'SUBMISSION', COUNT(*) FROM cloudsql_period p GROUP BY 2
  UNION ALL
  SELECT 'cloudsql', p.period, 'REPORTINGOWNER', COUNT(*)
  FROM INSIDERS.RAW.CLOUDSQL_FILING_OWNER o LEFT JOIN cloudsql_period p USING (accession)
  WHERE '<% FORM345_SOURCE %>' = 'cloudsql' GROUP BY 2
  UNION ALL
  SELECT 'cloudsql', p.period,
         DECODE(t.table_kind || IFF(t.is_holding, 'H', 'T'),
                'NT', 'NONDERIV_TRANS', 'NH', 'NONDERIV_HOLDING', 'DT', 'DERIV_TRANS', 'DH', 'DERIV_HOLDING'),
         COUNT(*)
  FROM INSIDERS.RAW.CLOUDSQL_TRANSACTION_LINE t LEFT JOIN cloudsql_period p USING (accession)
  WHERE '<% FORM345_SOURCE %>' = 'cloudsql' GROUP BY 2, 3
  UNION ALL
  SELECT 'cloudsql', p.period, 'FOOTNOTES', COUNT(*)
  FROM INSIDERS.RAW.CLOUDSQL_FOOTNOTE f LEFT JOIN cloudsql_period p USING (accession)
  WHERE '<% FORM345_SOURCE %>' = 'cloudsql' GROUP BY 2
),
filing_period AS (
  SELECT accession, IFF(source = 'dataset', REPLACE(source_file, '_form345.zip', ''), source) AS period
  FROM INSIDERS.STAGING.FILING
),
staging_rows AS (
  SELECT IFF('<% FORM345_SOURCE %>' = 'cloudsql', 'cloudsql', 'form345') AS source, p.period, 'SUBMISSION' AS sec_table,
         'FILING' AS staging_table, COUNT(*) AS staging_rows
  FROM filing_period p GROUP BY 2
  UNION ALL
  SELECT IFF('<% FORM345_SOURCE %>' = 'cloudsql', 'cloudsql', 'form345'), p.period, 'REPORTINGOWNER', 'FILING_OWNER', COUNT(*)
  FROM INSIDERS.STAGING.FILING_OWNER o LEFT JOIN filing_period p USING (accession) GROUP BY 2
  UNION ALL
  SELECT IFF('<% FORM345_SOURCE %>' = 'cloudsql', 'cloudsql', 'form345'), p.period,
         DECODE(t.table_kind || IFF(t.is_holding, 'H', 'T'),
                'NT', 'NONDERIV_TRANS', 'NH', 'NONDERIV_HOLDING', 'DT', 'DERIV_TRANS', 'DH', 'DERIV_HOLDING'),
         'TRANSACTION_LINE (' || t.table_kind || ', ' || IFF(t.is_holding, 'holding', 'transaction') || ')', COUNT(*)
  FROM INSIDERS.STAGING.TRANSACTION_LINE t LEFT JOIN filing_period p USING (accession) GROUP BY 2, 3, 4
  UNION ALL
  SELECT IFF('<% FORM345_SOURCE %>' = 'cloudsql', 'cloudsql', 'form345'), p.period, 'FOOTNOTES', 'FOOTNOTE', COUNT(*)
  FROM INSIDERS.STAGING.FOOTNOTE f LEFT JOIN filing_period p USING (accession) GROUP BY 2
  UNION ALL
  SELECT '13f', SOURCE_PERIOD, 'SUBMISSION', 'FORM13F_SUBMISSION', COUNT(*) FROM INSIDERS.STAGING.FORM13F_SUBMISSION GROUP BY 2
  UNION ALL
  SELECT '13f', SOURCE_PERIOD, 'COVERPAGE', 'FORM13F_COVERPAGE', COUNT(*) FROM INSIDERS.STAGING.FORM13F_COVERPAGE GROUP BY 2
  UNION ALL
  SELECT '13f', SOURCE_PERIOD, 'INFOTABLE', 'FORM13F_INFOTABLE', COUNT(*) FROM INSIDERS.STAGING.FORM13F_INFOTABLE GROUP BY 2
  UNION ALL
  SELECT '13f', SOURCE_PERIOD, 'SUMMARYPAGE', 'FORM13F_SUMMARYPAGE', COUNT(*) FROM INSIDERS.STAGING.FORM13F_SUMMARYPAGE GROUP BY 2
  UNION ALL
  SELECT 'id_map', quarter, 'ID_MAP_V1', 'ID_MAP', COUNT(*) FROM INSIDERS.STAGING.ID_MAP GROUP BY 2
)
SELECT COALESCE(r.source, s.source) AS source, COALESCE(r.period, s.period) AS period,
       COALESCE(r.sec_table, s.sec_table) AS sec_table, r.raw_rows,
       s.staging_table, s.staging_rows, COALESCE(s.staging_rows, 0) - COALESCE(r.raw_rows, 0) AS diff
FROM raw_rows r
FULL OUTER JOIN staging_rows s
  ON r.source = s.source AND r.period = s.period AND r.sec_table = s.sec_table;

SELECT * FROM INSIDERS.OPS.RECON_STAGING_ROWS ORDER BY source, period, sec_table;


-- =====================================================================
-- 6. Keys and the Cloud SQL CHECK rules (Snowflake does not enforce either). Expect 0 everywhere,
--    except the one row whose name ends in "report only" (CUSIP before 2017Q4, see below).
-- =====================================================================
SELECT 'FILING duplicate accession' AS check_name, COUNT(*) - COUNT(DISTINCT accession) AS n_bad FROM FILING
UNION ALL SELECT 'FILING_OWNER duplicate (accession, owner_cik)', COUNT(*) - COUNT(DISTINCT accession, owner_cik) FROM FILING_OWNER
UNION ALL SELECT 'TRANSACTION_LINE duplicate key', COUNT(*) - COUNT(DISTINCT accession, table_kind, is_holding, line_no) FROM TRANSACTION_LINE
UNION ALL SELECT 'FOOTNOTE duplicate (accession, footnote_id)', COUNT(*) - COUNT(DISTINCT accession, footnote_id) FROM FOOTNOTE
UNION ALL SELECT 'FORM13F_SUBMISSION duplicate accession', COUNT(*) - COUNT(DISTINCT ACCESSION_NUMBER) FROM FORM13F_SUBMISSION
UNION ALL SELECT 'FORM13F_COVERPAGE duplicate accession', COUNT(*) - COUNT(DISTINCT ACCESSION_NUMBER) FROM FORM13F_COVERPAGE
UNION ALL SELECT 'FORM13F_INFOTABLE duplicate key', COUNT(*) - COUNT(DISTINCT ACCESSION_NUMBER, INFOTABLE_SK) FROM FORM13F_INFOTABLE
UNION ALL SELECT 'FORM13F_SUMMARYPAGE duplicate accession', COUNT(*) - COUNT(DISTINCT ACCESSION_NUMBER) FROM FORM13F_SUMMARYPAGE
UNION ALL SELECT 'ID_MAP duplicate (cusip, quarter)', COUNT(*) - COUNT(DISTINCT cusip, quarter) FROM ID_MAP
UNION ALL SELECT 'FILING accession format', COUNT_IF(NOT REGEXP_LIKE(accession, '[0-9]{10}-[0-9]{2}-[0-9]{6}')) FROM FILING
UNION ALL SELECT 'FILING document_type', COUNT_IF(document_type NOT IN ('3', '3/A', '4', '4/A', '5', '5/A')) FROM FILING
UNION ALL SELECT 'CIK not 10 digits (FILING, FILING_OWNER, FORM13F_SUBMISSION, ID_MAP)',
  (SELECT COUNT_IF(NOT REGEXP_LIKE(issuer_cik, '[0-9]{10}')) FROM FILING)
  + (SELECT COUNT_IF(NOT REGEXP_LIKE(owner_cik, '[0-9]{10}')) FROM FILING_OWNER)
  + (SELECT COUNT_IF(NOT REGEXP_LIKE(CIK, '[0-9]{10}')) FROM FORM13F_SUBMISSION)
  + (SELECT COUNT_IF(NOT REGEXP_LIKE(cik, '[0-9]{10}')) FROM ID_MAP)
-- CUSIP, split by the 13F report quarter (FORM13F_SUBMISSION.PERIODOFREPORT, the column 05 picks
-- FACT_FUND_HOLDING's quarters by). The two rows add up to every bad CUSIP in FORM13F_INFOTABLE and ID_MAP.
--   2017Q4 on, and ID_MAP: expect 0. 2017Q4 is the first of the 32 all-history HOLDING_QUARTERS
--     (05_mart.sql header; config/signals.yaml backtest.first_quarter 2018Q1 needs the quarter before).
--     It is written here because 02 runs before 05 and does not take HOLDING_QUARTERS;
--     snowflake/tests/test_cusip_check_window.py checks the two agree. A row whose accession is not in
--     FORM13F_SUBMISSION is counted here too, so it cannot fall out of both rows.
--   Before 2017Q4: report only, not expected to be 0 (CLO-72, Frank 12/5). In the raw SEC 13F the
--     CUSIP of these rows has the wrong length: 185,306 rows measured 12/5 on the 54 staged periods
--     (8 characters 149,965, 7 characters 30,375, 1-6 characters 4,966; none NULL, all upper case),
--     the latest in report quarter 2016Q3. They are not in the 32 quarters (2017Q4-2025Q3), so
--     FACT_FUND_HOLDING never reads them. The same 12/5 count from 2017Q4 on was 0 (of 93,060,173 rows).
--   COALESCE(..., 0): in Snowflake COUNT_IF over no rows is NULL, not 0 (checked 12/6). Without it a
--     run with no 13F before 2017Q4 (check-in) would print NULL here, and an empty window would turn
--     the ID_MAP count into NULL too.
UNION ALL SELECT 'CUSIP not 9 upper-case characters (FORM13F_INFOTABLE 2017Q4 on, ID_MAP)',
  COALESCE((SELECT COUNT_IF(NOT REGEXP_LIKE(i.CUSIP, '[0-9A-Z]{9}'))
            FROM FORM13F_INFOTABLE i LEFT JOIN FORM13F_SUBMISSION s USING (ACCESSION_NUMBER)
            WHERE COALESCE(s.PERIODOFREPORT >= '2017-10-01'::DATE, TRUE)), 0)
  + COALESCE((SELECT COUNT_IF(NOT REGEXP_LIKE(cusip, '[0-9A-Z]{9}')) FROM ID_MAP), 0)
UNION ALL SELECT 'CUSIP not 9 upper-case characters (FORM13F_INFOTABLE before 2017Q4), report only',
  COALESCE((SELECT COUNT_IF(NOT REGEXP_LIKE(i.CUSIP, '[0-9A-Z]{9}'))
            FROM FORM13F_INFOTABLE i JOIN FORM13F_SUBMISSION s USING (ACCESSION_NUMBER)
            WHERE s.PERIODOFREPORT < '2017-10-01'::DATE), 0)
UNION ALL SELECT 'TRANSACTION_LINE acquired_disposed not A/D', COUNT_IF(acquired_disposed NOT IN ('A', 'D')) FROM TRANSACTION_LINE
UNION ALL SELECT 'TRANSACTION_LINE direct_indirect not D/I', COUNT_IF(direct_indirect NOT IN ('D', 'I')) FROM TRANSACTION_LINE
UNION ALL SELECT 'TRANSACTION_LINE holding with a code', COUNT_IF(is_holding AND transaction_code IS NOT NULL) FROM TRANSACTION_LINE
UNION ALL SELECT 'TRANSACTION_LINE negative shares', COUNT_IF(shares < 0) FROM TRANSACTION_LINE
UNION ALL SELECT 'FILING_OWNER / TRANSACTION_LINE / FOOTNOTE rows without a FILING',
  (SELECT COUNT(*) FROM FILING_OWNER o WHERE NOT EXISTS (SELECT 1 FROM FILING f WHERE f.accession = o.accession))
  + (SELECT COUNT(*) FROM TRANSACTION_LINE t WHERE NOT EXISTS (SELECT 1 FROM FILING f WHERE f.accession = t.accession))
  + (SELECT COUNT(*) FROM FOOTNOTE n WHERE NOT EXISTS (SELECT 1 FROM FILING f WHERE f.accession = n.accession))
ORDER BY check_name;
