# Showcase queries

Seven queries from the repo that do the real work: the two signals, the return test, the Form 4
amendment chain, point-in-time joins for the app and the MCP server, and the STAGING -> MART
reconciliation. For each: the business question, where the SQL is, the SQL techniques, a sample of
its result, how the result was checked, and what it costs.

(中文说明：这份文档面向老师和 slides，用英文写；结果都是只读查询跑出来的，下面的"Results as of"写明时间点。)

**Results as of 2026-12-05, before the full-history re-run.** Every result below was produced by a
read-only run on the Snowflake account (role TRANSFORMER, secondary roles off, warehouse TEAM6_WH,
X-Small, Gen 2), 2026-12-05 between 12:15 and 12:30 PT, and every result table was run a second time, read-only,
between 12:35 and 12:45 PT with the same numbers. MART then held the check-in load: Form 4
lines of every loaded data set (3,800,464 rows in `FACT_INSIDER_TXN`), 13F holdings for 2025Q2 and
2025Q3 only (4,024,995 rows in `FACT_FUND_HOLDING`), id_map for 2025Q3 only, and signals for 2025Q3
under `signals.yaml` v3. The numbers will change after the re-run; the queries will not. Where a
query writes a table, only its SELECT was run (wrapped in a subquery instead of the temporary table)
and nothing was written.

**Updated after the data freeze (2026-12-06).** Two parts were brought up to the frozen data
(official 13F Gold run `20261206T191043Z`, `signals.yaml` v6, price snapshot 2026-12-06): query 6's
check count, now that 07 writes layer 8 for all 32 quarters, and query 7, the full backtest, which
is on `main` since PR #56 and has run. Queries 1-5 still show the 2026-12-05 results; query 1 reads
`MART.SIGNAL_COMPANY_QUARTER`, which still holds the check-in quarter 2025Q3 under config v3.
Every check after the freeze: [`docs/results/reconciliation.md`](results/reconciliation.md).

**Cost columns.** "Elapsed" and "bytes scanned" are `TOTAL_ELAPSED_TIME` and `BYTES_SCANNED` from
`INFORMATION_SCHEMA.QUERY_HISTORY` for that run. Partition counts are from `EXPLAIN USING TABULAR`.
`BYTES_SCANNED` is much larger than the TableScan bytes in the query profile (CLO-64 found about 13x
on the same query, [`docs/results/perf_clustering.md`](results/perf_clustering.md) section 7 item 4), so compare it only
between queries in this file.

| # | Question | File | Techniques | Elapsed | Bytes scanned |
|---|---|---|---|--:|--:|
| 1 | Which companies had insiders selling and funds buying in a quarter? | `snowflake/06_signal_quarter.sql:176-263` | as-of-event-date version filter, joint-filing dedupe, `PERCENT_RANK`, `PERCENTILE_CONT` written out, thresholds read from a VARIANT config | 0.1 s (reading the result table) | 0.2 MB |
| 2 | Did each 2x2 cell beat SPY over 30 / 90 / 180 trading days? | `snowflake/08_checkin_result.sql:26-109` | `LATERAL FLATTEN` over the config's windows, trading-day arithmetic, price look-back and truncation, as-of benchmark price, `MEDIAN` / `STDDEV` | 2.0 s | 20.7 MB |
| 3 | Which version of a Form 4 was current on a given day? | `snowflake/05_mart.sql:261-335` (MERGE: `:472`) | `FIRST_VALUE` / `LAG` / `LEAD` over amendment families, `COUNT_IF() OVER`, regex with negation for 10b5-1, SCD2 join on the public date, `MERGE` by natural key | 1.0 s | 669 MB |
| 4 | How many funds held the company each quarter? (app timeline) | `app/queries.py:337-393` | SCD2 point-in-time security mapping, `COUNT(DISTINCT)` across share classes, `LISTAGG DISTINCT`, event date from the trading calendar | 0.5 s | 150 MB |
| 5 | What did a company's insiders do, by transaction code? (MCP tool) | `mcp/signal_tools.py:203-212` | current-version filter, grouped totals; clustering experiment on its filter column | 0.4 s | 646 MB |
| 6 | Did the totals survive STAGING -> MART? | `snowflake/07_recon_checks.sql:161-250` (layer 8) | `FULL OUTER JOIN` of two aggregates, NULL side = DIFF, recomputing the 13F filing selection (`QUALIFY ROW_NUMBER`, `NOT EXISTS`), unit rule | 4.5 s | 4.0 GB |
| 7 | Full backtest, 31 quarters at once | `snowflake/11_backtest.sql` (on main since PR #56) | `ASOF JOIN ... MATCH_CONDITION`, prices by CUSIP across ticker renames, percentiles `PARTITION BY quarter` | 2 min 20 s (whole run of 11 -> 12, 2026-12-06) | 4.9 GB (sum over the run) |

---

## 1. Insider selling, fund buying and the 2x2 cell (06)

**Question.** For one quarter, which companies had at least 3 officers or directors selling on the
open market (not under a 10b5-1 plan), which had 13F holder growth above the 80th percentile, and so
which cell (A sell+buy, B sell only, C buy only, D neither) is each company in?

**Where.** `snowflake/06_signal_quarter.sql:176-263` (sections 3-4); parameters `:64-80`.

**Techniques.**
- As-of-event-date version filter (`:187-189`): a Form 4 line counts only if the version was the
  latest one on the event date, `filing_date <= event_date AND root_filing_date <= event_date AND
  (superseded_filing_date IS NULL OR superseded_filing_date > event_date)`, so a 4/A filed later
  cannot move the signal back in time (spec 3.1, D4).
- Joint filings count once: the filing is attributed to its qualifying owner with the smallest CIK
  (`MIN(b.owner_cik)` over `BRIDGE_FILING_OWNER`, `:186-194`).
- `ROW_NUMBER() OVER (PARTITION BY issuer_cik ORDER BY first_filing_date, person_cik)` dates the
  3rd seller (`:196-206`).
- `PERCENTILE_CONT` needs a constant, but the percentile comes from the config table, so the 80th
  percentile is computed by its own definition (sort, position 1 + p(n-1), interpolate; `:233-245`).
  `PERCENT_RANK() OVER (...)` gives each company's percentile (`:255`).
- Every threshold is read from `OPS.SIGNAL_CONFIG` (`config/signals.yaml` as VARIANT), e.g.
  `ARRAY_CONTAINS(t.transaction_code::VARIANT, p.c:insider_selling:transaction_codes)`.

**Result** (read from `MART.SIGNAL_COMPANY_QUARTER`, quarter 2025Q3, config version 3, event date
2025-11-14): 5,885 candidates, 3,709 in the universe.

| cell | companies | holder growth min | holder growth max | insider sellers min-max |
|---|--:|--:|--:|--:|
| sell_buy (A) | 101 | +10.13% | +264.7% | 3-12 |
| sell_nobuy (B) | 324 | -18.75% | +9.84% | 3-12 |
| nosell_buy (C) | 641 | +9.90% | +2,530.8% | 0-2 |
| nosell_nobuy (D) | 2,643 | -96.6% | +9.88% | 0-2 |

Top of cell A by holder growth: SBET (3 sellers, holders 34 -> 124), AIRO (3, 27 -> 60), DVLT (3,
24 -> 45), KRMN (5, 136 -> 229), IDR (5, 72 -> 120).

**Checked.**
- The cells follow the rules: every sell cell has 3 or more sellers and every nosell cell 2 or
  fewer (`min_distinct_people = 3` in config version 3); the largest growth in a nobuy cell
  (+9.884%) is below the smallest in a buy cell (+9.901%), so one cutoff splits them.
- The four counts (101 / 324 / 641 / 2,643) and the 9.89% cutoff are the ones recorded for 2025Q3
  in `docs/signal_spec.md:60` (CLO-119).
- Exclusions: no_form345_4q 886, not_common 434, adr 347, prev_holders_lt_10 288, no_entry_price 221
  (sum 2,176 = 5,885 - 3,709).

**Cost.** Reading the result table: 0.1 s, 0.2 MB. The heavy part of 06 is its `lines` CTE on
`FACT_INSIDER_TXN`; CLO-64 timed it (PR #78, `docs/results/perf_clustering.md` section 1): 11 of 12
partitions, 10.6 MB read, 59 ms execution on X-Small. Sorting the table by `quarter` cut that to 1 of
8 partitions and 3.8 MB, with no real change in time at this size.

## 2. Excess return over SPY by cell (08)

**Question.** Buying at the close of the first trading day after the event date, how did each
cell's stocks do against SPY over 30, 90 and 180 trading days?

**Where.** `snowflake/08_checkin_result.sql:26-109` (CTE `CR_ROWS`, then statement 2).

**Techniques.**
- The windows come from the config array: `LATERAL FLATTEN(input => cfg.config:returns:windows_trading_days)`.
- N trading days later = `DIM_DATE.trading_day_seq + N`, not calendar days.
- No price on the exit day: the latest close within `exit_price_lookback_days` trading days before it
  (`MAX(IFF(px.trading_day_seq >= s.exit_seq - lb.n, px.date, NULL))`); still none: truncate at the
  last close and flag it (`is_truncated`).
- SPY is priced on the stock's effective exit day, or the latest day before it.
- Prices go through `DIM_SECURITY.price_ticker` valid on the entry date (SCD2).

**Result** (statement 2 run read-only, with `CR_ROWS` inlined as a subquery; entry 2025-11-17):

| cell | n | 30d median (mean) | 90d median (mean) | 180d median (mean) | 180d truncated |
|---|--:|--:|--:|--:|--:|
| A sell_buy | 101 | +1.3% (+1.0%) | -0.6% (+6.1%) | -3.0% (+12.7%) | 4.0% |
| B sell_nobuy | 324 | +2.4% (+3.9%) | +1.1% (+2.9%) | +1.7% (+11.0%) | 4.3% |
| C nosell_buy | 641 | -0.9% (+0.6%) | -2.3% (+1.2%) | -13.4% (-3.5%) | 6.7% |
| D nosell_nobuy | 2,643 | +1.4% (+2.6%) | +6.0% (+8.4%) | +0.6% (+9.4%) | 5.6% |

12 rows in all (4 cells x 3 windows).

**Checked.**
- n per cell equals query 1's counts, and `n_missing = 0` in every row (every company has an entry
  price, which the universe requires).
- **Not the same as the committed check-in result.** `docs/results/checkin_2025q3_summary.md`
  (2026-11-15, CLO-71) has n = 105 / 311 / 589 / 2,480 and, for A, 30d +1.6% (+1.5%). That file was
  made before the 11/26 reload; the table above is today's MART. The sign pattern (C weakest at 180d,
  A's median below its mean) is the same. Which one the slides use is open.

**Cost.** 2.0 s elapsed (1.0 s compile, 1.0 s execution), 20.7 MB scanned: `FACT_DAILY_PRICE` is
1.7 M rows, 18.9 MB.

## 3. The Form 4 amendment chain (05, `fact_insider_txn`)

**Question.** A Form 4/A corrects an earlier filing. For any line, which filing is the original,
which one it amends, and until when it was the current version?

**Where.** `snowflake/05_mart.sql:261-335` (section 4), applied by `MERGE` at `:472-479`.

**Techniques.**
- A family = issuer + form + the exact set of reporting owners + the original's public date
  (`LISTAGG(owner_cik) WITHIN GROUP (ORDER BY owner_cik)` builds the owner set).
- `COUNT_IF(NOT is_amend) OVER (PARTITION BY family)` keeps only families with at most one
  original; then `FIRST_VALUE` (root), `LAG` (the version amended), `LEAD` (when it was superseded)
  over `PARTITION BY family ORDER BY is_amend, public_date, accession`.
- 10b5-1 from the checkbox, else from footnotes / remarks by regex, with a negation guard
  (`(^|[^a-z])not[^a-z][^.]{0,60}10b5\s*-\s*1`).
- `company_sk` by SCD2 point-in-time join on the public date
  (`p.public_date >= c.valid_from AND p.public_date < c.valid_to`).
- Deterministic `MD5` surrogate key, and a `MERGE ... WHEN MATCHED AND HASH(t.*) <> HASH(s.*)`
  so a re-run rewrites only changed rows.

**Result** (read-only on `MART.FACT_INSIDER_TXN`, quarter 2025Q3): 72,878 lines, 31,458 filings,
31,161 chains; 536 lines of 4/As linked to an earlier version, 88 lines of 4/As whose original is not
in the data, 711 lines superseded by a later version. One chain with three versions:

| accession | form | public date | amends | current | superseded on |
|---|---|---|---|---|---|
| 0001103016-25-000004 | 4 | 2025-08-07 | | no | 2025-08-07 |
| 0001550913-25-000113 | 4/A | 2025-08-07 | 0001103016-25-000004 | no | 2025-08-11 |
| 0001550913-25-000114 | 4/A | 2025-08-11 | 0001550913-25-000113 | yes | |

**Checked** (whole table, read-only).
- 0 roots that point to a parent; 0 lines whose `is_current_version` disagrees with
  `superseded_filing_date IS NULL`.
- 91 amendments whose parent is not a line of the same chain in the fact table. All 91 parents are
  in `STAGING.FILING` and none is in `FACT_INSIDER_TXN` at all, so these parents have no transaction
  line in the fact (it keeps transactions only, not holding lines). Not checked filing by filing.
- 2 lines are superseded before their own public date (an original filed after its amendment).
  Not investigated.
- The key, not-null, foreign-key and SCD2 tests on this table are in `snowflake/15_data_tests.sql`
  (CLO-69).

**Cost.** The check query above: 1.0 s, 669 MB scanned. CLO-64 measured the table: 12
micro-partitions, 180.8 MB, no clustering key (PR #78, section 2).

## 4. Fund holders over time, point in time (app timeline)

**Question.** For one company, how many distinct 13F filers held its common stock at each quarter
end, and when did that become public?

**Where.** `app/queries.py:361-393` (`holders_sql`) with `_eligible_securities` at `:337-353`.
Used by the company timeline page (CLO-82).

**Techniques.**
- Point-in-time mapping: `FACT_FUND_HOLDING.security_sk` is the `DIM_SECURITY` (SCD2) version valid
  at the quarter end, set when 05 builds the fact (`snowflake/05_mart.sql:414`), so a CUSIP is tied
  to the company that id_map gave it in that quarter, not today.
- All the company's eligible common share classes together, one count per fund:
  `COUNT(DISTINCT h.fund_cik)` (D10 v4 rule A); `LISTAGG(DISTINCT h.cusip, ', ')` shows which
  CUSIPs were counted. From `signals.yaml` v5 (`fund_buying.require_positive_shares`, CLO-119) only
  rows with `shares > 0` count (`_positive_shares`, `:356-358`); the result below was run before the
  app had this filter.
- Public date = first trading day on or after quarter end + 45 days (`MIN(d.date)` over
  `DIM_DATE.is_trading_day`).

**Result** (Apple, CIK 0000320193, rules from `config/signals.yaml`):

| quarter | period end | public date | funds | CUSIPs |
|---|---|---|--:|---|
| 2025Q3 | 2025-09-30 | 2025-11-14 | 5,320 | 037833100, 037833900, 037833950 |

1 row. 2025Q2 has no row: `DIM_SECURITY` was built from the 2025Q3 id_map only, so 2025Q2 holdings
have no `security_sk` yet (05's header lists this simplification). The 32-quarter id_map (CLO-120)
fills it after the re-run.

**Checked.**
- `holder_count_sql` (`app/queries.py:396-404`), a separate count the page compares against, gives
  5,320 for 2025Q3 (and 0 for 2025Q2).
- By CUSIP: 037833100 (COM) 5,320 funds; 037833900 (title CALL) 2; 037833950 (title PUT) 2. The two
  option-like CUSIPs are category `unknown` and pass the eligibility regex, which does not list
  CALL or PUT; here the same funds also hold the common, so the distinct count does not change.

**Cost.** 0.5 s, 150 MB scanned. `FACT_FUND_HOLDING` is already in quarter order (clustering depth
1.0 on `quarter`, PR #78 section 3); CLO-64 names this query as the next one to time once 13F holds
all 32 quarters.

## 5. A company's insider activity by transaction code (MCP server)

**Question.** Asked "what have Amazon's insiders been doing?", the MCP tool `company_timeline`
first summarizes the company's Table I lines by transaction code.

**Where.** `mcp/signal_tools.py:203-212` (`txn_summary_sql`), bound with `cik`.

**Techniques.** Current-version filter (`is_current_version`, what is known now), grouped totals
(`COUNT(DISTINCT accession)`, `SUM(value_usd)`, first and last dates). The interesting part is the
performance work on its filter column, below.

**Result** (Amazon, CIK 0001018724): 7 rows.

| code | A/D | lines | filings | shares | value (USD) | first | last |
|---|---|--:|--:|--:|--:|---|---|
| S | D | 3,014 | 482 | 112,593,123 | 45,319,595,746 | 2017-02-15 | 2025-12-01 |
| M | A | 514 | 307 | 2,347,423 | 0 | 2017-02-15 | 2025-11-21 |
| G | D | 164 | 119 | 15,971,526 | 0 | 2017-02-15 | 2025-11-14 |
| P | A | 100 | 8 | 501 | 1,151,072 | 2019-10-04 | 2023-05-25 |
| G | A | 23 | 18 | 123,975 | 0 | 2017-05-02 | 2021-10-15 |

(plus J/A and S/A, 1 line each).

**Checked.** The 7 rows add up to 3,817 lines, the same 7 rows and 3,817 lines CLO-64 got from this
query on 12/2 (PR #78, section 4), so nothing moved in between.

**Cost.** Today: 0.4 s, 646 MB scanned; `EXPLAIN` shows 11 of 12 partitions (178 MB) assigned,
because the table is not sorted by `issuer_cik`. CLO-64's experiment (PR #78, read-only, on
TEMPORARY sorted copies): the same query on a copy sorted by `issuer_cik` scans **1 of 8
partitions, 2.0 MB instead of 54.3 MB (-96%)**, execution median 65 ms -> 25 ms; elapsed did not
change (0.1-0.2 s, mostly compile time). The recommended key is `issuer_cik`; automatic clustering
was left off (it costs credits continuously and nobody waits at this size). Frank decides; nothing
was changed on the table.

## 6. Reconciliation: STAGING -> MART totals (07, layer 8)

**Question.** Row counts can match while numbers are lost or doubled (a dimension join that fans
out, a lost price, a wrong unit). Do the totals survive the load into MART?

**Where.** `snowflake/07_recon_checks.sql:161-250` (view `OPS.RECON_MART_TOTALS`), turned into
checks at `:327-330`; offline test `snowflake/tests/test_recon_totals.py`.

**Techniques.**
- Form 4: `SUM(shares)` per quarter x transaction code on both sides, the quarter computed the way
  05 computes it, a missing date or code as `'(none)'` so the join key is never NULL.
- 13F: the INFOTABLE lines the fact is built from are recomputed from STAGING with 05's own CTEs
  (filed by the event date; latest RESTATEMENT, else latest original, via `QUALIFY ROW_NUMBER()`;
  NEW HOLDINGS amendments added; orphan NEW HOLDINGS as base via `NOT EXISTS`; `SH` only, no
  options; $1,000s before 2023-01-03). The test fails if the copy drifts from 05.
- `FULL OUTER JOIN` of the two aggregates: a quarter or code on one side only has NULL on the other
  and becomes DIFF; `EQUAL_NULL` lists the differences.

**Result** (the view's SELECT run read-only; the view is not created on the account yet): **1,109
checks, all MATCH**: 1,103 Form 4 quarter x code pairs, and rows / shares / value for each of the two
13F quarters.

**After the freeze.** 07 now writes this layer into `OPS.RECON_CHECK` for all 32 13F quarters: batch
`2026-12-06 23:44:23.744` has **1,212 layer-8 checks, all MATCH** (1,116 Form 4 quarter x code pairs,
and rows / shares / value for each of 32 13F quarters). The 2025Q3 rows in the table below are the
same numbers in that batch ([`docs/results/reconciliation.md`](results/reconciliation.md) section 2).

| table | quarter | measure | STAGING | MART | result |
|---|---|---|--:|--:|---|
| FACT_FUND_HOLDING | 2025Q3 | rows | 2,818,264 | 2,818,264 | MATCH |
| FACT_FUND_HOLDING | 2025Q3 | SUM(shares) | 683,637,115,732 | 683,637,115,732 | MATCH |
| FACT_FUND_HOLDING | 2025Q3 | SUM(value_usd) | 58,917,574,290,376 | 58,917,574,290,376 | MATCH |
| FACT_INSIDER_TXN | 2025Q3 | SUM(shares), code S | 2,132,130,018.64 | 2,132,130,018.64 | MATCH |
| FACT_INSIDER_TXN | 2025Q3 | SUM(shares), code P | 4,748,296,802.75 | 4,748,296,802.75 | MATCH |

**Checked.**
- The MART side agrees with an independent read of the fact (`SUM(n_infotable_rows)` = 2,791,670
  for 2025Q2 and 2,818,264 for 2025Q3, queried directly earlier the same day).
- 2025Q2 matches too: 2,791,670 rows, 703,035,810,350 shares, $53,486,652,299,104 on both sides.
- The Form 4 keys include whatever the filings say: transaction dates from 0022-10-12 to
  2047-06-07, so 23 lines sit in quarters such as `25Q3` (year 25, as filed), and 4 lines with no
  transaction code are compared under `'(none)'`. No line lacks a date. Both sides have the same
  1,103 keys, so the FULL OUTER JOIN found no quarter or code on one side only.
- A MATCH on value means the load kept the amounts, not that they are right: some filings report
  INFOTABLE in the other unit (CLO-118, decided 12/4 to document, not fix). 0-share rows are kept on
  both sides (CLO-119).
- The other layers (SEC file -> RAW -> STAGING row counts, NYSE calendar vs SPY, 13F summary page vs
  INFOTABLE) are in the same file; the batch on the account at the time (2026-12-02 07:50 UTC) had
  197 / 197, 415 / 422, 5 / 6 and 0 / 1 MATCH for layers 1-4 (the last one is the known missing
  price day 2025-04-14). The 7 DIFFs of layer 2 were the `cloudsql/live` tables, which had no
  STAGING table mapped yet (`-> (none)`); the DIFF of layer 3 was `DIM_FUND` (10,125 funds) against
  the distinct filer CIKs of `STAGING.FORM13F_SUBMISSION` (16,517).
- After the freeze (batch `2026-12-06 23:44:23.744`, 2,031 checks, 1,976 MATCH) layers 1-4 are
  251 / 251, 507 / 507, 6 / 6 and 0 / 1 MATCH: the layer-2 and layer-3 DIFFs above are gone (the 7
  `cloudsql/live` tables and `DIM_FUND`, now 16,517 = 16,517, all MATCH), and the one DIFF left is
  still 2025-04-14 ([`docs/results/reconciliation.md`](results/reconciliation.md) section 2).

**Cost.** 4.5 s elapsed, 4.0 GB scanned. This is the heaviest query here: `EXPLAIN` shows a full
scan of `STAGING.FORM13F_INFOTABLE` (96 of 96 partitions, 2.7 GB, 124 M rows), because the filings
used are found by a join on accession number, which no partition order helps. It runs once per load,
so it was left as is.

## 7. The full backtest (11, on main since PR #56)

**Question.** Query 1 and 2 for every quarter 2018Q1-2025Q3 at once, with fund holders from the
Databricks Gold tables and prices by CUSIP.

**Where.** `snowflake/11_backtest.sql` and `snowflake/12_backtest_report.sql` (CLO-72, merged in
PR #56 on 2026-12-06); `analysis/backtest_check.py` recomputes the cells outside Snowflake.

**Techniques.**
- `ASOF JOIN BT_BENCH b MATCH_CONDITION (e.eff_exit_date >= b.date)`: the benchmark's latest close
  on or before each stock's exit day, without a correlated subquery (11, line 782).
- Prices by CUSIP, not ticker: on each day, the ticker `DIM_SECURITY` gives the CUSIP that day, else
  another ticker of the same CUSIP in the window (FB -> META is one security), picked with
  `QUALIFY ROW_NUMBER() OVER (PARTITION BY quarter, cusip, date ORDER BY (date in version) DESC, ...)`
  (lines 704-712). Across a ticker change the return is chain-linked day by day, with the change day
  counted as 0 (a running `EXP(SUM(LN(...)))` window, lines 738-747).
- The 80th percentile and `PERCENT_RANK` per quarter (`PARTITION BY quarter`), the 2x2 for all 31
  quarters in one pass.

**Result.** Ran on 2026-12-06 21:05-21:08 UTC on the official Gold (`20261206T191043Z`) with
`signals.yaml` v6 (CLO-72): `MART.BACKTEST_EVENT` 171,831 rows (112,475 company-quarters in the
universe, 31 quarters), `MART.EVENT_RETURN` 337,425 rows (112,475 x 3 windows). Cells over all 31
quarters and, for 2025Q3, the quarter the other queries use:

| Cell | All 31 quarters | 2025Q3 | Mean excess return, 180 days (all quarters) |
|---|--:|--:|--:|
| A sell_buy | 3,134 | 98 | -2.41% |
| B sell_nobuy | 9,917 | 331 | -1.91% |
| C nosell_buy | 19,298 | 641 | -3.81% |
| D nosell_nobuy | 80,126 | 2,630 | -2.21% |

2025Q3 has 3,700 companies in the universe and a fund-buying cutoff (80th percentile of holder
growth) of 11.94%. These are not the check-in counts of query 1: 11 reads holders from Gold, picks
the price security by D10 rule B and requires an entry price.

**Checked.** `analysis/backtest_check.py` on CSV exports of both tables recomputes every quarter's
cutoff and every row's cell from the row itself: 0 of 171,831 rows disagree, and its cell x window
table equals the report of 12 ([`docs/results/reconciliation.md`](results/reconciliation.md)
section 7). The significance of the differences is in
[`docs/results/backtest_significance.md`](results/backtest_significance.md) (CLO-73).

**Cost.** 2 min 20 s from the first to the last statement of 11 -> 12 on X-Small: 137 statements,
75.8 s of query time, 4.9 GB scanned in total (`INFORMATION_SCHEMA.QUERY_HISTORY`). The slowest
statement builds the price series `BT_SERIES` (14.6 s, 19.8 M rows;
[`docs/results/pipeline_runs.md`](results/pipeline_runs.md) section 3).

---

## How to re-run these

Read-only, with any connection whose role reads MART (the AGENT role reads `SIGNAL_EVENT_V` and the
MART tables the app uses):

- Query 1: `SELECT ... FROM INSIDERS.MART.SIGNAL_COMPANY_QUARTER WHERE quarter = '2025Q3'` (the
  report at the end of 06 prints the same counts when 06 runs).
- Query 2: `snow sql -c <connection_name> -f snowflake/08_checkin_result.sql -D "QUARTER=2025Q3"`
  (creates only a TEMPORARY table).
- Queries 4 and 5: the SQL the functions return, e.g.
  `python -c "from app import queries as q; r = q.TimelineRules.from_config(q.load_signal_config()); print(q.holders_sql('0000320193', r))"`.
- Query 6: part of `snowflake/07_recon_checks.sql` (TRANSFORMER; it writes `OPS.RECON_CHECK`), or
  `SELECT * FROM INSIDERS.OPS.RECON_MART_TOTALS WHERE NOT EQUAL_NULL(source_value, mart_value)`
  once 07 has run.
- Query 7: the tables are rebuilt only by `scripts/run_snowflake.sh snowflake/11_backtest.sql`
  (TRANSFORMER; it rebuilds `MART.BACKTEST_EVENT` and `MART.EVENT_RETURN`). Read-only:
  `snow sql -c <connection_name> -f snowflake/12_backtest_report.sql` (session temporary tables
  only), or `SELECT cell, COUNT(*) FROM INSIDERS.MART.BACKTEST_EVENT WHERE in_universe AND quarter = '2025Q3' GROUP BY 1`.
