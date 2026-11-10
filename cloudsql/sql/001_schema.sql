-- CLO-46 · P4-2: operational store (Cloud SQL, MySQL 8.0), normalized to 3NF.
--
-- What lives here (CLO-23): every Form 3/4/5 since 2006 (history from SEC's Form 3/4/5
-- data sets + live filings from ingestion/form4/parser.py), the company and insider
-- registries, and the CUSIP -> CIK -> ticker map. 13F and FSN do NOT come here.
--
-- Conventions (CLAUDE.md): CIK = CHAR(10) zero-padded; CUSIP = CHAR(9) upper case;
-- accession = '0001234567-26-000123'; dates DATE; timestamps DATETIME in UTC;
-- units in column names. Re-runnable: CREATE TABLE IF NOT EXISTS.
--
-- Grain / keys / loaders: docs/data_model.md (Cloud SQL section). ER diagram:
-- docs/er_cloudsql.md.

SET NAMES utf8mb4;

-- ------------------------------------------------------------------ registries

-- One row per issuer (company that files under its CIK). Current attributes only;
-- history (name / ticker changes) becomes SCD2 in Snowflake (P7-5).
CREATE TABLE IF NOT EXISTS company (
  cik              CHAR(10) CHARACTER SET ascii COLLATE ascii_bin      NOT NULL,
  name             VARCHAR(255)  NOT NULL,
  ticker           VARCHAR(20)   NULL,            -- convenience copy of the latest ticker; NOT a source of truth (docs/data_model.md)
  updated_at       DATETIME      NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (cik),
  KEY ix_company_ticker (ticker),
  CONSTRAINT ck_company_cik CHECK (cik REGEXP '^[0-9]{10}$')
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

-- One row per reporting person or entity (insider / 10% owner), by its own CIK.
CREATE TABLE IF NOT EXISTS reporting_owner (
  owner_cik        CHAR(10) CHARACTER SET ascii COLLATE ascii_bin      NOT NULL,
  name             VARCHAR(255)  NOT NULL,
  updated_at       DATETIME      NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (owner_cik),
  CONSTRAINT ck_owner_cik CHECK (owner_cik REGEXP '^[0-9]{10}$')
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

-- ------------------------------------------------------------------ filings

-- One row per ownership filing (accession number). A 4/A amendment is its own row and
-- carries amends_accession (the previous version it replaces: the original, or the earlier 4/A), set by
-- the loader (ingestion/form4/load.py) within one family (issuer + period + form + the same owner set).
-- An original's amends_accession is never set; a row is only UPDATEd to relink a 4/A or to fill a
-- missing public date, so filing is append-mostly.
-- "Currently valid" filings are derived: see the filing_current view below.
CREATE TABLE IF NOT EXISTS filing (
  accession                   CHAR(20) CHARACTER SET ascii COLLATE ascii_bin     NOT NULL,
  document_type               VARCHAR(4)   NOT NULL,          -- 3, 3/A, 4, 4/A, 5, 5/A
  issuer_cik                  CHAR(10) CHARACTER SET ascii COLLATE ascii_bin     NOT NULL,
  issuer_name_as_filed        VARCHAR(255) NULL,              -- as written on this filing
  issuer_ticker_as_filed      VARCHAR(20)  NULL,
  period_of_report            DATE         NULL,
  filing_date                 DATE         NULL,              -- from data set / daily index
  accepted_at_utc             DATETIME     NULL,              -- live feed only
  date_of_original_submission DATE         NULL,              -- set on amendments
  amends_accession            CHAR(20) CHARACTER SET ascii COLLATE ascii_bin NULL,  -- only on amendments; see load.py
  aff10b5_one                 BOOLEAN      NULL,              -- Rule 10b5-1 box, NULL before 2023-04
  not_subject_to_section16    BOOLEAN      NULL,
  schema_version              VARCHAR(10)  NULL,
  remarks                     TEXT         NULL,
  signature_name              VARCHAR(255) NULL,
  signature_date              DATE         NULL,
  source                      VARCHAR(10)  NOT NULL,          -- 'dataset' | 'live'
  source_file                 VARCHAR(100) NULL,              -- e.g. 2026q2_form345.zip
  loaded_at_utc               DATETIME(6)  NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
  -- Watermark for the incremental sync to Snowflake (CLO-47). Changes on every UPDATE.
  -- Microseconds, UTC (loader runs SET time_zone = '+00:00'). CLO-47 re-reads an overlap
  -- window and de-duplicates with MERGE, because a row's stamp is the statement time, not
  -- the commit time.
  updated_at_utc              DATETIME(6)  NOT NULL DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6),
  PRIMARY KEY (accession),
  KEY ix_filing_updated (updated_at_utc),
  KEY ix_filing_amends (amends_accession),
  KEY ix_filing_issuer_date (issuer_cik, filing_date),
  KEY ix_filing_date (filing_date),
  KEY ix_filing_period (period_of_report),
  CONSTRAINT fk_filing_issuer FOREIGN KEY (issuer_cik) REFERENCES company (cik),
  CONSTRAINT fk_filing_amends FOREIGN KEY (amends_accession) REFERENCES filing (accession),
  CONSTRAINT ck_filing_accession CHECK (accession REGEXP '^[0-9]{10}-[0-9]{2}-[0-9]{6}$'),
  CONSTRAINT ck_filing_doctype CHECK (document_type IN ('3', '3/A', '4', '4/A', '5', '5/A')),
  CONSTRAINT ck_filing_source CHECK (source IN ('dataset', 'live')),
  -- the backtest dates an event by when it became public; one of the two must be known
  CONSTRAINT ck_filing_public_date CHECK (filing_date IS NOT NULL OR accepted_at_utc IS NOT NULL)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

-- One row per (filing, reporting owner): joint filings have several owners, and the
-- role (director / officer / 10% owner) belongs to the owner *on that filing*.
CREATE TABLE IF NOT EXISTS filing_owner (
  accession             CHAR(20) CHARACTER SET ascii COLLATE ascii_bin     NOT NULL,
  owner_cik             CHAR(10) CHARACTER SET ascii COLLATE ascii_bin     NOT NULL,
  owner_name_as_filed   VARCHAR(255) NULL,
  is_director           BOOLEAN      NOT NULL DEFAULT FALSE,
  is_officer            BOOLEAN      NOT NULL DEFAULT FALSE,
  is_ten_percent_owner  BOOLEAN      NOT NULL DEFAULT FALSE,
  is_other              BOOLEAN      NOT NULL DEFAULT FALSE,
  officer_title         VARCHAR(255) NULL,
  other_text            VARCHAR(255) NULL,
  PRIMARY KEY (accession, owner_cik),
  KEY ix_filing_owner_owner (owner_cik),
  CONSTRAINT fk_fo_filing FOREIGN KEY (accession) REFERENCES filing (accession) ON DELETE CASCADE,
  CONSTRAINT fk_fo_owner FOREIGN KEY (owner_cik) REFERENCES reporting_owner (owner_cik)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

-- One row per line of Table I (non-derivative) or Table II (derivative) of a filing,
-- transactions and holdings alike. line_no = position within (table_kind, is_holding),
-- starting at 0, so re-loading the same filing produces the same keys.
CREATE TABLE IF NOT EXISTS transaction_line (
  accession                     CHAR(20) CHARACTER SET ascii COLLATE ascii_bin      NOT NULL,
  table_kind                    CHAR(1)       NOT NULL,   -- 'N' non-derivative (Table I), 'D' derivative (Table II)
  is_holding                    BOOLEAN       NOT NULL,   -- holding line (no transaction)
  line_no                       SMALLINT UNSIGNED NOT NULL,
  security_title                VARCHAR(255)  NULL,
  transaction_date              DATE          NULL,
  deemed_execution_date         DATE          NULL,
  transaction_code              CHAR(1)       NULL,       -- S, P, F, G, M, A, D, C, J, ... NULL for holdings
  transaction_form_type         VARCHAR(4)    NULL,
  equity_swap_involved          BOOLEAN       NULL,
  transaction_timeliness        CHAR(1)       NULL,       -- E early, L late, NULL on time
  shares                        DECIMAL(28,6) NULL,
  price_per_share_usd           DECIMAL(20,6) NULL,       -- NULL when only given in a footnote
  acquired_disposed             CHAR(1)       NULL,       -- A | D
  shares_owned_after            DECIMAL(28,6) NULL,
  value_owned_after_usd         DECIMAL(24,2) NULL,
  direct_indirect               CHAR(1)       NULL,       -- D | I
  nature_of_ownership           VARCHAR(255)  NULL,
  conversion_or_exercise_price_usd DECIMAL(20,6) NULL,    -- Table II only
  exercise_date                 DATE          NULL,
  expiration_date               DATE          NULL,
  underlying_security_title     VARCHAR(255)  NULL,
  underlying_shares             DECIMAL(28,6) NULL,
  PRIMARY KEY (accession, table_kind, is_holding, line_no),
  KEY ix_tl_code_date (transaction_code, transaction_date),
  CONSTRAINT fk_tl_filing FOREIGN KEY (accession) REFERENCES filing (accession) ON DELETE CASCADE,
  CONSTRAINT ck_tl_kind CHECK (table_kind IN ('N', 'D')),
  CONSTRAINT ck_tl_ad CHECK (acquired_disposed IS NULL OR acquired_disposed IN ('A', 'D')),
  CONSTRAINT ck_tl_di CHECK (direct_indirect IS NULL OR direct_indirect IN ('D', 'I')),
  CONSTRAINT ck_tl_holding_code CHECK (is_holding = FALSE OR transaction_code IS NULL),
  CONSTRAINT ck_tl_shares CHECK (shares IS NULL OR shares >= 0)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

-- One row per footnote of a filing (F1, F2, ...).
CREATE TABLE IF NOT EXISTS footnote (
  accession     CHAR(20) CHARACTER SET ascii COLLATE ascii_bin     NOT NULL,
  footnote_id   VARCHAR(10)  NOT NULL,
  footnote_text TEXT         NOT NULL,
  PRIMARY KEY (accession, footnote_id),
  CONSTRAINT fk_fn_filing FOREIGN KEY (accession) REFERENCES filing (accession) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

-- Which footnote a line (and which field of it) refers to. Kept as rows, not a
-- comma list, so the model stays in 1NF.
CREATE TABLE IF NOT EXISTS transaction_line_footnote (
  accession    CHAR(20) CHARACTER SET ascii COLLATE ascii_bin          NOT NULL,
  table_kind   CHAR(1)           NOT NULL,
  is_holding   BOOLEAN           NOT NULL,
  line_no      SMALLINT UNSIGNED NOT NULL,
  footnote_id  VARCHAR(10)       NOT NULL,
  field        VARCHAR(40)       NOT NULL DEFAULT 'line',   -- 'price_per_share_usd', ... or 'line'
  PRIMARY KEY (accession, table_kind, is_holding, line_no, footnote_id, field),
  CONSTRAINT fk_tlf_line FOREIGN KEY (accession, table_kind, is_holding, line_no)
    REFERENCES transaction_line (accession, table_kind, is_holding, line_no) ON DELETE CASCADE,
  CONSTRAINT fk_tlf_footnote FOREIGN KEY (accession, footnote_id)
    REFERENCES footnote (accession, footnote_id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

-- ------------------------------------------------------------------ securities and id map

-- One row per security identified by a CUSIP (stable attributes only).
CREATE TABLE IF NOT EXISTS security (
  cusip           CHAR(9) CHARACTER SET ascii COLLATE ascii_bin      NOT NULL,
  cusip6          CHAR(6) CHARACTER SET ascii COLLATE ascii_bin      NOT NULL,          -- issuer code
  category        VARCHAR(16)  NOT NULL,          -- common, adr, etf_fund, debt, preferred, warrant_right, unknown
  name_13f        VARCHAR(255) NULL,
  title_of_class  VARCHAR(255) NULL,
  composite_figi  CHAR(12) CHARACTER SET ascii COLLATE ascii_bin     NULL,
  updated_at      DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (cusip),
  KEY ix_security_cusip6 (cusip6),
  CONSTRAINT ck_security_cusip CHECK (cusip REGEXP '^[0-9A-Z]{9}$'),
  CONSTRAINT ck_security_cusip6 CHECK (cusip6 = LEFT(cusip, 6))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

-- One row per (security, quarter): which issuer and ticker the CUSIP mapped to that
-- quarter, and how (ingestion/id_map, CLO-49). Validity ranges come in P5-3 (CLO-50).
CREATE TABLE IF NOT EXISTS id_map (
  cusip         CHAR(9) CHARACTER SET ascii COLLATE ascii_bin      NOT NULL,
  quarter       CHAR(6) CHARACTER SET ascii COLLATE ascii_bin      NOT NULL,            -- '2026Q2'
  cik           CHAR(10) CHARACTER SET ascii COLLATE ascii_bin     NULL,                -- NULL = not mapped (kept for coverage)
  ticker        VARCHAR(20)  NULL,
  method        VARCHAR(16)  NULL,                -- pit_form4, sec_current, cusip6, exact_name, name_prefix
  name_sim      DECIMAL(4,3) NULL,
  needs_review  BOOLEAN      NOT NULL DEFAULT FALSE,
  holders_13f   INT UNSIGNED NULL,
  loaded_at_utc DATETIME(6)  NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
  PRIMARY KEY (cusip, quarter),
  KEY ix_id_map_cik (cik, quarter),
  KEY ix_id_map_ticker (ticker, quarter),
  CONSTRAINT fk_idmap_security FOREIGN KEY (cusip) REFERENCES security (cusip),
  CONSTRAINT fk_idmap_company FOREIGN KEY (cik) REFERENCES company (cik),
  CONSTRAINT ck_idmap_quarter CHECK (quarter REGEXP '^[0-9]{4}Q[1-4]$')
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

-- ------------------------------------------------------------------ views

-- Filings that no amendment replaces. Use this (not filing) for signals and counts, so
-- a transaction that was corrected by a 4/A is counted once.
CREATE OR REPLACE VIEW filing_current AS
SELECT f.*
FROM filing f
WHERE NOT EXISTS (SELECT 1 FROM filing a WHERE a.amends_accession = f.accession);

-- First / last public filing date per issuer, derived (not stored on company).
CREATE OR REPLACE VIEW company_filing_span AS
SELECT issuer_cik AS cik, MIN(filing_date) AS first_filing_date, MAX(filing_date) AS last_filing_date,
       COUNT(*) AS n_filings
FROM filing
GROUP BY issuer_cik;
