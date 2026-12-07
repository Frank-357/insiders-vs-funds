# Pipeline 运行记录（冻结版数据，CLO-124）

数据 12/6 晚冻结。这里记的是**现在 Snowflake 里这份数据**是哪几次运行产生的：每一步什么时候跑、谁跑、用的哪个 commit、多久、多少行。对账结果在 [`reconciliation.md`](reconciliation.md)。

数字的出处：Snowflake 的 `INFORMATION_SCHEMA.QUERY_HISTORY` / `TABLES`、`OPS.CLOUDSQL_SYNC_RUN`、`OPS.GOLD_PUBLISH_LOG`、`OPS.RECON_CHECK`（12/6 23:36–23:59 UTC 查的），以及 Linear 上每次运行的完成评论（CLO-54、CLO-72、CLO-114）。时间都是 UTC；第一阶段重跑是 12/6 03:50–04:04 UTC，也就是芝加哥时间（CT）12/5 晚上，文中只写 UTC，必要时括号注 CT。第 5、6 步（Databricks）的日期和用时取自 Linear 评论，Snowflake 里查不到，没有核对时区。

## 1. 一览（按数据流的顺序）

| # | 步骤 | 在哪跑 | 谁跑 | 什么时候（UTC） | 用时 | 结果 |
|---|---|---|---|---|---|---|
| 1 | SEC 批量文件 → GCS `raw/` | `ingestion/sec_download.py`、`sec_stage.py`（本机） | 各数据源的负责人 | 11 月（CLO-33 到 CLO-37、CLO-111） | — | Form 3/4/5 2006q1 起；13F 54 期；manifest 在 `manifests/` |
| 2 | Form 4 历史 → Cloud SQL `ops` | Cloud Run Job `form4-load-dataset`，7 个并行 task | Jonathan | 11/30 前（CLO-114） | — | 2017Q1–2025Q4 共 36 季、1,812,771 份申报（`source = 'dataset'`） |
| 3 | 实时 Form 4 → Cloud SQL | Cloud Run Job `form4-poll`，每 5 分钟 | Jonathan | 12/1 21:50 – 12/2 03:10 | 约 5 小时 20 分，65 次全部成功 | 317 份 `live` 申报；SEC 受理到写进 Cloud SQL 中位数 177.6 秒（README） |
| 4 | Cloud SQL → Snowflake `RAW.CLOUDSQL_*` | `ingestion/sync/cloudsql_to_snowflake.py`；12/6 起 Cloud Run Job `cloudsql-sync` | 见第 2 节 | 11/30、12/2、12/6 | 全量 7,297.5 秒（11/30）；增量 32.8 秒（11/30）、66.5 秒（12/2）、23.4 秒（12/6） | 4 次都是 `ok` |
| 5 | 13F Bronze → Silver | Databricks Free Edition（`spark/01`、`02`） | Xinran | 12/5 | Bronze 1,200 秒，Silver 210 秒 | Bronze INFOTABLE 124,012,468 行，216 个（期, 表）对 manifest 0 DIFF |
| 6 | 13F Gold（正式版） | Databricks（`spark/03`、`04`），main `0bd509a` | Xinran | 12/6 18:41（03）、19:10（04） | 03 936 秒，04 62 秒 | `RUN_ID 20261206T191043Z`：fund_buying 146,833 行 / 31 季，holders_by_cusip 585,197 行 / 32 季 |
| 7 | Gold → Snowflake | `snowflake/10_gold_publish.sql` | Xinran | 12/6 19:21（STAGING 两张表 19:21:30–19:21:33 重建，19:21:35 写 log，`checked_at_utc` = 19:21:35.879） | — | `OPS.GOLD_PUBLISH_LOG` 两行 MATCH |
| 8 | Snowflake 第一阶段：01 → 02 → 03（v5）→ 04 → 05 → 07 → 15 | Snowflake CLI（`scripts/run_snowflake.sh`），TRANSFORMER，secondary roles 关，main `488ccb8` | Frank 这边（Claude 执行，Frank 同意） | 12/6 03:50:46–04:04:08（12/5 晚 CT） | 约 13 分 20 秒；7 个文件各一个会话，共 178 条语句，耗时合计 581 秒。按时间窗 03:50:20–04:04:25 算是 222 条、619 秒，多出来的是中间的核对查询（查 `QUERY_HISTORY`、行数、`LAST_ALTERED` 等） | 见第 3 节；约 0.28 credit |
| 9 | 信号配置 v6 | `snowflake/03_signal_config.py` | Frank 这边（Claude 执行） | 12/6 21:05:44 | — | `OPS.SIGNAL_CONFIG` v6，sha256 `04e548d4…` |
| 10 | 全部历史回测：11 → 12 | `snowflake/11_backtest.sql`、`12_backtest_report.sql`，PR #56 `bc73482`（和 main 上的逐字相同） | Frank 这边（Claude 执行） | 12/6 21:05:56–21:07:09（第 9 步 21:05:44 写完 v6 以后才开始） | 11：21:05:56–21:06:57，61 秒，58 条语句，耗时合计 59.9 秒；12：21:07:01–21:07:09，8 秒，15 条，耗时合计 6.3 秒（按会话算，不含前后的检查和 app 冒烟查询） | `BACKTEST_EVENT` 171,831 行（v6）、`EVENT_RETURN` 337,425 行；检查 -20101 到 -20112 全过 |
| 11 | 冻结后统一重核 | 见 `reconciliation.md` | Claude（CLO-124 执行 subagent） | 12/6 23:44:18–23:58:00 | 约 14 分钟 | 07 2,031 项、三方 648 项、15 77 项、Gold 逐行 585,197 个，DIFF 都已解释 |

第 1–3 步没有在冻结前重跑：RAW 只增不改。07 第 1 层比的是 CLO-37 转换器读 SEC zip 时记下的行数（`manifests/staged_<source>.jsonl` 的 `rows`）和 RAW，这次没有重读 SEC 文件；这次真正重读原始 zip 的是三方对账第 5 层（36 季的 Form 3/4/5 zip 和 Cloud SQL 比）。两项都 MATCH（`reconciliation.md` 第 2、3 节）。

## 2. Cloud SQL → Snowflake 同步（`OPS.CLOUDSQL_SYNC_RUN`）

| run 开始 | 结束 | 秒 | watermark 到 | 行数（filing / transaction_line / footnote） | 状态 |
|---|---|--:|---|---|---|
| 11/30 20:37:17 | 22:38:54 | 7,297.5 | 11/30 08:43:53 | 1,812,771 / 5,203,366 / 4,209,855（全量） | ok |
| 11/30 22:40:20 | 22:40:53 | 32.8 | 11/30 08:43:53 | 4,860 / 12,515 / 11,259（增量） | ok |
| 12/2 03:16:51 | 03:17:58 | 66.5 | 12/2 02:56:54 | 5,177 / 13,492 / 12,121 | ok |
| 12/6 06:49:49 | 06:50:13 | 23.4 | 12/2 02:56:54 | 1 / 16 / 8（Cloud Run Job 第一次跑） | ok |

最后一次在 02 之后（02 是 12/6 03:51–03:58 前后），但没有新数据：watermark 没动，只重放了 5 分钟的重叠窗口。07 第 2 层（`RAW.CLOUDSQL_*` → STAGING 259 项）这次全部 MATCH，三方对账第 6 层也 MATCH。

## 3. 大表耗时（第一阶段重跑和回测，X-Small warehouse `TEAM6_WH`）

`INFORMATION_SCHEMA.QUERY_HISTORY`，只列超过 3 秒的语句。

| 文件 | 语句 | 秒 | 行 | 扫描 |
|---|---|--:|--:|--:|
| 01 | staged 文件的表头检查（450 个文件） | 21.5 | 450 | 3.13 GB |
| 02 | `FORM13F_INFOTABLE_NEW`：RAW → 新表 | 58.3 | 124,012,468 | 2.20 GB |
| 02 | `MERGE INTO STAGING.FORM13F_INFOTABLE` | **225.9** | 0 处改动 | 4.93 GB |
| 02 | `DELETE FROM FORM13F_INFOTABLE`（RAW 里已经没有的行） | 14.0 | 0 | 4.93 GB |
| 02 | `TRANSACTION_LINE_NEW` | 3.8 | 5,204,343 | 0.33 GB |
| 02 | `MERGE INTO TRANSACTION_LINE` | 7.4 | rows_inserted 977 | 0.43 GB |
| 02 | `OPS.RECON_STAGING_ROWS`（07 第 2 层的明细） | 10.4 | 507 | 7.14 GB |
| 04 | `RAW.PRICE_SNAPSHOT`：Marketplace → 快照 `2026-12-06` | 5.3 | 24,086,692 | — |
| 05 | `FACT_INSIDER_TXN_NEW` | 9.2 | 3,801,266 | 1.23 GB |
| 05 | `FACT_FUND_HOLDING_NEW`（按事件日取申报、合并 INFOTABLE 行） | 30.5 | 47,941,094 | 2.76 GB |
| 05 | `MERGE INTO FACT_FUND_HOLDING` | 28.2 | rows_inserted 43,916,099 | 1.15 GB |
| 05 | `FACT_DAILY_PRICE_NEW` | 4.6 | 12,043,346 | 0.55 GB |
| 07 | 写 `OPS.RECON_CHECK`（819 项，当时没有第 8 层） | 17.3 | 819 | — |
| 15 | `DATA_TESTS`（77 项） | 8.2 | 77 | 8.36 GB |
| 11 | `BT_SERIES`（回测要用的价格序列） | 14.6 | 19,755,167 | 0.50 GB |
| 11 | `BT_GROWTH`（逐日收益链接） | 6.0 | 19,867,642 | 0.22 GB |
| 11 | `INSERT INTO EVENT_RETURN` | 2.5 | 337,425 | 1.16 GB |

最慢的是 `STAGING.FORM13F_INFOTABLE` 的 MERGE：1.24 亿行按 `(ACCESSION_NUMBER, INFOTABLE_SK)` 比一遍，这次没有改动也要 226 秒。MART 层最大的 `FACT_FUND_HOLDING`（4,794 万行、1.1 GB）建表 + MERGE 不到 1 分钟。

12/6 23:44 起的重核本身的耗时在 `reconciliation.md` 第 8 节：07 47 秒、15 14 秒、三方对账 11 分 10 秒（大部分时间在 Cloud SQL 上按季度数行）。

## 4. Snowflake 用量

resource monitor `TEAM6_RM`（每月 100 credit）：第一阶段重跑（12/6 03:50–04:04 UTC，12/5 晚 CT）4.57 → 4.85（约 0.28）；CLO-124 重核开始前 7.06，结束后 7.41（约 0.35，monitor 有延迟，之后可能再涨一点）。
