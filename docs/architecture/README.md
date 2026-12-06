# docs/architecture

架构图（CLO-92），以及图上每条线代表什么（CLO-113，11/18 check-in 时老师的反馈："You've got a lot of lines on that map. Be ready to explain every one, and show how data gets into GCS." "Name what each layer does"）。

| 文件 | 是什么 |
|---|---|
| `architecture_v3.svg` / `.png` | 现在用的版本（12/5），按 12/5 main（`d26ce3a`）的真实状态画。线旁边的编号 1–15 对应下面"每条线是什么"那张表的行；框和线的颜色是状态，对应"组件和状态"那张表。PNG 是 3840×2160（16:9），给 slides 用 |
| `architecture_v2.svg` / `.png` | 11/21–11/26 用的版本，原样保留。用 commit `c2944e6` 的 `make_arch.py` 重新生成，SVG 和这份逐字节相同。它的线表（编号 1–12）见 commit `faeb9fa` 的这份 README |
| `architecture_checkin.svg` / `.png` | 11/18 check-in 课上用的那一版，原样保留。用 commit `8b5071e` 的 `make_arch.py` 重新生成，SVG 和这份逐字节相同 |
| `make_arch.py` | 画 v3 的脚本，只用 Python 标准库。重新生成 SVG 和 PNG 的命令写在文件开头的 docstring 里 |

## 怎么重新生成

```bash
python3 docs/architecture/make_arch.py docs/architecture/architecture_v3.svg
```

PNG 用 docstring 里的 Chrome headless 命令，按 2 倍截 SVG。

**图上的编号就是下面线表的行号，颜色就是组件表的"状态"。** 改了线或状态，两张表要一起改；反过来也一样。

## 图例：四种状态

颜色同时用在框的标签、Cloud Run 每个 job 前面的圆点和线上；线型也不同，黑白打印也分得出来。

| 图上 | 意思 | 线型 |
|---|---|---|
| `RAN IN CLOUD`（绿） | 在云上的服务里跑过（Cloud Run、Cloud SQL、GCS、Snowflake） | 实线 |
| `RAN · PAUSED`（黄） | 在云上跑过，之后有意停了。现在只有 poller：12/1 开了约 5 小时，已暂停 | 长虚线 |
| `LOCAL ONLY`（蓝） | 到现在只从某个人的笔记本上跑。它可能读写云上的服务，但程序本身不在云上 | 点线 |
| `IN PROGRESS`（灰） | 代码已合进 main 或在 PR 里，还没真跑过 | 短虚线 |

## 组件和状态

> 这张表、下面的线表和图都是 12/5 的状态（id_map 那行补到了 12/6）。之后变了的：Gold 12/5 晚发布过一次临时版（`gold/` 里有一个 run，Snowflake 里有 `STAGING.GOLD_13F_*`）；Cloud SQL → Snowflake 同步和 Streamlit app 12/6 上了 Cloud Run（同步手动触发，没开定时）；MART 12/5 晚重建了 32 季；OPS 最新一批对账是 12/6。图和这两张表没有跟着改（改状态就要重画图），现在的状态以主 README 的 "What runs where" 为准。

| 组件 | 这一层做什么 | 状态 | 依据 |
|---|---|---|---|
| SEC EDGAR | 数据源：Form 3/4/5、13F、FSN 数据集，实时 Form 4 Atom feed；公共领域，免费 | —（外部） | `docs/data_sources.md` |
| id_map | CUSIP → 发行公司 CIK → 当时的 ticker（OpenFIGI + SEC 申报） | `LOCAL ONLY` | 在本机 build，再手动上传到 `staged/id_map/<季度>/`（`ingestion/id_map/README.md`）。32 季（2017Q4–2025Q3）的 v2 重建已完成：PR #82、#83 在 12/6（UTC）合并；12/5 晚 Snowflake 重跑装的就是这 32 季的文件（`STAGING.ID_MAP` 390,543 行，CLO-120） |
| Cloud Storage | landing zone：`raw/` 放 SEC 原文件，只增不改；`staged/` 放转好的 gzip TSV 和 id_map CSV；`gold/` 留给 Databricks 的 Gold Parquet | `RAN IN CLOUD` | 50.4 GB 是 11/24 量的 `raw/`（见下面"数字的出处"）；`gold/` 现在还是空的（12/5 Snowflake 里没有任何 `GOLD_*` 表，Gold 还没发布过） |
| Cloud Run Job `form4-load-dataset` | 把 `raw/form345/` 里的季度 zip 解析后写进 Cloud SQL（历史，`source='dataset'`） | `RAN IN CLOUD` | CLO-114 11/30：execution `form4-load-dataset-dczv8`，7 个任务，2017q1–2025q4 共 36 季、1,812,771 份，324 项对账 diff 0 |
| Cloud Run Job `form4-poll` | 每 5 分钟拉一次 Atom feed，库里没有的 Form 4 / 4/A 解析后写进 Cloud SQL（`source='live'`） | `RAN · PAUSED` | CLO-47 12/2：Scheduler `form4-poll-every-5min` 12/1 21:50 → 12/2 03:10 UTC 触发 65 次，全部成功；03:15 UTC（22:15 ET）暂停，没删 |
| Cloud Run Job `form4-backfill` | 每天 07:00（纽约）读前一天的 daily index，把 feed 漏掉的补上 | `IN PROGRESS`（写好了，没部署） | `deploy/poller/deploy.sh:87`、`:106` 有定义；CLO-47 12/2 遗留第 2 条："`form4-backfill` 没部署" |
| Cloud SQL `ops`（MySQL） | OLTP：3NF，一份申报一行，申报人、交易行、脚注各自一张表 | `RAN IN CLOUD` | CLO-47 12/2：filing 1,813,088 行（dataset 1,812,771 + live 317），7 张表和 Snowflake `RAW.CLOUDSQL_*` 逐表相等 |
| Cloud SQL → Snowflake 同步 | 增量 MERGE 进 `RAW.CLOUDSQL_*`，watermark 是 `filing.updated_at_utc` | `LOCAL ONLY` | CLO-47 11/30 原话"在我本机跑的，不是 Cloud Run"；一共 3 次，最后一次 12/2 03:16:51 UTC（`OPS.CLOUDSQL_SYNC_RUN`，12/5 只读查询）。`deploy/` 里没有把它部署成 Cloud Run Job 的东西 |
| Databricks（13F） | lakehouse：Bronze 原样存成 Delta → Silver 清洗（单位、更正版、CUSIP、SH/PRN）→ Gold 持有基金数和增长分位 | `IN PROGRESS` | 代码在 main（PR #50–#53、#63）；CLO-54 12/4 Xinran："Gold 至今没在 Databricks 上跑过"；12/5 Frank 请她当天先跑 Bronze→Silver（CLO-54）。12/5 Snowflake 里没有任何 `GOLD_*` 表（只读查询）。Bronze、Silver 在 Databricks 上跑过没有，12/5 没能核对，所以图上只写"Gold not run yet" |
| Snowflake RAW | 原样落地：SEC 各表、id_map、Cloud SQL 镜像、股价快照、（以后的）Gold | `RAN IN CLOUD` | 01 / 04 / 同步都跑过；10 还没跑 |
| Snowflake STAGING | 类型转换、去重，每张表只有一个来源（Form 3/4/5 来自 `RAW.CLOUDSQL_*`） | `RAN IN CLOUD` | `02_staging.sql`，CLO-61（Done） |
| Snowflake MART | star schema（SCD2 维度、事实表、桥表）+ 2×2 信号 | `RAN IN CLOUD` | `05_mart.sql`（CLO-61、CLO-62）、`06_signal_quarter.sql`；最后一次跑 05 是 11/30 23:02 UTC（`ACCOUNT_USAGE.QUERY_HISTORY`，12/5 只读查询） |
| Snowflake OPS | 证明数字对：对账（07）、数据测试（15）、同步日志 | `RAN IN CLOUD` | `OPS.RECON_CHECK` 12/5 只读查询：最新一批 2026-12-02 07:50 UTC 626 项（617 MATCH / 9 DIFF）；Form 4 三方对账 2026-11-30 22:53 UTC 648 项全 MATCH（CLO-68） |
| Marketplace prices | 日频股价，Snowflake share；一次运行用到的那段复制进 `RAW.PRICE_SNAPSHOT`，带 `snapshot_date` | `RAN IN CLOUD` | `04_price_snapshot.sql`（CLO-60）；现在只有 2026-11-27 一份快照，覆盖 2025-07-01 起 |
| Backtest（11 → 12） | 2018Q1–2025Q3 每季每家公司的 2×2 格子和超额收益（`MART.BACKTEST_EVENT`、`MART.EVENT_RETURN`），12 出报告 | `IN PROGRESS` | `11_backtest.sql`、`12_backtest_report.sql` 只在 draft PR #56（CLO-72），不在 main；Snowflake 里还没有 `BACKTEST_*` 表（12/5 只读查询） |
| Streamlit app | 2×2 格子 A 的公司、公司时间线；页面上每个数旁边列出算它的 SQL | `LOCAL ONLY` | `app/README.md` 的 "Run it locally"；用只读角色 `AGENT` |
| Claude + MCP | 用自然语言提问，三个只读工具查 MART | `LOCAL ONLY` | `mcp/README.md`："A local MCP server (stdio)"；`AGENT` 角色、关掉 secondary roles |

## 每条线是什么

| # | 从 → 到 | 流的是什么 | 格式 | 批量 / 实时 | 频率 | 谁产出（程序 / job） | 状态 |
|---|---|---|---|---|---|---|---|
| 1 | SEC EDGAR → GCS `raw/` | Form 3/4/5（每季度一期）、13F（每 3 个月一期）、FSN（每月一期）的数据集，以及 companyfacts 和 ticker 文件的每日快照 | zip、JSON，原样存，不改 | 批量 | 数据集：SEC 发新一期以后手动跑；每日快照：本机 launchd 每天 19:00 触发（`docs/data_sources.md` 的 companyfacts 一节） | `ingestion/sec_download.py`（CLO-33 到 CLO-36），从笔记本跑 | `LOCAL ONLY` |
| 2 | GCS `raw/` → GCS `staged/` | 把 zip 里每张表拆成 Snowflake 能 COPY 的文件 | zip → gzip TSV，SEC 原列名 | 批量 | 每次有新的 raw 文件时手动跑 | `ingestion/sec_stage.py`（CLO-37） | `LOCAL ONLY` |
| 3 | id_map → GCS `staged/id_map/<季度>/` | CUSIP → 发行公司 CIK → 当时的 ticker | CSV（`id_map_v1_<季度>.csv`） | 批量 | 每个季度 build 完以后手动上传（`ingestion/id_map/README.md`） | `ingestion/id_map/`（CLO-49、CLO-50、CLO-120） | `LOCAL ONLY` |
| 4 | SEC → Cloud Run `form4-poll` | 新交的 Form 4 / 4/A | Atom feed（`owner=only`），再取每份申报的 XML | 准实时 | 每 5 分钟（Scheduler `form4-poll-every-5min`）；12/1 21:50 → 12/2 03:15 UTC 开着，现在 PAUSED | `ingestion/form4/poll.py`（CLO-43，PR #47） | `RAN · PAUSED` |
| 5 | GCS `raw/form345/` → Cloud Run `form4-load-dataset` | Form 3/4/5 历史，`<季度>_form345.zip` | zip（TSV，CSV 式引号），整个读进内存 | 批量 | 手动；7 个任务按 `CLOUD_RUN_TASK_INDEX` 分季度 | `ingestion/form4/load_dataset.py`（CLO-47、CLO-114，PR #48、#60） | `RAN IN CLOUD`（11/30） |
| 6 | Cloud Run → Cloud SQL `ops` | 解析后的申报：filing、申报人、交易行、脚注 | 表里的行，一份申报一个 transaction | 跟着 4 / 5 | 跟着 4 / 5 | `ingestion/form4/parser.py`（CLO-41）+ `load.py`（CLO-42） | `RAN IN CLOUD` |
| 7 | Cloud SQL → Snowflake `RAW.CLOUDSQL_*` | 有变化的申报，连同它的子表 | MERGE；watermark 是 `filing.updated_at_utc`，往回多读 5 分钟 | 增量，批量 | 手动（还没有定时） | `ingestion/sync/cloudsql_to_snowflake.py`（CLO-47，PR #48），从笔记本跑 | `LOCAL ONLY`（最后 12/2） |
| 8 | GCS `staged/` → Snowflake RAW | SEC 各表和 id_map | gzip TSV、CSV，经 external stage + COPY | 批量 | 每次加载手动跑 | `snowflake/01_raw_copy.sql`（CLO-59、CLO-61） | `RAN IN CLOUD` |
| 9 | Marketplace → `RAW.PRICE_SNAPSHOT` | 日频股价（含 SPY） | Snowflake share，本身不复制数据；快照是复制出来的一份，带 `snapshot_date` | 批量 | 每次跑快照脚本 | `snowflake/04_price_snapshot.sql`（CLO-60） | `RAN IN CLOUD` |
| 10 | GCS `staged/13f/` → Databricks Bronze（→ Silver → Gold） | 13F 的 staged 表 | gzip TSV，先用 Python 客户端下载到 UC volume，再用 Spark 读，写成 Delta | 批量 | 每次跑 notebook | `spark/01_bronze_13f.py` → `02_silver_13f.py` → `03_gold_13f.py`（CLO-52 到 CLO-54） | `IN PROGRESS` |
| 11 | Databricks → GCS `gold/` | Gold 的两张表（`thirteenf_holders_by_cusip`、`thirteenf_fund_buying`），以及每次运行的 manifest | Parquet + CSV；每次运行写一个新目录 `run_id=<UTC 时间>` | 批量 | 每次发布 | `spark/04_publish_gold.py`（CLO-56） | `IN PROGRESS` |
| 12 | GCS `gold/` → Snowflake `RAW.GOLD_13F_*` → `STAGING.GOLD_13F_*` | 同 11 | Parquet，经同一个 stage + COPY，再按 manifest 对行数 | 批量 | 每次发布 | `snowflake/10_gold_publish.sql`（CLO-56） | `IN PROGRESS` |
| 13 | MART + STAGING Gold → Backtest | 每季候选公司、2×2 格子、入场价、各窗口超额收益 | `MART.BACKTEST_EVENT`、`MART.EVENT_RETURN`，每次整表重建 | 批量 | 每次回测 | `snowflake/11_backtest.sql` → `12_backtest_report.sql`（CLO-72，draft PR #56） | `IN PROGRESS` |
| 14 | MART → Streamlit | 页面上的数，以及算出每个数的 SQL | SQL 查询，用 `AGENT` 只读角色 | 按需 | 打开页面时 | `app/`（CLO-80、CLO-82） | `LOCAL ONLY` |
| 15 | MART → Claude + MCP | 回答问题时调用的只读查询 | SQL，`AGENT` 角色 + 只读 guard，最多 500 行 | 按需 | 提问时 | `mcp/server.py`（CLO-85） | `LOCAL ONLY` |

Snowflake 内部的几步没有单独画线，写在各层的标签上：RAW → STAGING 是 `02_staging.sql`，STAGING → MART 是 `05_mart.sql`，信号是 `06_signal_quarter.sql`，对账和数据测试是 `07_recon_checks.sql`、`15_data_tests.sql`，结果写进 OPS。

几条线为什么这样走：

- **11、12 不直接连 Snowflake。** Databricks Free Edition 连不上 Snowflake（account 域名解析失败，CLO-51），所以 Gold 先写成 Parquet 放进 GCS 的 `gold/`，再由 Snowflake 用 8 那个 stage COPY 进来（`docs/gold_13f_fund_buying.md` 第 8.5 节）。
- **7 写进 RAW 而不是 STAGING。** 同步把 Cloud SQL 原样镜像进 `RAW.CLOUDSQL_*`，`snowflake/02_staging.sql` 再从那里建 STAGING（CLO-61）。当初这样分，是因为 02 那时每次都整个重建 STAGING，直接 MERGE 进 STAGING 的行会被冲掉（CLO-47）。
- **6 和 7 是 OLTP → OLAP。** Form 4 先进 Cloud SQL（业务库，一份申报一个 transaction），仓库再从业务库建出来（CLO-47 11/23 的决定）。
- **7、8、12 是跨云。** GCS、Cloud SQL 在 GCP us-central1，Snowflake 账号在 AWS us-east-2（CLO-65）。数据从 GCP 出到 AWS 要付出口流量费，按要进 Snowflake 的量，Frank 估计一两美元，从 GCP 额度里扣（CLO-65，11/23）。
- **9 是 share 加快照。** 共享表本身不复制数据，但复权价会被追溯修改，所以要把一次运行用到的那段存一份进 RAW，结果才能重现（`docs/data_model.md` 的"存快照"那条）。

## 数字的出处

- Cloud Storage 框里的 `50.4 GB raw (Nov 24)`：bucket 里 `raw/` 下所有对象的大小加起来，50,354,775,055 字节，11/24 用 ADC 和 `google-cloud-storage` 逐个对象加总。连 `staged/` 等前缀在内，整个 bucket 是 54.28 GB。12/5 没有重新量（gcloud 认证过期），所以图上保留日期。
- Cloud SQL 框的 `1.81M Form 3/4/5 filings, 2017Q1–2025Q4` 和 `+ 317 live`：CLO-47 12/2 的同步结果表，filing 1,813,088 = dataset 1,812,771 + live 317。
- poller 的"~5 h"：Scheduler 12/1 21:50 UTC 开始，12/2 03:15 UTC 暂停（CLO-47 12/2）。
- OPS 框的 626 和 648：`SELECT checked_at_utc, COUNT(*) … FROM OPS.RECON_CHECK GROUP BY 1`，12/5 只读查询。626 项里 9 项 DIFF：7 项是 317 份 live 申报还没进 STAGING，1 项 DIM_FUND（05 在 13F 扩到 54 期以后没重跑），1 项是已知的 SPY 2025-04-14 缺一天。
