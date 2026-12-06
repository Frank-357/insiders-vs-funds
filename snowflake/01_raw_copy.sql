-- snowflake/01_raw_copy.sql
-- CLO-59 · P7-2 COPY the staged SEC files (GCS) into RAW, as-is.
--
-- Loads the files CLO-37 converts to gzip TSV under staged/<source>/<period>/<TABLE>.tsv.gz,
-- plus the id_map CSV (CLO-49), into one RAW table per source table. RAW keeps every value as
-- text, exactly as in the file, plus four lineage columns:
--   _SOURCE_FILE         path of the staged file the row came from
--   _FILE_ROW_NUMBER     line number in that file
--   _FILE_LAST_MODIFIED  when that file was last written to the bucket (which version of the file)
--   _LOADED_AT           when COPY read it
-- Typing and the Cloud SQL shape come next, in 02_staging.sql.
--
-- Run (needs the LOADER role, which TRANSFORMER inherits):
--   snow sql -c <connection_name> -f snowflake/01_raw_copy.sql \
--     -D "STAGED=@INSIDERS.RAW.GCS_RAW/staged" \
--     -D "FORM345_PERIODS=2024q4|2025q1|2025q2|2025q3|2025q4" \
--     -D "FORM13F_PERIODS=01jun2025-31aug2025|01sep2025-30nov2025" \
--     -D "ID_MAP_QUARTERS=2025Q3" \
--     -D "ID_MAP_EXPECTED=1"
-- The periods are regex alternatives matched against the folder names, so a new quarter is one
-- more "|...". All history (CLO-61; CLO-111 staged every period, 8 Form 3/4/5 tables per period):
--     -D "FORM345_PERIODS=201[7-9]q[1-4]|202[0-5]q[1-4]"   (2017q1-2025q4, the quarters Cloud SQL has)
--     -D "FORM13F_PERIODS=[^/]+"                            (all 54 13F periods)
-- ID_MAP_EXPECTED is how many id_map quarters the run must find; the run stops when the staged
-- quarters are not exactly that many. Too few is otherwise silent (COPY just loads 0 files for a
-- missing quarter, and 05/the backtest carry the previous quarter's mapping forward); too many
-- means ID_MAP_QUARTERS matched a folder that is not one of this load's quarters (CLO-120).
-- All history, 2017Q4-2025Q3:
--     -D "ID_MAP_QUARTERS=2017Q4|201[89]Q[1-4]|202[0-4]Q[1-4]|2025Q[1-3]" -D "ID_MAP_EXPECTED=32"
-- Form 3/4/5 in RAW is only read by 02_staging.sql with FORM345_SOURCE=dataset; with cloudsql, STAGING
-- comes from RAW.CLOUDSQL_* and the periods above only feed the file -> RAW check (07, layer 1).
-- SUBMISSION has 13 columns in 2006q1-2022q4 and 14 from 2023q1 (AFF10B5ONE added at the end,
-- CLO-111). The header check accepts the 13-column header for SUBMISSION, and COPY reads the missing
-- 14th column as NULL (checked on 2017q1: $14 is NULL on all 70,217 rows).
--
-- Re-runnable: COPY keeps load metadata per table (which files, with which checksum) and skips
-- files it has already loaded, so a second run loads 0 files and adds 0 rows. A file that was re-uploaded with new
-- content is loaded again; 02_staging.sql then keeps only the newest version of each file.
-- RAW tables are CREATE IF NOT EXISTS on purpose: replacing a table would forget which files it
-- has loaded. To change a RAW table's columns, drop it and re-run (it reloads everything).
--
-- Reading options on top of the CLO-37 contract (CSV, tab, SKIP_HEADER = 1):
--   ESCAPE_UNENCLOSED_FIELD = NONE  SEC text contains backslashes (2025q3 SUBMISSION: 61 lines).
--                                   Snowflake's default treats "\" as an escape character, and a
--                                   field ending in "\" would swallow the next tab.
--   FIELD_OPTIONALLY_ENCLOSED_BY    SEC quotes a value that contains a double quote the CSV way:
--                                   the whole value in double quotes, each quote inside doubled,
--                                   e.g. "/s/ ... Hamlet Holdings LLC (""HH"") ..." (2017q4
--                                   OWNER_SIGNATURE). No other field has a double quote in it.
--     = '"' for Form 345 (FORM345_TSV), so RAW holds the value as filed: /s/ ... ("HH") ...
--           All staged quarters (2006q1-2026q3) have 1,058,004 such values (2025q3 FOOTNOTES:
--           13,827), and reading them this way changes no row or column count.
--     = NONE for 13F (SEC_TSV), so the quotes stay in RAW as text. 13F files are quoted the same
--           way (7,922 values in 54 periods), but Databricks Bronze (CLO-52, PR #50) also reads
--           them with quoting off, so RAW and Bronze hold the same text; switching 13F means
--           switching both.
--   Form 345 RAW tables loaded before FORM345_TSV still hold the quoted text. COPY skips files it
--   has already loaded, whatever the format, so drop those tables and re-run to reload them.
-- COPY with a column list cannot check the number of columns, so section 3 compares every
-- staged file's header with its RAW table before anything is loaded, and stops on a mismatch.

USE ROLE LOADER;
USE WAREHOUSE TEAM6_WH;
USE SCHEMA INSIDERS.RAW;


-- =====================================================================
-- 1. File formats
-- =====================================================================
-- 13F: double quotes are kept as text (header note above).
CREATE OR REPLACE FILE FORMAT SEC_TSV
  TYPE = CSV FIELD_DELIMITER = '\t' SKIP_HEADER = 1 COMPRESSION = AUTO ENCODING = 'UTF8'
  FIELD_OPTIONALLY_ENCLOSED_BY = NONE ESCAPE_UNENCLOSED_FIELD = NONE
  EMPTY_FIELD_AS_NULL = TRUE NULL_IF = () TRIM_SPACE = FALSE
  COMMENT = 'SEC data set tables as gzip TSV (CLO-37); see snowflake/01_raw_copy.sql';

-- Form 345: SEC_TSV, except that a value in double quotes is read the CSV way (header note above).
CREATE OR REPLACE FILE FORMAT FORM345_TSV
  TYPE = CSV FIELD_DELIMITER = '\t' SKIP_HEADER = 1 COMPRESSION = AUTO ENCODING = 'UTF8'
  FIELD_OPTIONALLY_ENCLOSED_BY = '"' ESCAPE_UNENCLOSED_FIELD = NONE
  EMPTY_FIELD_AS_NULL = TRUE NULL_IF = () TRIM_SPACE = FALSE
  COMMENT = 'SEC Form 345 data set tables as gzip TSV (CLO-37), CSV quoting; see snowflake/01_raw_copy.sql';

CREATE OR REPLACE FILE FORMAT ID_MAP_CSV
  TYPE = CSV FIELD_DELIMITER = ',' SKIP_HEADER = 1 COMPRESSION = AUTO ENCODING = 'UTF8'
  FIELD_OPTIONALLY_ENCLOSED_BY = '"' ESCAPE_UNENCLOSED_FIELD = NONE
  EMPTY_FIELD_AS_NULL = TRUE NULL_IF = () TRIM_SPACE = FALSE
  COMMENT = 'id_map_v1_<quarter>.csv from ingestion/id_map (CLO-49)';

-- Whole lines, for the header check in section 3.
CREATE OR REPLACE FILE FORMAT SEC_LINE
  TYPE = CSV FIELD_DELIMITER = NONE SKIP_HEADER = 0 COMPRESSION = AUTO ENCODING = 'UTF8'
  FIELD_OPTIONALLY_ENCLOSED_BY = NONE ESCAPE_UNENCLOSED_FIELD = NONE
  COMMENT = 'one column per line; used to read file headers';


-- =====================================================================
-- 2. RAW tables: the file's columns in the file's order, all text, plus lineage.
--    Column lists are the headers of the 2025q3 / 01jun2025-31aug2025 SEC files. SEC's own
--    *_metadata.json differs in two places (it lists CONTACT_* columns that SUBMISSION does not
--    have, and calls EQUITY_SWAP_TRANS_CD_FN EQUITY_SWAP_INVOLVED_FN), so the files win.
-- =====================================================================
CREATE TABLE IF NOT EXISTS FORM345_SUBMISSION (
  ACCESSION_NUMBER VARCHAR, FILING_DATE VARCHAR, PERIOD_OF_REPORT VARCHAR, DATE_OF_ORIG_SUB VARCHAR,
  NO_SECURITIES_OWNED VARCHAR, NOT_SUBJECT_SEC16 VARCHAR, FORM3_HOLDINGS_REPORTED VARCHAR,
  FORM4_TRANS_REPORTED VARCHAR, DOCUMENT_TYPE VARCHAR, ISSUERCIK VARCHAR, ISSUERNAME VARCHAR,
  ISSUERTRADINGSYMBOL VARCHAR, REMARKS VARCHAR, AFF10B5ONE VARCHAR,
  _SOURCE_FILE VARCHAR, _FILE_ROW_NUMBER NUMBER, _FILE_LAST_MODIFIED TIMESTAMP_NTZ, _LOADED_AT TIMESTAMP_LTZ
);

CREATE TABLE IF NOT EXISTS FORM345_REPORTINGOWNER (
  ACCESSION_NUMBER VARCHAR, RPTOWNERCIK VARCHAR, RPTOWNERNAME VARCHAR, RPTOWNER_RELATIONSHIP VARCHAR,
  RPTOWNER_TITLE VARCHAR, RPTOWNER_TXT VARCHAR, RPTOWNER_STREET1 VARCHAR, RPTOWNER_STREET2 VARCHAR,
  RPTOWNER_CITY VARCHAR, RPTOWNER_STATE VARCHAR, RPTOWNER_ZIPCODE VARCHAR, RPTOWNER_STATE_DESC VARCHAR,
  FILE_NUMBER VARCHAR,
  _SOURCE_FILE VARCHAR, _FILE_ROW_NUMBER NUMBER, _FILE_LAST_MODIFIED TIMESTAMP_NTZ, _LOADED_AT TIMESTAMP_LTZ
);

CREATE TABLE IF NOT EXISTS FORM345_NONDERIV_TRANS (
  ACCESSION_NUMBER VARCHAR, NONDERIV_TRANS_SK VARCHAR, SECURITY_TITLE VARCHAR,
  SECURITY_TITLE_FN VARCHAR, TRANS_DATE VARCHAR, TRANS_DATE_FN VARCHAR, DEEMED_EXECUTION_DATE VARCHAR,
  DEEMED_EXECUTION_DATE_FN VARCHAR, TRANS_FORM_TYPE VARCHAR, TRANS_CODE VARCHAR,
  EQUITY_SWAP_INVOLVED VARCHAR, EQUITY_SWAP_TRANS_CD_FN VARCHAR, TRANS_TIMELINESS VARCHAR,
  TRANS_TIMELINESS_FN VARCHAR, TRANS_SHARES VARCHAR, TRANS_SHARES_FN VARCHAR,
  TRANS_PRICEPERSHARE VARCHAR, TRANS_PRICEPERSHARE_FN VARCHAR, TRANS_ACQUIRED_DISP_CD VARCHAR,
  TRANS_ACQUIRED_DISP_CD_FN VARCHAR, SHRS_OWND_FOLWNG_TRANS VARCHAR, SHRS_OWND_FOLWNG_TRANS_FN VARCHAR,
  VALU_OWND_FOLWNG_TRANS VARCHAR, VALU_OWND_FOLWNG_TRANS_FN VARCHAR, DIRECT_INDIRECT_OWNERSHIP VARCHAR,
  DIRECT_INDIRECT_OWNERSHIP_FN VARCHAR, NATURE_OF_OWNERSHIP VARCHAR, NATURE_OF_OWNERSHIP_FN VARCHAR,
  _SOURCE_FILE VARCHAR, _FILE_ROW_NUMBER NUMBER, _FILE_LAST_MODIFIED TIMESTAMP_NTZ, _LOADED_AT TIMESTAMP_LTZ
);

CREATE TABLE IF NOT EXISTS FORM345_NONDERIV_HOLDING (
  ACCESSION_NUMBER VARCHAR, NONDERIV_HOLDING_SK VARCHAR, SECURITY_TITLE VARCHAR,
  SECURITY_TITLE_FN VARCHAR, TRANS_FORM_TYPE VARCHAR, TRANS_FORM_TYPE_FN VARCHAR,
  SHRS_OWND_FOLWNG_TRANS VARCHAR, SHRS_OWND_FOLWNG_TRANS_FN VARCHAR, VALU_OWND_FOLWNG_TRANS VARCHAR,
  VALU_OWND_FOLWNG_TRANS_FN VARCHAR, DIRECT_INDIRECT_OWNERSHIP VARCHAR,
  DIRECT_INDIRECT_OWNERSHIP_FN VARCHAR, NATURE_OF_OWNERSHIP VARCHAR, NATURE_OF_OWNERSHIP_FN VARCHAR,
  _SOURCE_FILE VARCHAR, _FILE_ROW_NUMBER NUMBER, _FILE_LAST_MODIFIED TIMESTAMP_NTZ, _LOADED_AT TIMESTAMP_LTZ
);

CREATE TABLE IF NOT EXISTS FORM345_DERIV_TRANS (
  ACCESSION_NUMBER VARCHAR, DERIV_TRANS_SK VARCHAR, SECURITY_TITLE VARCHAR, SECURITY_TITLE_FN VARCHAR,
  CONV_EXERCISE_PRICE VARCHAR, CONV_EXERCISE_PRICE_FN VARCHAR, TRANS_DATE VARCHAR,
  TRANS_DATE_FN VARCHAR, DEEMED_EXECUTION_DATE VARCHAR, DEEMED_EXECUTION_DATE_FN VARCHAR,
  TRANS_FORM_TYPE VARCHAR, TRANS_CODE VARCHAR, EQUITY_SWAP_INVOLVED VARCHAR,
  EQUITY_SWAP_TRANS_CD_FN VARCHAR, TRANS_TIMELINESS VARCHAR, TRANS_TIMELINESS_FN VARCHAR,
  TRANS_SHARES VARCHAR, TRANS_SHARES_FN VARCHAR, TRANS_TOTAL_VALUE VARCHAR,
  TRANS_TOTAL_VALUE_FN VARCHAR, TRANS_PRICEPERSHARE VARCHAR, TRANS_PRICEPERSHARE_FN VARCHAR,
  TRANS_ACQUIRED_DISP_CD VARCHAR, TRANS_ACQUIRED_DISP_CD_FN VARCHAR, EXCERCISE_DATE VARCHAR,
  EXCERCISE_DATE_FN VARCHAR, EXPIRATION_DATE VARCHAR, EXPIRATION_DATE_FN VARCHAR,
  UNDLYNG_SEC_TITLE VARCHAR, UNDLYNG_SEC_TITLE_FN VARCHAR, UNDLYNG_SEC_SHARES VARCHAR,
  UNDLYNG_SEC_SHARES_FN VARCHAR, UNDLYNG_SEC_VALUE VARCHAR, UNDLYNG_SEC_VALUE_FN VARCHAR,
  SHRS_OWND_FOLWNG_TRANS VARCHAR, SHRS_OWND_FOLWNG_TRANS_FN VARCHAR, VALU_OWND_FOLWNG_TRANS VARCHAR,
  VALU_OWND_FOLWNG_TRANS_FN VARCHAR, DIRECT_INDIRECT_OWNERSHIP VARCHAR,
  DIRECT_INDIRECT_OWNERSHIP_FN VARCHAR, NATURE_OF_OWNERSHIP VARCHAR, NATURE_OF_OWNERSHIP_FN VARCHAR,
  _SOURCE_FILE VARCHAR, _FILE_ROW_NUMBER NUMBER, _FILE_LAST_MODIFIED TIMESTAMP_NTZ, _LOADED_AT TIMESTAMP_LTZ
);

CREATE TABLE IF NOT EXISTS FORM345_DERIV_HOLDING (
  ACCESSION_NUMBER VARCHAR, DERIV_HOLDING_SK VARCHAR, SECURITY_TITLE VARCHAR,
  SECURITY_TITLE_FN VARCHAR, CONV_EXERCISE_PRICE VARCHAR, CONV_EXERCISE_PRICE_FN VARCHAR,
  TRANS_FORM_TYPE VARCHAR, TRANS_FORM_TYPE_FN VARCHAR, EXERCISE_DATE VARCHAR, EXERCISE_DATE_FN VARCHAR,
  EXPIRATION_DATE VARCHAR, EXPIRATION_DATE_FN VARCHAR, UNDLYNG_SEC_TITLE VARCHAR,
  UNDLYNG_SEC_TITLE_FN VARCHAR, UNDLYNG_SEC_SHARES VARCHAR, UNDLYNG_SEC_SHARES_FN VARCHAR,
  UNDLYNG_SEC_VALUE VARCHAR, UNDLYNG_SEC_VALUE_FN VARCHAR, SHRS_OWND_FOLWNG_TRANS VARCHAR,
  SHRS_OWND_FOLWNG_TRANS_FN VARCHAR, VALU_OWND_FOLWNG_TRANS VARCHAR, VALU_OWND_FOLWNG_TRANS_FN VARCHAR,
  DIRECT_INDIRECT_OWNERSHIP VARCHAR, DIRECT_INDIRECT_OWNERSHIP_FN VARCHAR, NATURE_OF_OWNERSHIP VARCHAR,
  NATURE_OF_OWNERSHIP_FN VARCHAR,
  _SOURCE_FILE VARCHAR, _FILE_ROW_NUMBER NUMBER, _FILE_LAST_MODIFIED TIMESTAMP_NTZ, _LOADED_AT TIMESTAMP_LTZ
);

CREATE TABLE IF NOT EXISTS FORM345_FOOTNOTES (
  ACCESSION_NUMBER VARCHAR, FOOTNOTE_ID VARCHAR, FOOTNOTE_TXT VARCHAR,
  _SOURCE_FILE VARCHAR, _FILE_ROW_NUMBER NUMBER, _FILE_LAST_MODIFIED TIMESTAMP_NTZ, _LOADED_AT TIMESTAMP_LTZ
);

CREATE TABLE IF NOT EXISTS FORM13F_SUBMISSION (
  ACCESSION_NUMBER VARCHAR, FILING_DATE VARCHAR, SUBMISSIONTYPE VARCHAR, CIK VARCHAR,
  PERIODOFREPORT VARCHAR,
  _SOURCE_FILE VARCHAR, _FILE_ROW_NUMBER NUMBER, _FILE_LAST_MODIFIED TIMESTAMP_NTZ, _LOADED_AT TIMESTAMP_LTZ
);

CREATE TABLE IF NOT EXISTS FORM13F_COVERPAGE (
  ACCESSION_NUMBER VARCHAR, REPORTCALENDARORQUARTER VARCHAR, ISAMENDMENT VARCHAR, AMENDMENTNO VARCHAR,
  AMENDMENTTYPE VARCHAR, CONFDENIEDEXPIRED VARCHAR, DATEDENIEDEXPIRED VARCHAR, DATEREPORTED VARCHAR,
  REASONFORNONCONFIDENTIALITY VARCHAR, FILINGMANAGER_NAME VARCHAR, FILINGMANAGER_STREET1 VARCHAR,
  FILINGMANAGER_STREET2 VARCHAR, FILINGMANAGER_CITY VARCHAR, FILINGMANAGER_STATEORCOUNTRY VARCHAR,
  FILINGMANAGER_ZIPCODE VARCHAR, REPORTTYPE VARCHAR, FORM13FFILENUMBER VARCHAR, CRDNUMBER VARCHAR,
  SECFILENUMBER VARCHAR, PROVIDEINFOFORINSTRUCTION5 VARCHAR, ADDITIONALINFORMATION VARCHAR,
  _SOURCE_FILE VARCHAR, _FILE_ROW_NUMBER NUMBER, _FILE_LAST_MODIFIED TIMESTAMP_NTZ, _LOADED_AT TIMESTAMP_LTZ
);

CREATE TABLE IF NOT EXISTS FORM13F_INFOTABLE (
  ACCESSION_NUMBER VARCHAR, INFOTABLE_SK VARCHAR, NAMEOFISSUER VARCHAR, TITLEOFCLASS VARCHAR,
  CUSIP VARCHAR, FIGI VARCHAR, VALUE VARCHAR, SSHPRNAMT VARCHAR, SSHPRNAMTTYPE VARCHAR,
  PUTCALL VARCHAR, INVESTMENTDISCRETION VARCHAR, OTHERMANAGER VARCHAR, VOTING_AUTH_SOLE VARCHAR,
  VOTING_AUTH_SHARED VARCHAR, VOTING_AUTH_NONE VARCHAR,
  _SOURCE_FILE VARCHAR, _FILE_ROW_NUMBER NUMBER, _FILE_LAST_MODIFIED TIMESTAMP_NTZ, _LOADED_AT TIMESTAMP_LTZ
);

-- The filer's own totals for its information table, one row per filing (CLO-67 compares them with
-- INFOTABLE in 07_recon_checks.sql). All 54 staged periods have this same header.
CREATE TABLE IF NOT EXISTS FORM13F_SUMMARYPAGE (
  ACCESSION_NUMBER VARCHAR, OTHERINCLUDEDMANAGERSCOUNT VARCHAR, TABLEENTRYTOTAL VARCHAR,
  TABLEVALUETOTAL VARCHAR, ISCONFIDENTIALOMITTED VARCHAR,
  _SOURCE_FILE VARCHAR, _FILE_ROW_NUMBER NUMBER, _FILE_LAST_MODIFIED TIMESTAMP_NTZ, _LOADED_AT TIMESTAMP_LTZ
);

-- CHECK_DIGIT_OK and TICKER_SOURCE: the id_map file has them since 2026-11-16 (CLO-49, PR #44). An
-- ID_MAP_V1 created before that has 18 columns; drop it and re-run (header note above).
CREATE TABLE IF NOT EXISTS ID_MAP_V1 (
  QUARTER VARCHAR, CUSIP VARCHAR, CUSIP6 VARCHAR, CIK VARCHAR, TICKER VARCHAR, CATEGORY VARCHAR,
  METHOD VARCHAR, NAME_13F VARCHAR, TITLE_13F VARCHAR, CIK_NAME VARCHAR, NAME_SIM VARCHAR,
  NEEDS_REVIEW VARCHAR, CHECK_DIGIT_OK VARCHAR, FIGI_NAME VARCHAR, SECURITY_TYPE VARCHAR, COMPOSITE_FIGI VARCHAR,
  HOLDERS VARCHAR, "ROWS" VARCHAR, VALUE VARCHAR, TICKER_SOURCE VARCHAR,
  _SOURCE_FILE VARCHAR, _FILE_ROW_NUMBER NUMBER, _FILE_LAST_MODIFIED TIMESTAMP_NTZ, _LOADED_AT TIMESTAMP_LTZ
);


-- =====================================================================
-- 3. Header check: every staged file in scope must have exactly the columns of its RAW table,
--    in the same order. COPY loads by position, so a reordered or extra column would otherwise
--    land in the wrong column without an error. Files of tables we do not load (no RAW table)
--    are listed and skipped. Reads each file once, about a minute for the two INFOTABLEs.
-- =====================================================================
CREATE OR REPLACE TEMPORARY TABLE HEADER_CHECK AS
WITH staged AS (
  SELECT METADATA$FILENAME AS file_name,
         'FORM345_' || REGEXP_SUBSTR(METADATA$FILENAME, '([A-Z0-9_]+)[.]tsv[.]gz$', 1, 1, 'e') AS raw_table,
         $1 AS file_header
  FROM <% STAGED %>/form345/
       (FILE_FORMAT => 'SEC_LINE', PATTERN => '.*form345/(<% FORM345_PERIODS %>)/[A-Z0-9_]+[.]tsv[.]gz')
  WHERE METADATA$FILE_ROW_NUMBER = 1
  UNION ALL
  SELECT METADATA$FILENAME,
         'FORM13F_' || REGEXP_SUBSTR(METADATA$FILENAME, '([A-Z0-9_]+)[.]tsv[.]gz$', 1, 1, 'e'),
         $1
  FROM <% STAGED %>/13f/
       (FILE_FORMAT => 'SEC_LINE', PATTERN => '.*13f/(<% FORM13F_PERIODS %>)/[A-Z0-9_]+[.]tsv[.]gz')
  WHERE METADATA$FILE_ROW_NUMBER = 1
  UNION ALL
  SELECT METADATA$FILENAME, 'ID_MAP_V1', UPPER(REPLACE($1, ',', '\t'))
  FROM <% STAGED %>/id_map/
       (FILE_FORMAT => 'SEC_LINE', PATTERN => '.*id_map/(<% ID_MAP_QUARTERS %>)/id_map_v1_[0-9]{4}Q[1-4][.]csv')
  WHERE METADATA$FILE_ROW_NUMBER = 1
),
expected AS (
  SELECT table_name AS raw_table,
         LISTAGG(column_name, '\t') WITHIN GROUP (ORDER BY ordinal_position) AS expected_header
  FROM INSIDERS.INFORMATION_SCHEMA.COLUMNS
  WHERE table_schema = 'RAW' AND LEFT(column_name, 1) <> '_'
  GROUP BY table_name
)
SELECT s.file_name, s.raw_table,
       CASE WHEN e.raw_table IS NULL THEN 'skipped: no RAW table'
            WHEN s.file_header = e.expected_header THEN 'ok'
            -- SUBMISSION before 2023q1: the same columns without the last one, AFF10B5ONE (header note)
            WHEN s.raw_table = 'FORM345_SUBMISSION' AND s.file_header || '\tAFF10B5ONE' = e.expected_header
                 THEN 'ok: no AFF10B5ONE'
            ELSE 'MISMATCH' END AS status,
       s.file_header, e.expected_header
FROM staged s LEFT JOIN expected e USING (raw_table);

SELECT file_name, raw_table, status FROM HEADER_CHECK ORDER BY file_name;

-- Stops the run (snow sql exits at the first error) before any COPY.
-- To see the difference: SELECT * FROM HEADER_CHECK WHERE status = 'MISMATCH';
EXECUTE IMMEDIATE $$
DECLARE
  header_mismatch EXCEPTION (-20001, 'A staged file does not have the columns of its RAW table; nothing was loaded. See HEADER_CHECK.');
  id_map_missing EXCEPTION (-20002, 'The number of staged id_map quarters is not ID_MAP_EXPECTED; nothing was loaded. See HEADER_CHECK (raw_table = ID_MAP_V1).');
  n_bad INTEGER;
  n_ok INTEGER;
  n_id_map INTEGER;
BEGIN
  n_bad := (SELECT COUNT(*) FROM HEADER_CHECK WHERE status = 'MISMATCH');
  n_ok := (SELECT COUNT(*) FROM HEADER_CHECK WHERE STARTSWITH(status, 'ok'));
  -- Quarters, not files: a wider ID_MAP_QUARTERS (e.g. [^/]+) also matches 2026Q2/ and any stray
  -- copy under staged/id_map/, and a file count would then hide a missing quarter.
  n_id_map := (SELECT COUNT(DISTINCT REGEXP_SUBSTR(file_name, 'id_map/([0-9]{4}Q[1-4])/', 1, 1, 'e'))
               FROM HEADER_CHECK WHERE raw_table = 'ID_MAP_V1');
  IF (n_bad > 0) THEN
    RAISE header_mismatch;
  END IF;
  IF (n_id_map <> <% ID_MAP_EXPECTED %>) THEN
    RAISE id_map_missing;
  END IF;
  RETURN 'header check ok: ' || n_ok || ' file(s), ' || n_id_map || ' id_map quarter(s)';
END;
$$;


-- =====================================================================
-- 4. COPY. Files already loaded into a table are skipped ("0 files processed" on a re-run).
--    ON_ERROR is the default ABORT_STATEMENT: one bad row aborts that whole COPY statement.
-- =====================================================================
COPY INTO FORM345_SUBMISSION
  FROM (SELECT $1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14,
               METADATA$FILENAME, METADATA$FILE_ROW_NUMBER, METADATA$FILE_LAST_MODIFIED, METADATA$START_SCAN_TIME
        FROM <% STAGED %>/form345/)
  PATTERN = '.*form345/(<% FORM345_PERIODS %>)/SUBMISSION[.]tsv[.]gz'
  FILE_FORMAT = (FORMAT_NAME = 'FORM345_TSV');

COPY INTO FORM345_REPORTINGOWNER
  FROM (SELECT $1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13,
               METADATA$FILENAME, METADATA$FILE_ROW_NUMBER, METADATA$FILE_LAST_MODIFIED, METADATA$START_SCAN_TIME
        FROM <% STAGED %>/form345/)
  PATTERN = '.*form345/(<% FORM345_PERIODS %>)/REPORTINGOWNER[.]tsv[.]gz'
  FILE_FORMAT = (FORMAT_NAME = 'FORM345_TSV');

COPY INTO FORM345_NONDERIV_TRANS
  FROM (SELECT $1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14, $15, $16, $17, $18, $19, $20, $21, $22, $23, $24, $25, $26, $27, $28,
               METADATA$FILENAME, METADATA$FILE_ROW_NUMBER, METADATA$FILE_LAST_MODIFIED, METADATA$START_SCAN_TIME
        FROM <% STAGED %>/form345/)
  PATTERN = '.*form345/(<% FORM345_PERIODS %>)/NONDERIV_TRANS[.]tsv[.]gz'
  FILE_FORMAT = (FORMAT_NAME = 'FORM345_TSV');

COPY INTO FORM345_NONDERIV_HOLDING
  FROM (SELECT $1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14,
               METADATA$FILENAME, METADATA$FILE_ROW_NUMBER, METADATA$FILE_LAST_MODIFIED, METADATA$START_SCAN_TIME
        FROM <% STAGED %>/form345/)
  PATTERN = '.*form345/(<% FORM345_PERIODS %>)/NONDERIV_HOLDING[.]tsv[.]gz'
  FILE_FORMAT = (FORMAT_NAME = 'FORM345_TSV');

COPY INTO FORM345_DERIV_TRANS
  FROM (SELECT $1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14, $15, $16, $17, $18, $19, $20, $21, $22, $23, $24, $25, $26, $27, $28, $29, $30, $31, $32, $33, $34, $35, $36, $37, $38, $39, $40, $41, $42,
               METADATA$FILENAME, METADATA$FILE_ROW_NUMBER, METADATA$FILE_LAST_MODIFIED, METADATA$START_SCAN_TIME
        FROM <% STAGED %>/form345/)
  PATTERN = '.*form345/(<% FORM345_PERIODS %>)/DERIV_TRANS[.]tsv[.]gz'
  FILE_FORMAT = (FORMAT_NAME = 'FORM345_TSV');

COPY INTO FORM345_DERIV_HOLDING
  FROM (SELECT $1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14, $15, $16, $17, $18, $19, $20, $21, $22, $23, $24, $25, $26,
               METADATA$FILENAME, METADATA$FILE_ROW_NUMBER, METADATA$FILE_LAST_MODIFIED, METADATA$START_SCAN_TIME
        FROM <% STAGED %>/form345/)
  PATTERN = '.*form345/(<% FORM345_PERIODS %>)/DERIV_HOLDING[.]tsv[.]gz'
  FILE_FORMAT = (FORMAT_NAME = 'FORM345_TSV');

COPY INTO FORM345_FOOTNOTES
  FROM (SELECT $1, $2, $3,
               METADATA$FILENAME, METADATA$FILE_ROW_NUMBER, METADATA$FILE_LAST_MODIFIED, METADATA$START_SCAN_TIME
        FROM <% STAGED %>/form345/)
  PATTERN = '.*form345/(<% FORM345_PERIODS %>)/FOOTNOTES[.]tsv[.]gz'
  FILE_FORMAT = (FORMAT_NAME = 'FORM345_TSV');

COPY INTO FORM13F_SUBMISSION
  FROM (SELECT $1, $2, $3, $4, $5,
               METADATA$FILENAME, METADATA$FILE_ROW_NUMBER, METADATA$FILE_LAST_MODIFIED, METADATA$START_SCAN_TIME
        FROM <% STAGED %>/13f/)
  PATTERN = '.*13f/(<% FORM13F_PERIODS %>)/SUBMISSION[.]tsv[.]gz'
  FILE_FORMAT = (FORMAT_NAME = 'SEC_TSV');

COPY INTO FORM13F_COVERPAGE
  FROM (SELECT $1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14, $15, $16, $17, $18, $19, $20, $21,
               METADATA$FILENAME, METADATA$FILE_ROW_NUMBER, METADATA$FILE_LAST_MODIFIED, METADATA$START_SCAN_TIME
        FROM <% STAGED %>/13f/)
  PATTERN = '.*13f/(<% FORM13F_PERIODS %>)/COVERPAGE[.]tsv[.]gz'
  FILE_FORMAT = (FORMAT_NAME = 'SEC_TSV');

COPY INTO FORM13F_INFOTABLE
  FROM (SELECT $1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14, $15,
               METADATA$FILENAME, METADATA$FILE_ROW_NUMBER, METADATA$FILE_LAST_MODIFIED, METADATA$START_SCAN_TIME
        FROM <% STAGED %>/13f/)
  PATTERN = '.*13f/(<% FORM13F_PERIODS %>)/INFOTABLE[.]tsv[.]gz'
  FILE_FORMAT = (FORMAT_NAME = 'SEC_TSV');

COPY INTO FORM13F_SUMMARYPAGE
  FROM (SELECT $1, $2, $3, $4, $5,
               METADATA$FILENAME, METADATA$FILE_ROW_NUMBER, METADATA$FILE_LAST_MODIFIED, METADATA$START_SCAN_TIME
        FROM <% STAGED %>/13f/)
  PATTERN = '.*13f/(<% FORM13F_PERIODS %>)/SUMMARYPAGE[.]tsv[.]gz'
  FILE_FORMAT = (FORMAT_NAME = 'SEC_TSV');

COPY INTO ID_MAP_V1
  FROM (SELECT $1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14, $15, $16, $17, $18, $19, $20,
               METADATA$FILENAME, METADATA$FILE_ROW_NUMBER, METADATA$FILE_LAST_MODIFIED, METADATA$START_SCAN_TIME
        FROM <% STAGED %>/id_map/)
  PATTERN = '.*id_map/(<% ID_MAP_QUARTERS %>)/id_map_v1_[0-9]{4}Q[1-4][.]csv'
  FILE_FORMAT = (FORMAT_NAME = 'ID_MAP_CSV');
