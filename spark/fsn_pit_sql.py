"""CLO-55 · P6-5: FSN (Financial Statement and Notes) -> point-in-time fundamentals.

Plain SQL strings, no Spark import, so the same statements run on Databricks (spark/10_fsn_pit.py) and in the
local test (spark/tests/test_fsn_pit_sql.py, sqlite3 on the real 2009q4 + 2010q4 files). Keep them portable:
only CAST, CASE, window functions, no date functions (dates stay yyyymmdd strings here; the notebook adds DATE
columns afterwards).

Tables (one row = one value as one filing reported it; every version is kept, CLO-21):
  bronze_fsn_sub / bronze_fsn_num   the TSVs as strings, + src_quarter (the FSN folder, e.g. 2009q4, 2026m10)
  silver_fsn_value                  num joined to sub, only the company's own face value: no dimensions
                                    (dimh = 0x00000000), first iprx, no co-registrant
  gold_fundamental_pit              silver, only the tags in GOLD_TAGS and USD, with version_no / n_versions /
                                    is_first_report per (cik, tag, ddate, qtrs). MART.fact_fundamental_pit
                                    (docs/data_model.md), key (cik, tag, ddate, qtrs, adsh)

Point-in-time use (spec section 7): keep filed_date <= event date, then take is_first_report for "what was
first reported", or the latest version_no still <= event date for "what was known then".
"""

# spec section 7 [D6] tags, plus the two the CLO-55 / reconciliation checks use (Apple FY2009 Liabilities)
GOLD_TAGS = [
    "NetIncomeLoss", "ProfitLoss",
    "StockholdersEquity", "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest",
    "NetCashProvidedByUsedInOperatingActivities", "NetCashProvidedByUsedInOperatingActivitiesContinuingOperations",
    "Liabilities", "Assets",
]

SUB_COLS = ["adsh", "cik", "name", "sic", "fye", "form", "period", "fy", "fp", "filed", "accepted", "prevrpt"]
NUM_COLS = ["adsh", "tag", "version", "ddate", "qtrs", "uom", "dimh", "iprx", "value", "coreg"]

SILVER_SQL = """
SELECT
    CAST(s.cik AS BIGINT)           AS cik,
    s.name                          AS company_name,
    n.tag                           AS tag,
    n.version                       AS taxonomy_version,
    n.ddate                         AS ddate,
    CAST(n.qtrs AS INT)             AS qtrs,
    n.uom                           AS uom,
    CAST(n.value AS DOUBLE)         AS value,
    n.adsh                          AS adsh,
    s.form                          AS form,
    s.fy                            AS fy,
    s.fp                            AS fp,
    s.period                        AS period,
    s.filed                         AS filed,
    s.accepted                      AS accepted,
    n.src_quarter                   AS src_quarter
FROM bronze_fsn_num n
JOIN bronze_fsn_sub s ON s.adsh = n.adsh AND s.src_quarter = n.src_quarter
WHERE n.dimh = '0x00000000'
  AND n.iprx = '0'
  AND n.coreg IS NULL
  AND n.value IS NOT NULL
"""


def gold_sql(tags=GOLD_TAGS) -> str:
    in_list = ", ".join(f"'{t}'" for t in tags)
    return f"""
SELECT
    cik, company_name, tag, ddate, qtrs, adsh,
    value                                   AS value_usd,
    form, fy, fp, period, filed, accepted, src_quarter, taxonomy_version,
    ROW_NUMBER() OVER w                     AS version_no,
    COUNT(*) OVER (PARTITION BY cik, tag, ddate, qtrs) AS n_versions,
    CASE WHEN ROW_NUMBER() OVER w = 1 THEN 1 ELSE 0 END AS is_first_report
FROM silver_fsn_value
WHERE uom = 'USD' AND tag IN ({in_list})
WINDOW w AS (PARTITION BY cik, tag, ddate, qtrs ORDER BY filed, accepted, adsh)
"""


# CLO-55 done criterion: Apple (CIK 320193) FY2009 total liabilities, both versions
APPLE_CHECK_SQL = """
SELECT adsh, filed, value_usd, version_no, n_versions, is_first_report
FROM gold_fundamental_pit
WHERE cik = 320193 AND tag = 'Liabilities' AND ddate = '20090930' AND qtrs = 0
ORDER BY version_no
"""
APPLE_EXPECTED = [("20091027", 26_019_000_000.0), ("20101027", 15_861_000_000.0)]
