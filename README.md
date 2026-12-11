# Insiders Sell, Funds Buy: Who Is Right?

ADSP 31011 Cloud Native Data Engineering — Final Project, Team 6
Frank Guo · Jonathan Weng · Tianrun Liao · Xinran Liu

**When a company's own executives are selling its stock while big investment funds are buying it, one side is wrong — which one?**
Insiders know the company best; funds have the biggest research teams. For an analyst at a small investment firm, or an individual investor, deciding whether to buy, hold or trim a stock, this conflict comes up every quarter and has no tested answer: insider trades arrive as hundreds of separate SEC filings a day, most of them routine, and fund holdings arrive once a quarter, 45 days late, as millions of rows.
We join the two for every stock that at least 10 funds hold, over 31 quarters (2018Q1–2025Q3), and measure how each stock did against the S&P 500 (SPY) afterwards.
The answer becomes a rule an investor can act on: if insiders are usually right, a screener should warn as soon as their filings arrive; if funds are, investors can stop reacting to every headline about a CEO selling.

A real case: on 2026-08-03 Jeff Bezos sold $346.7M of Amazon stock (two Form 4 lines, [`docs/eda/form4/form4_eda.md`](docs/eda/form4/form4_eda.md)). Sales like this must be reported within two business days; whether funds were buying the same stock only shows up 45 days after the quarter ends.

## How we answer it

Every stock-quarter lands in one of four cells, and we compare the returns that follow ([`docs/signal_spec.md`](docs/signal_spec.md), thresholds in [`config/signals.yaml`](config/signals.yaml)):

|  | **Funds buying** (holder count grows faster than 80% of stocks) | **Funds not buying** |
|---|---|---|
| **Insiders selling** (≥ 3 officers or directors sell on the open market, 10b5-1 plans excluded) | **A — the disagreement we study** | B |
| **Insiders not selling** | C | D |

- Event date = quarter end + 45 days, the day both sides are public; only filings made by then count (no look-ahead).
- Return = excess return over SPY 30, 90 and 180 trading days after the event date.
- Reading: if cell A does worse than C, the insiders were right; if A does as well as C, the funds were.

## Findings

**Answer.** When insiders sell and funds buy, the funds were not wrong: cell A did no worse than its comparison group C (A − C +1.40 pp at 180 days, p = 0.45). The gap is not significant in the main test. It holds at the pre-set threshold of 3 insiders (and at 1–2); at 4+ insiders A − C turns negative, also not significant, and at 30 days the gap is near zero (details under "Reading" below).

The full backtest ran on the frozen data on 2026-12-06 (`config/signals.yaml` v6, official 13F Gold run `20261206T191043Z`, price snapshot 2026-12-06): 112,475 company-quarters over 31 quarters (2018Q1–2025Q3), every one of them recomputed from its own row by `analysis/backtest_check.py` with 0 disagreeing (CLO-72, [`docs/results/reconciliation.md`](docs/results/reconciliation.md) section 7).

Mean excess return over SPY, every quarter, truncated events included:

| Cell | Company-quarters | 30 days | 90 days | 180 days |
|---|--:|--:|--:|--:|
| A — insiders sell, funds buy | 3,134 | −0.93% | −1.85% | −2.41% |
| B — insiders sell only | 9,917 | −0.79% | −2.12% | −1.91% |
| C — funds buy only | 19,298 | −0.72% | −2.88% | −3.81% |
| D — neither | 80,126 | −0.65% | −2.17% | −2.21% |
| **A − C** | | −0.21% | +1.03% | +1.40% |

![Mean excess return over SPY by cell and window, with 95% confidence intervals](docs/results/backtest_findings.png)

The same twelve means as the table, with the 95% confidence interval of each mean (standard errors clustered by signal quarter, the main test below) and A − C above each window. The chart counts only company-quarters with a return, so B, C and D are a few below the table (9,915, 19,292, 80,113: the rest have no price after the entry day). Redraw it from the committed results, no warehouse needed: `python analysis/backtest_chart.py docs/results/backtest_significance_main.csv --out docs/results/backtest_findings.png`.

- **Main test** (mean of simple excess returns, standard errors clustered by signal quarter, t with 30 degrees of freedom; a quarter block bootstrap as a supplement; CLO-73): no comparison is significant at any window. A − C over 180 days is +1.40%, 95% CI −2.34% to +5.14%, p 0.45 (bootstrap p 0.55). A − B and (A − B) − (C − D) are not significant either (p ≥ 0.31).
- **Robustness**: the significance depends on how the extreme returns are handled. With excess returns winsorized at 1% / 99%, A − C is +1.96% at 90 days (p 0.003) and +3.49% at 180 days (p 0.004); log excess returns are significant at 90 and 180 days too (they measure a different quantity, so their size is not comparable with the simple mean). Changing the thresholds (2 or 4 insiders, the 70th or 90th percentile) gives no significant result. Adding a −100% delisting return to the events whose prices stop early makes A − C larger, not smaller: +2.42% at 90 days (p 0.007) and +3.51% at 180 days (p 0.071).
- **Insider threshold sweep (exploratory)**: 180-day A − C with a threshold of 1, 2, 3, 4, 5 and 6 insiders is +1.73%, +2.03%, +1.40%, −0.72%, −1.93% and −3.27%, with cell A at 7,975, 4,797, 3,134, 2,053, 1,341 and 817 company-quarters; no threshold gives a significant A − C in any window (the smallest p is about 0.11, at 1 insider and 90 days). Besides the main 3, only 2 and 4 insiders were set in advance ([`docs/signal_spec.md`](docs/signal_spec.md) section 8); 1, 5 and 6 were added after we had seen the results, so this sweep describes the data and is not a test. File: [`docs/results/backtest_significance_insider_sweep.csv`](docs/results/backtest_significance_insider_sweep.csv).
- **Reading**: At 90 and 180 days, with the pre-set threshold (3 insiders) and the 1–2 insider thresholds, stocks funds were buying did no worse when insiders sold. At 4+ insiders the A − C gap turns negative and grows with the threshold, but no gap is significant and cell A shrinks (2,053 → 817). At 30 days the gap is near zero. Under the main test no difference is significant.

Every number, both tests, the main result and the eleven robustness variants: [`docs/results/backtest_significance.md`](docs/results/backtest_significance.md). What these results do not cover: [Known limitations](#known-limitations).
A first one-quarter look (2025Q3 only, made for the check-in, not a conclusion) is in [`docs/results/checkin_2025q3_summary.md`](docs/results/checkin_2025q3_summary.md).

## Architecture

![Architecture](docs/architecture/architecture_v3_2.png)

This is v3.2, drawn from the state on 2026-12-06 after the data freeze ([SVG](docs/architecture/architecture_v3_2.svg); the box and line colors give each component's status on that day, and match the table below). The sync and the app run on Cloud Run (the sync by hand, with no schedule); 13F Gold is the official run from `main` (RUN_ID `20261206T191043Z`, 2026-12-06), and the full backtest ran on it in Snowflake (line 13; the code is on `main` since PR #56). The earlier versions are kept: v3.1 (2026-12-06 morning) as [`architecture_v3_1.png`](docs/architecture/architecture_v3_1.png), v3 (2026-12-05) as [`architecture_v3.png`](docs/architecture/architecture_v3.png), v2 (2026-11-21) as [`architecture_v2.png`](docs/architecture/architecture_v2.png).
Each numbered line on the diagram (what flows, format, batch or live, which program) is explained in [`docs/architecture/README.md`](docs/architecture/README.md).

```
SEC EDGAR bulk files ─► Cloud Storage raw/, staged/ ─┬─────────────────────────────────────────────► Snowflake RAW
                                                     ├─► Databricks: 13F Bronze → Silver → Gold ─► GCS gold/ ─► Snowflake RAW
                                                     └─► Cloud Run Job: Form 4 history ─┐
SEC live Form 4 feed ─► Cloud Run Job, every 5 min ─────────────────────────────────────┴─► Cloud SQL ops ─► sync ─► Snowflake RAW
Snowflake Marketplace daily prices (share) ───────────────────────────────────────────────────────────────────────► Snowflake RAW

Snowflake RAW → STAGING → MART (star schema, SCD2, signals, reconciliation) ─► Streamlit app, Claude over MCP
```

### What runs where (as of 2026-12-06)

| Step | Runs on | Status |
|---|---|---|
| SEC bulk files → Cloud Storage `raw/` | `ingestion/sec_download.py`, `sec_stage.py` (Python CLIs, run from a team member's machine, writing straight to GCS) | Done for all sources (CLO-33 to CLO-37, CLO-111). The daily companyfacts / ticker snapshot is a launchd job on one laptop (CLO-36); moving it to Cloud Run (CLO-38) is not done |
| Live Form 4 feed → Cloud SQL | Cloud Run Job `form4-poll`, started by Cloud Scheduler every 5 minutes ([`deploy/poller/`](deploy/poller/README.md)) | Ran on 2026-12-01 for about 5 h 20 min (21:50–03:10 UTC): 65 runs, all succeeded; from SEC acceptance to the row in Cloud SQL, median 177.6 s, p95 384.4 s (221 live filings). Switched on again from 2026-12-08 23:57 to 2026-12-10 02:11 UTC for the demo recording (not measured); paused since; the schedule is kept (CLO-43, CLO-47) |
| Form 4 history → Cloud SQL | Cloud Run Job `form4-load-dataset`, 7 parallel tasks | Done: 2017Q1–2025Q4 (36 quarters), 1,812,771 filings; SEC file vs Cloud SQL vs Snowflake checks 648 / 648 MATCH (CLO-114, CLO-68); the three-way check (not the load) was re-run on 2026-12-06 after the data freeze, again 648 / 648 ([`docs/results/reconciliation.md`](docs/results/reconciliation.md)) |
| Cloud SQL → Snowflake `RAW.CLOUDSQL_*` | `ingestion/sync/cloudsql_to_snowflake.py` (incremental MERGE on a watermark) | Full load 11/30 and incremental 12/2 (66.5 s) from a team member's machine; since 2026-12-06 a Cloud Run Job `cloudsql-sync` ([`deploy/sync/`](deploy/sync/README.md)), signing in to Snowflake as a service user with a least-privilege role, run by hand with no schedule: first run 23.4 s, status ok (CLO-47) |
| 13F cleaning and the three-way join | Databricks Free Edition notebooks `spark/01`–`04` ([`spark/README.md`](spark/README.md)) | Code for Bronze, Silver and Gold is on `main` (CLO-52 to CLO-54). Runs in Xinran Liu's own Free Edition workspace: Bronze and Silver on 2026-12-05; the official Gold run from `main` (`0bd509a`) on 2026-12-06 (notebooks 03 + 04, 936 s + 62 s), published to Snowflake as RUN_ID `20261206T191043Z`: `STAGING.GOLD_13F_FUND_BUYING` 146,833 rows over 31 quarters, `STAGING.GOLD_13F_HOLDERS_BY_CUSIP` 585,197 rows over 32 quarters, both MATCH their manifest in `OPS.GOLD_PUBLISH_LOG`. Its holder counts equal the warehouse's own count from `FACT_FUND_HOLDING` for every (quarter, CUSIP): 585,197 / 585,197 MATCH ([`docs/results/reconciliation.md`](docs/results/reconciliation.md) section 5). The provisional run of 2026-12-05 (`20261205T230645Z`) stays in `RAW` as lineage only (CLO-54, CLO-56) |
| Warehouse | Snowflake SQL in `snowflake/`, run with the Snowflake CLI (`scripts/run_snowflake.sh`) | Star schema, SCD2 and checks built (CLO-59 to CLO-69) and rebuilt on 2026-12-05 for all 32 quarters (2017Q4–2025Q3): `FACT_FUND_HOLDING` 47,941,094 rows, `FACT_INSIDER_TXN` 3,801,266, `DIM_SECURITY` 65,458 versions of 31,768 CUSIPs, `FACT_DAILY_PRICE` 12,043,346 (snapshot 2026-12-06, from 2018-05-01). The full backtest (`snowflake/11_backtest.sql` → `12_backtest_report.sql`) ran on 2026-12-06 on the official Gold with `signals.yaml` v6, in 2 min 20 s: `MART.BACKTEST_EVENT` 171,831 rows (112,475 company-quarters in the universe, 31 quarters), `MART.EVENT_RETURN` 337,425 (CLO-72). `MART.SIGNAL_COMPANY_QUARTER` (06, read by the app and MCP through `signal_event_v`) still holds only the check-in quarter 2025Q3 (config v3) |
| App | Streamlit (`app/`), read-only `AGENT` role | On Cloud Run since 2026-12-06: service `insiders-app`, public URL <https://insiders-app-hp6h6fxxeq-uc.a.run.app>, signs in to Snowflake as a service user that has only the `AGENT` role ([`deploy/app/`](deploy/app/README.md)). It scales to zero, so the first visit after a quiet spell waits for a cold start; query results are cached for 10 minutes. Also runs locally (`make app`) |
| Claude over MCP | `mcp/server.py`, a local stdio server started by Claude Code | Works locally; read-only (role, SQL guard, row cap) |

## Data sources

All free and public. The data is not in this repo or the zip; this table says where it comes from. Sizes are measured in our bucket unless noted; details, rights and known problems in [`docs/data_sources.md`](docs/data_sources.md).

| Source | Size or rate | How we get it | Key fields | Why we need it |
|---|---|---|---|---|
| SEC Form 3/4/5 (insider trades), 2006Q1–2026Q3 | 83 quarterly files, 0.93 GB zipped (5.67 GB unzipped), ~7.2M Table I rows (estimated); median 474 new filings per business day (2026Q3). In Cloud SQL: 1,813,088 filings, 5,204,343 transaction lines (2017Q1–2025Q4 history plus live filings) | SEC bulk data sets → GCS → Cloud Run Job (7 parallel tasks) → Cloud SQL | issuer CIK, owner CIK and role, transaction code, shares, price, transaction and filing date, 10b5-1 flag | The insider-selling signal |
| SEC live Form 4 feed (EDGAR Atom) | Polled every 5 minutes; on 2026-12-01: 65 runs, 221 live filings, median 177.6 s (p95 384.4 s) from SEC acceptance to Cloud SQL; switched on again 2026-12-08 to 12-10 (UTC) for the demo recording; paused since | Cloud Run Job `form4-poll` + Cloud Scheduler | accession number and acceptance time, then the filing's XML | The real-time leg: new insider sales without waiting for the quarterly data set |
| SEC 13F (fund holdings), 2013Q2 on | 54 files, 3.05 GB zipped (12.62 GB unzipped), 124,012,468 holding rows, all loaded into Snowflake `RAW` and `STAGING`; 47,941,094 fund × security × quarter rows in `MART` for the 32 quarters 2017Q4–2025Q3 | SEC bulk data sets → GCS → Snowflake | filer CIK, CUSIP, shares, value, put/call, period of report | The fund-buying signal |
| SEC Financial Statement and Notes (FSN), 2009Q1–2026M10 | 80 files, 27.80 GB zipped (~178.6 GB unzipped, SEC's figure) | SEC bulk data sets → GCS | filing (adsh), XBRL tag, period, value | Landed in GCS only, not processed yet; planned for a pre-declared sub-sample, the main result does not use it (CLO-55, CLO-77) |
| SEC companyfacts + ticker files | ~1.43 GB per daily snapshot | SEC EDGAR APIs, saved once a day | CIK, ticker, exchange | SEC publishes only today's ticker ↔ CIK map, so we keep each day's copy |
| Daily stock prices (incl. SPY) | 172,402,620 rows (2026-12-05 query), 2018-05-01 → 2026-09-04, about 3 months behind; 23,608 tickers with a closing price | Snowflake Marketplace listing, shared into our account (not copied out) | ticker, date, adjusted close | Returns after each event |
| OpenFIGI | 25 requests/min × 10 CUSIPs without a key; 25 per 6 s × 100 with a free key | `/v3/mapping` API, answers cached | CUSIP → ticker, security type | Links 13F (CUSIP) to Form 4 (CIK) and prices (ticker) in our dated ID map |

Rights: SEC data is a US government work in the public domain; SEC asks for a `User-Agent` with a name and email and at most 10 requests per second (our downloader stays at 5). The prices are used under the Snowflake Data Terms of Service and only queried inside Snowflake. OpenFIGI is a free API; we cache only the mappings.

**Big data:** raw SEC files in Cloud Storage: 50.4 GB compressed on 2026-11-24 (34.6 GB at the check-in on 11/13, 64.7 GB on 12/5); 31.8 GB of it is the three bulk data sets and the rest is daily companyfacts snapshots; about 216 GB unzipped. Processed in the cloud: all 124M 13F holding rows are in Snowflake (47.9M fund × security × quarter rows in `MART` after the 12/5 rebuild), the 172M price rows are queried there in place, and the Form 4 history (1.81M filings) was loaded into Cloud SQL by a parallel Cloud Run job. The live Form 4 feed is a 5-minute micro-batch on Cloud Run (ran on 12/1, switched on again 12/8–12/10 UTC for the demo recording; paused since), not Spark Structured Streaming. Spark in Databricks ran 13F Bronze → Silver on 12/5 and the official Gold run from `main` on 12/6 (see the table above; CLO-54). Not processed yet: FSN (landed only).

What the data looks like (shape, distributions, missing values, outliers, what surprised us): [`docs/eda/`](docs/eda/).

The hard parts, and how we handle them, are in [`docs/data_sources.md`](docs/data_sources.md): three sources use three different IDs (CIK, CUSIP, ticker) and tickers get reused, so every join goes through a dated ID map; filings arrive late and get amended, so every signal uses only what was public on the event date; 13F changed its value unit in 2023 and repeats filings across files.

## Known limitations

Problems we know about and decided to leave, with what they affect:

- **13F `VALUE` is not an exact dollar amount** (CLO-118, decided not to fix). SEC switched `VALUE` from $1,000s to dollars for filings from 2023-01-03, and `snowflake/05_mart.sql` converts by filing date, but some filers did not follow the rule: about 9,278 filings from 2023-01-03 on still report in $1,000s (only 329 of them show it on their own summary page), and about 1,397 earlier filings already reported dollars and get multiplied by 1,000 again. So `value_usd` totals and value-weighted numbers are off. The signals and the four cells count funds, not dollars, so they are not affected. Numbers and rules for using `value_usd`: [`docs/data_sources.md`](docs/data_sources.md), section 2.
- **`snowflake/06_signal_quarter.sql` reads `filing_date` from `STAGING`** to check that an issuer filed any Form 3/4/5 in the look-back window. Live filings have no `filing_date` there (MART falls back to the acceptance date), so this matters only if 06 runs on a quarter that has live filings. The backtest quarters (2018Q1–2025Q3) are all SEC data set filings with a `filing_date`, so they are not affected (left as is in the PR #96 review).
- **185,306 13F holding rows before 2017Q4 have a CUSIP that is not 9 characters**, as filed in SEC's raw data. `snowflake/02_staging.sql` reports them instead of failing (PR #98); they are outside the 32 quarters that reach `MART`.
- **The live Form 4 feed ran for about 5 hours on 2026-12-01, and was switched on again for about 26 hours on 2026-12-08 to 12-10 (UTC) for the demo recording; it is paused now.** The latency numbers above come from the 12/1 window only, and those hours were not checked against SEC's daily index for missed filings (CLO-47).
- **Prices stop at delisting.** The free Marketplace prices have no OTC prices after a delisting (SIVBQ and BBBYQ are missing), so returns of stocks that delisted are cut short and results can look better than they are. The robustness checks add a −30% or a −100% delisting return to the truncated events ([`docs/signal_spec.md`](docs/signal_spec.md) section 5.2, [`docs/results/backtest_significance.md`](docs/results/backtest_significance.md)). The same source has no data at all for 2025-04-14, so our SPY trading calendar is one day short of NYSE's (the one DIFF in the trading-calendar check; returns that would exit on that day use the nearest earlier close, spec section 5.1).
- **Four robustness checks were not run, for lack of time** (CLO-73): fund buying weighted by shares held instead of counted funds; the old D10 v3 rule (`most_held_cusip`) for which security's price is used; not excluding 10b5-1 sales before 2023-04 (before then only footnote text identifies them, spec section 3.1); a share price of at least $5. Each would need a change to `snowflake/11_backtest.sql` or the Gold tables.
- **How the backtest links a price series** (`snowflake/11_backtest.sql` section 6, CLO-72): the day a series moves to another ticker of the same CUSIP counts as a 0 return (about 553 events in the 180-day window; raw closes cannot bridge it, because 80 of 553 ticker changes jump more than 2x, mostly reverse splits at a reverse merger). A stretch of more than 20 trading days without a close ends the series (`returns.security_gap_trading_days`, `signals.yaml` v6). A few shorter gaps do hide a different security (STRR around 2025-08 jumps 3.5x across a 10-day gap), and for CIK 0001460702 (2019Q1–Q2, 6 rows) the ID map gives the company's CUSIP an ETF's ticker (CLO-120).
- **1,362 company-quarters are left out because the ID map has no ticker for the security in the signal quarter**, so no entry price is found (`11_backtest.sql` section 7b counts the securities; counted on the frozen data, 2026-12-06). About 40% of them were acquired or delisted that quarter; cell A loses 3 company-quarters.
- **The app run locally is not strictly read-only.** `app/db.py` does not turn secondary roles off, so a local run with your own user (as in [`app/README.md`](app/README.md)) can use your other roles, not only `AGENT`. The deployed app on Cloud Run signs in as a service user that has only `AGENT`, so it is read-only; that is the one we demo.

## Data model

- **Cloud SQL `ops` (OLTP, 3NF):** company, reporting owner, filing (4/A amendments as their own rows), filing ↔ owner bridge, transaction lines, footnotes, security, ID map. DDL in [`cloudsql/sql/001_schema.sql`](cloudsql/sql/001_schema.sql), ER diagram in [`docs/er_cloudsql.md`](docs/er_cloudsql.md).
- **Snowflake (OLAP):** `RAW` (files and the Cloud SQL mirror, as loaded) → `STAGING` (typed, IDs normalized) → `MART`: facts `fact_insider_txn` (one Form 4 transaction line), `fact_fund_holding` (fund × security × quarter), `fact_daily_price` (ticker × day) and `bridge_filing_owner`; SCD2 dimensions `dim_company`, `dim_insider`, `dim_security`, plus `dim_fund` and `dim_date`; the signal table (company × quarter) and the view `signal_event_v` the app and MCP read. Loads are MERGEs by natural key, so a re-run changes 0 rows. The backtest's result tables `backtest_event` (company × signal quarter: universe, signals, cell) and `event_return` (event × return window) are rebuilt whole by `snowflake/11_backtest.sql` on each run.
- Grain, keys, producer and readers of every table: [`docs/data_model.md`](docs/data_model.md).
- Proving the numbers: `snowflake/07_recon_checks.sql` writes one MATCH / DIFF row per check into `OPS.RECON_CHECK` (SEC file → RAW → STAGING → MART row counts, STAGING → MART totals per quarter, trading calendar vs SPY, 13F summary page vs holdings); `ingestion/recon/form4_three_way.py` adds SEC file → Cloud SQL → Snowflake for Form 4; `snowflake/15_data_tests.sql` checks keys, not-nulls, foreign keys and SCD2 overlaps. `make checks` runs 07 and 15.
- Latest results, all re-run in one window after the data freeze (2026-12-06, 23:44–23:58 UTC; [`docs/results/reconciliation.md`](docs/results/reconciliation.md)): 07 (batch `2026-12-06 23:44:23.744`) wrote 2,031 checks; every SEC file → RAW → STAGING → MART check and every STAGING → MART total is MATCH. The DIFFs are the known ones: SPY missing 2025-04-14 (see [Known limitations](#known-limitations)), and the 13F summary-page layer, which is DIFF by design because it compares two SEC files with each other (83.8% of 326,141 filings agree on both totals). The Form 4 three-way check (batch `2026-12-06 23:57:57`) is 648 / 648 MATCH, 15 passed 77 of 77 tests, Gold holder counts equal `FACT_FUND_HOLDING` for all 585,197 (quarter, CUSIP), and `analysis/backtest_check.py` finds 0 of 171,831 backtest rows that disagree with the rules. How long each pipeline step took and how many rows it wrote: [`docs/results/pipeline_runs.md`](docs/results/pipeline_runs.md).
- Seven core queries, each with its business question, SQL techniques, cost and a sample result (queries 1–5 run on 2026-12-05, before the 32-quarter rebuild; query 6's check count and query 7, the full backtest, updated after the data freeze): [`docs/queries.md`](docs/queries.md).

## Design choices

Seven of the course's tools, plus Databricks, each with one job.

| Tool | Its job here | Why this tool | Alternative | What it costs us |
|---|---|---|---|---|
| Cloud Storage | Raw landing: every SEC file as downloaded, plus a manifest (size, sha256) | Cheap, immutable copy that every later step can re-read; Snowflake reads it through an external stage | Download straight into each tool | One more hop; ~65 GB in `raw/` (12/5) |
| Cloud SQL (MySQL) | Operational store for Form 4: one row per filing, owner and line; amendments chained; ID map | The live feed needs a place that rejects duplicates and bad rows as each filing arrives (keys, CHECKs); the warehouse is then built from a normalized source (OLTP → OLAP) | Load SEC's quarterly data set straight into Snowflake (still possible: `02_staging.sql` with `FORM345_SOURCE=dataset`) | An always-on instance and a sync job to keep Snowflake in step |
| Cloud Run Jobs + Cloud Scheduler | Run the poller every 5 minutes, the parallel history load, and the Cloud SQL → Snowflake sync | No server to keep up; a job runs, writes, exits | A VM, or a laptop scheduler (what the daily snapshot still uses; it misses runs when the laptop is off) | Latency is minutes, not seconds: a filing waits for the next 5-minute run, and a run takes 22–130 s (median 78 s) |
| Docker | The poller and loader image, the sync image and the app image, each built by Cloud Build from its Dockerfile in `deploy/` (e.g. [`deploy/poller/Dockerfile`](deploy/poller/Dockerfile)) | Same code and dependencies locally and on Cloud Run | Source deploys | An image to rebuild when the code changes |
| Databricks (Spark) | Clean 124M 13F rows and do the CIK–CUSIP–ticker join (Bronze → Silver → Gold) | Spark is built to process all 54 periods of 13F in one job (Bronze and Silver ran on 12/5, the official Gold run from `main` on 12/6, CLO-54); the instructor suggested it (CLO-20) | Clean 13F in Snowflake SQL (what the one-quarter check-in did) | Free Edition cannot reach Snowflake (CLO-51), so Gold goes to GCS as Parquet and Snowflake loads it (`10_gold_publish.sql`) |
| Snowflake | Warehouse: star schema, SCD2, signals, backtest, reconciliation | The course warehouse; MERGE, window functions, and the Marketplace prices are already inside | — | The account is on AWS while GCS and Cloud SQL are on GCP, so loads cross clouds (small egress, CLO-65) |
| Streamlit | The app: flagged companies per quarter, a company timeline, each number next to the SQL that computes it | Python, reads MART directly, quick to build | A BI tool | A Cloud Run service that scales to zero: the first visit after a quiet spell waits for a cold start |
| Claude + MCP server | Ask new questions of MART in plain English | Three read-only tools; every answer carries the SQL that ran | Snowsight by hand | Read-only has to be enforced three ways (role, SQL guard, row cap; [`mcp/README.md`](mcp/README.md)) |

GitHub Actions runs lint, unit tests and a secret scan on every pull request (`.github/workflows/`).

## How to run

### What you need

- **Accounts (your own):** a Google Cloud project on free credits (do not upgrade to a billing account), with Cloud Storage, Cloud SQL, Cloud Run, Cloud Scheduler, Cloud Build, Artifact Registry and Secret Manager; a Snowflake account (a trial works) where someone with ACCOUNTADMIN can run `snowflake/00_setup.sql`; a Databricks Free Edition workspace; GitHub.
- **Tools:** Python 3.12, `make`, `bash`, the `gcloud` CLI, the Cloud SQL Auth Proxy, the Snowflake CLI (`snow`).
  On Apple Silicon use a native `arm64` Python (`python3 -c "import platform; print(platform.machine())"`); an x86_64 build, such as Anaconda's, has no prebuilt wheels and tries to compile `cryptography` from source.
- **Connections (names only; no account, user, key or password goes in the repo):**
  1. `cp .env.example .env` and fill it in (project ID, bucket, region, Cloud SQL instance, `SEC_USER_AGENT`).
  2. `gcloud auth application-default login` — no service account keys.
  3. An entry in `~/.snowflake/connections.toml` using key-pair auth ([Snowflake key pair](#snowflake-key-pair)), and its name in `SNOWFLAKE_DEFAULT_CONNECTION_NAME` (in `.env` or your shell).

Before your first commit, install the secret-scan hook once per clone ([Pre-commit secret scan](#pre-commit-secret-scan-gitleaks)).

Step-by-step setup for each service, in Chinese for the team: [`docs/setup.md`](docs/setup.md); section 4 is this same run from scratch.

### Make targets

```bash
make install   # .venv with requirements.txt and the ruff version CI uses
make test      # what CI runs: ruff, pytest, the offline test of cloudsql/setup_instance.sh (no cloud access)
make app       # Streamlit app on the warehouse (needs .streamlit/secrets.toml, see app/README.md)
make mcp       # the MCP server over stdio; normally Claude Code starts it from .mcp.json
make checks    # reconciliation (07) then data tests (15) on Snowflake
make help      # all targets
```

`scripts/run_snowflake.sh <file> [-D "KEY=VALUE" ...]` runs any file in `snowflake/` the same way every time: it names your connection, turns secondary roles off so the file runs with only the role it asks for, and stops at the first error. `--dry-run` shows what it would send.

### The pipeline, in order

Each command's full options (all-history values, roles) are in the header of the file it runs.

1. **Land the raw data** (GCS): `./.venv/bin/python ingestion/sec_download.py --source form345` (and `13f`, `fsn`, `daily`), then `./.venv/bin/python -m ingestion.sec_stage --source form345 --period 2025q3` for the tables Snowflake reads. Details: [`ingestion/README.md`](ingestion/README.md).
2. **Cloud SQL and the poller** (GCP): `bash cloudsql/setup_instance.sh` creates the instance, database and user; apply [`cloudsql/sql/001_schema.sql`](cloudsql/sql/001_schema.sql) to `ops` once through the Auth Proxy; `bash deploy/poller/deploy.sh` builds the image and deploys the three Cloud Run Jobs and their schedules; load history with `gcloud run jobs execute form4-load-dataset ...` ([`deploy/poller/README.md`](deploy/poller/README.md)). The Cloud SQL → Snowflake sync can run on Cloud Run too: `bash deploy/sync/deploy.sh`, then `gcloud run jobs execute cloudsql-sync ...` ([`deploy/sync/README.md`](deploy/sync/README.md)).
3. **ID map**: `python -m ingestion.id_map.fetch` / `build` per quarter, then `v2`, and upload to `staged/id_map/` ([`ingestion/id_map/README.md`](ingestion/id_map/README.md)).
4. **Snowflake setup** (once, admin): `snowflake/00_setup.sql` (schemas, warehouse, roles, the GCS storage integration), the Marketplace listing ([`docs/data_sources.md`](docs/data_sources.md) section 5), and `snowflake/09_cloudsql_sync.sql`.
5. **Load and model** (TRANSFORMER), e.g. for the check-in quarter:

   ```bash
   scripts/run_snowflake.sh snowflake/01_raw_copy.sql -D "STAGED=@INSIDERS.RAW.GCS_RAW/staged" \
     -D "FORM345_PERIODS=2025q3" -D "FORM13F_PERIODS=01sep2025-30nov2025" -D "ID_MAP_QUARTERS=2025Q3" \
     -D "ID_MAP_EXPECTED=1"
   # with the Cloud SQL Auth Proxy running (docs/setup.md section 3):
   ./.venv/bin/python -m ingestion.sync.cloudsql_to_snowflake --connection "$SNOWFLAKE_DEFAULT_CONNECTION_NAME"
   scripts/run_snowflake.sh snowflake/02_staging.sql -D "FORM345_SOURCE=cloudsql"
   scripts/run_snowflake.sh snowflake/03_signal_config.py
   scripts/run_snowflake.sh snowflake/04_price_snapshot.sql -D "PRICE_FROM=2025-07-01"
   scripts/run_snowflake.sh snowflake/05_mart.sql -D "HOLDING_QUARTERS='2025Q2','2025Q3'"
   scripts/run_snowflake.sh snowflake/06_signal_quarter.sql -D "QUARTER=2025Q3"
   scripts/run_snowflake.sh snowflake/13_signal_event_view.sql
   ```

6. **13F through Databricks**: run `spark/01`–`04` in your workspace ([`spark/README.md`](spark/README.md)), then `scripts/run_snowflake.sh snowflake/10_gold_publish.sql -D "RUN_ID=<printed by the last cell>"`.
7. **Backtest** (after steps 5 and 6; it reads the Gold tables, MART and the price snapshot from 2018-05-01): `scripts/run_snowflake.sh snowflake/11_backtest.sql` rebuilds `MART.BACKTEST_EVENT` and `MART.EVENT_RETURN` for 2018Q1–2025Q3, then `scripts/run_snowflake.sh snowflake/12_backtest_report.sql` prints the 2×2 tables. To check it outside Snowflake, export both tables to CSV and run `./.venv/bin/python analysis/backtest_check.py --events backtest_event.csv --returns event_return.csv`.
8. **Check the numbers**: `make checks` (pass `FORM345_PERIODS=` / `FORM13F_PERIODS=` matching step 5).
9. **Serve**: an admin grants you the read-only role once (`snowflake/14_agent_access.sql`), then `make app`, or start `claude` from the repo root for the MCP server. To put the app on Cloud Run: `bash deploy/app/deploy.sh` ([`deploy/app/README.md`](deploy/app/README.md)).

## Repo map

| Folder | What is in it |
|---|---|
| `ingestion/` | SEC downloads to GCS, staging, live Form 4 poller and parser, ID map, Cloud SQL → Snowflake sync, reconciliation scripts, EDA scripts |
| `deploy/` | `poller/`, `sync/`, `app/`: Dockerfile, Cloud Build config and `deploy.sh` for each Cloud Run job or service (the sync and app folders also hold the SQL that creates their Snowflake service users) |
| `cloudsql/` | Cloud SQL schema, instance setup, connection check |
| `spark/` | Databricks notebooks (`NN_*.py`) and the logic they call (`spark/jobs/`) |
| `snowflake/` | Warehouse SQL, numbered in run order: load, staging, star schema, signals, checks |
| `app/` | Streamlit app |
| `mcp/` | MCP server for Claude |
| `scripts/` | `run_snowflake.sh`, the runner the Makefile and the steps above use |
| `config/` | `signals.yaml`: every signal threshold, read by SQL, app and MCP |
| `docs/` | Data sources, data model, signal spec, EDA, architecture, setup, team workflow |
| `analysis/` | The check-in result chart, the backtest check run outside Snowflake (`backtest_check.py`) and the clustering experiment |

## Who owns what

Each member owns a part of the pipeline and presents it. Owners are the Linear area owners; the main issues show who did the work.

| Part | Owner | Main issues |
|---|---|---|
| SEC bulk files → Cloud Storage | Xinran Liu | CLO-33 to CLO-37, CLO-39 (CLO-111: Tianrun) |
| Live Form 4 poller and parser | Jonathan Weng | CLO-40 to CLO-43 |
| Cloud SQL operational store | Jonathan Weng | CLO-45, CLO-46; history load and sync to Snowflake: Tianrun (CLO-114, CLO-47) |
| ID map (CIK ↔ CUSIP ↔ ticker) | Jonathan Weng | CLO-48 to CLO-50, CLO-116, CLO-120 |
| Databricks: 13F Bronze → Silver → Gold | Xinran Liu | CLO-52 to CLO-54, CLO-56; FSN: Jonathan (CLO-55) |
| Snowflake star schema and reconciliation | Tianrun Liao | CLO-59 to CLO-69 (CLO-68: Jonathan) |
| EDA | Frank Guo (compiles) | Form 4: Jonathan (CLO-75); 13F: Xinran (CLO-76); prices: Tianrun (CLO-78) |
| Signals, backtest, findings | Frank Guo | CLO-70 to CLO-74 |
| Streamlit app | Frank Guo | CLO-80, CLO-82, CLO-84: Tianrun; CLO-83: Frank |
| Claude over MCP | Tianrun Liao | CLO-85 to CLO-87 |
| CI and "runs from the repo" | Tianrun Liao | CLO-88, CLO-89; CLO-91: Frank |
| Deliverables, project management | Frank Guo | CLO-97, CLO-98, CLO-101 |

## Working on this repo

Tasks, progress and decisions live in Linear (team `CLO`); code and docs live here.
Start with [`CLAUDE.md`](CLAUDE.md) for the team rules and [`docs/CONTEXT.md`](docs/CONTEXT.md) for where to find things.
Team docs are written in Chinese.

## Secrets

Course rule: no key, password, token or connection string may appear in the repo, the zip, the slides or the recording.

1. Passwords, keys and tokens live only on your own machine, in `.env` (already in `.gitignore`) or the system keychain. The repo only has `.env.example`, which lists variable names without values.
2. Snowflake: connect through `~/.snowflake/connections.toml` and a `connection_name`, as in the Assignment 5 kit. No account identifier, user name or password in code.
3. Google Cloud: use `gcloud auth application-default login`. Do not create or download service account JSON keys.
4. Project ID, bucket name and Cloud SQL connection name are not secrets, but they stay out of the repo too. Put them in `.env`; the values are in Linear CLO-27.
5. Before a screenshot or a screen recording, check that no connection string, account identifier or project ID is visible.

### Pre-commit secret scan (gitleaks)

Install the hook once in every clone. After that, each `git commit` runs [gitleaks](https://github.com/gitleaks/gitleaks) on the staged changes and stops the commit if anything looks like a secret.

```bash
uv tool install pre-commit   # or: pip install pre-commit
pre-commit install
```

On a branch created before `.pre-commit-config.yaml` reached `main`, `git commit` stops with `No .pre-commit-config.yaml file was found`. Merge `main` into that branch first (`git fetch origin && git merge origin/main`), then commit again.

The hook only protects machines where it is installed, so CI scans every pull request with gitleaks too (`.github/workflows/secret-scan.yml`, CLO-89).

If a secret does get committed, editing the file and committing again is not enough: the secret is still in git history. Treat anything that was pushed as leaked and rotate it right away.

### Snowflake key pair

Snowflake is restricting password-only sign-in, so scripts should use key-pair authentication. The private key stays in `~/.snowflake/` and never enters the repo (`*.p8` is in `.gitignore`).

1. Generate the key pair:

   ```bash
   mkdir -p ~/.snowflake
   openssl genrsa 2048 | openssl pkcs8 -topk8 -inform PEM -out ~/.snowflake/rsa_key.p8 -nocrypt
   openssl rsa -in ~/.snowflake/rsa_key.p8 -pubout -out ~/.snowflake/rsa_key.pub
   ```

2. Set the public key on your Snowflake user. The value is the content of `rsa_key.pub` without the `-----BEGIN PUBLIC KEY-----` and `-----END PUBLIC KEY-----` lines; this prints it on one line:

   ```bash
   grep -v "PUBLIC KEY" ~/.snowflake/rsa_key.pub | tr -d '\n'
   ```

   According to the Snowflake docs, a user cannot set this on themselves without OWNERSHIP or MODIFY PROGRAMMATIC AUTHENTICATION METHODS on their own user. So send the public key to a Snowflake admin (the public key is not a secret; the private key is), who runs:

   ```sql
   ALTER USER <NAME> SET RSA_PUBLIC_KEY = '<public key content>';
   ```

3. Point your connection at the private key in `~/.snowflake/connections.toml`:

   ```toml
   [<connection_name>]
   account = "<account identifier>"
   user = "<NAME>"
   authenticator = "SNOWFLAKE_JWT"
   private_key_file = "/Users/<you>/.snowflake/rsa_key.p8"
   ```

4. Check it: `snow connection test -c <connection_name>`.

