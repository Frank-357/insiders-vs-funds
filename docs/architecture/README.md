# docs/architecture

架构图（CLO-92），以及图上每条线代表什么（CLO-113，11/18 check-in 时老师的反馈："You've got a lot of lines on that map. Be ready to explain every one, and show how data gets into GCS." "Name what each layer does"）。

| 文件 | 是什么 |
|---|---|
| `architecture_v3_2.svg` / `.png` | 现在用的版本（v3.2，12/6 晚），按 12/6 正式版 Gold 发布以后的真实状态画。版面、配色、编号和 v3、v3.1 一样，只改了状态和标签：Databricks 和线 10–12 从"12/5 跑过一次临时版"改成"12/6 从 `main` 跑的正式版"（RUN_ID `20261206T191043Z`）；回测（线 13）12/6 用正式版 Gold 在 Snowflake 上跑过，从 `IN PROGRESS` 改成 `RAN IN CLOUD`。12/6 晚数据冻结后只改了线 13 的标签：PR #105 合并时（commit `929c1bf`）是 "Dec 6 · draft PR #56"，现在是 "Dec 6 · v6 · on main"（#56 已合并，回测按 signals.yaml v6 重跑），图上别的地方没动（CLO-97）。线旁边的编号 1–15 对应下面"每条线是什么"那张表的行；框和线的颜色是状态，对应"组件和状态"那张表。PNG 是 3840×2160（16:9），给 slides 用 |
| `architecture_v3_1.svg` / `.png` | 12/6 上午用的版本，原样保留。用 commit `5f55f1b` 的 `make_arch.py` 重新生成，SVG 和这份逐字节相同；它的两张表见 commit `5f55f1b` 的这份 README。当时按 12/6 上午的真实状态画。版面、配色、编号和 v3 一样，只改了状态和标签，另外 Streamlit 外面加了一个 "GCP · Cloud Run" 虚线小框：Cloud SQL → Snowflake 同步（线 7）和 Streamlit app（线 14）上了 Cloud Run，Databricks 的 13F Bronze → Silver → Gold 和 Gold 发布（线 10–12）12/5 跑过一次临时版。线旁边的编号 1–15 对应下面"每条线是什么"那张表的行；框和线的颜色是状态，对应"组件和状态"那张表。PNG 是 3840×2160（16:9），给 slides 用 |
| `architecture_v3.svg` / `.png` | 12/5 用的版本，原样保留（按 12/5 main `d26ce3a` 的状态画）。用 commit `6939343` 的 `make_arch.py` 重新生成，SVG 和这份逐字节相同。它的两张表见 commit `19d94ba` 的这份 README |
| `architecture_v2.svg` / `.png` | 11/21–11/26 用的版本，原样保留。用 commit `c2944e6` 的 `make_arch.py` 重新生成，SVG 和这份逐字节相同。它的线表（编号 1–12）见 commit `faeb9fa` 的这份 README |
| `architecture_checkin.svg` / `.png` | 11/18 check-in 课上用的那一版，原样保留。用 commit `8b5071e` 的 `make_arch.py` 重新生成，SVG 和这份逐字节相同 |
| `make_arch.py` | 画 v3.2 的脚本，只用 Python 标准库。重新生成 SVG 和 PNG 的命令写在文件开头的 docstring 里 |

## 怎么重新生成

```bash
python3 docs/architecture/make_arch.py docs/architecture/architecture_v3_2.svg
```

PNG 用 docstring 里的 Chrome headless 命令，按 2 倍截 SVG。

**图上的编号就是下面线表的行号，颜色就是组件表的"状态"。** 改了线或状态，两张表要一起改；反过来也一样。

## 图例：四种状态

颜色同时用在框的标签、Cloud Run 每个 job 前面的圆点和线上；线型也不同，黑白打印也分得出来。

| 图上 | 意思 | 线型 |
|---|---|---|
| `RAN IN CLOUD`（绿） | 在云上的服务里跑过（Cloud Run、Cloud SQL、GCS、Databricks、Snowflake）。只说明跑过，不说明有定时：同步是手动执行的，13F 的 Gold 和回测都是手动跑的，标签上都写明了 | 实线 |
| `RAN · PAUSED`（黄） | 在云上跑过，之后有意停了。12/6 只有 poller 是这样：12/1 开了约 5 小时，已暂停 | 长虚线 |
| `LOCAL ONLY`（蓝） | 到现在只从某个人的笔记本上跑。它可能读写云上的服务，但程序本身不在云上 | 点线 |
| `IN PROGRESS`（灰） | 代码已合进 main 或在 PR 里，还没真跑过（拿临时数据试跑不算，见 Backtest 那行） | 短虚线 |

## 组件和状态

> 这张表、下面的线表和图（v3.2）都是 12/6 晚数据冻结后的状态，"依据"里写了每一项是怎么查的、哪天查的。冻结（Frank 定在 12/6 晚，不等原计划的 12/8）以后改过的是回测（PR #56 已合并、门槛 20 / signals.yaml v6）和 OPS 的检查批次（CLO-124 重核，`docs/results/reconciliation.md`），其余各行是 12/6 下午（芝加哥 15:00 前后）查的。

| 组件 | 这一层做什么 | 状态 | 依据 |
|---|---|---|---|
| SEC EDGAR | 数据源：Form 3/4/5、13F、FSN 数据集，实时 Form 4 Atom feed；公共领域，免费 | —（外部） | `docs/data_sources.md` |
| id_map | CUSIP → 发行公司 CIK → 当时的 ticker（OpenFIGI + SEC 申报） | `LOCAL ONLY` | 在本机 build，再手动上传到 `staged/id_map/<季度>/`（`ingestion/id_map/README.md`）。32 季（2017Q4–2025Q3）的 v2 重建已完成：PR #82、#83 在 12/6（UTC）合并；`STAGING.ID_MAP` 390,543 行、32 季（CLO-120；12/6 只读查询） |
| Cloud Storage | landing zone：`raw/` 放 SEC 原文件，只增不改；`staged/` 放转好的 gzip TSV 和 id_map CSV；`gold/` 放 Databricks 发布的 Gold Parquet 和 manifest | `RAN IN CLOUD` | 50.4 GB 是 11/24 量的 `raw/`（见下面"数字的出处"）；`gold/` 现在有两个 run：`gold/_manifests/`、`gold/thirteenf_fund_buying/`、`gold/thirteenf_holders_by_cusip/` 下各有 `run_id=20261205T230645Z/`（12/5 临时版）和 `run_id=20261206T191043Z/`（12/6 正式版）（12/6 `gcloud storage ls`）。只增不删：临时版留着当 lineage |
| Cloud Run Job `form4-load-dataset` | 把 `raw/form345/` 里的季度 zip 解析后写进 Cloud SQL（历史，`source='dataset'`） | `RAN IN CLOUD` | CLO-114 11/30：execution `form4-load-dataset-dczv8`，7 个任务，2017q1–2025q4 共 36 季、1,812,771 份，324 项对账 diff 0 |
| Cloud Run Job `form4-poll` | 每 5 分钟拉一次 Atom feed，库里没有的 Form 4 / 4/A 解析后写进 Cloud SQL（`source='live'`） | `RAN · PAUSED` | CLO-47 12/2：Scheduler `form4-poll-every-5min` 12/1 21:50 → 12/2 03:10 UTC 触发 65 次，全部成功；03:15 UTC（22:15 ET）暂停，没删。12/6 `gcloud scheduler jobs list`：仍是 `PAUSED`，这是 project 里唯一的 Scheduler job；`form4-poll` 最后一次 execution 是 12/2 03:11 UTC（`gcloud run jobs list`） |
| Cloud Run Job `form4-backfill` | 每天 07:00（纽约）读前一天的 daily index，把 feed 漏掉的补上 | `IN PROGRESS`（写好了，没部署） | `deploy/poller/deploy.sh:93`（job）、`:112`（Scheduler `form4-backfill-daily`）有定义；CLO-47 12/2 遗留第 2 条："`form4-backfill` 没部署"。12/6 `gcloud run jobs list` 只有 `cloudsql-sync`、`form4-load-dataset`、`form4-poll` 三个 job |
| Cloud SQL `ops`（MySQL） | OLTP：3NF，一份申报一行，申报人、交易行、脚注各自一张表 | `RAN IN CLOUD` | CLO-47 12/2：filing 1,813,088 行（dataset 1,812,771 + live 317），7 张表和 Snowflake `RAW.CLOUDSQL_*` 逐表相等 |
| Cloud SQL → Snowflake 同步 | 增量 MERGE 进 `RAW.CLOUDSQL_*`，watermark 是 `filing.updated_at_utc` | `RAN IN CLOUD`（手动触发，没有定时） | 12/6 部署成 Cloud Run Job `cloudsql-sync`（`deploy/sync/`，CLO-47、CLO-127）。12/6 `gcloud run jobs executions list --job=cloudsql-sync`：只有一次 execution `cloudsql-sync-6m9jm`，06:48 → 06:50 UTC，1 个任务成功；对应 `OPS.CLOUDSQL_SYNC_RUN` 最新一行 06:49:49 → 06:50:12 UTC，`status = ok`，23.4 s（12/6 只读查询）。没有定时：project 里唯一的 Scheduler job 是 poller 的。之前 3 次（11/30 两次、12/2 一次）是从本机跑的 |
| Databricks（13F） | lakehouse：Bronze 原样存成 Delta → Silver 清洗（单位、更正版、CUSIP、SH/PRN）→ Gold 持有基金数和增长分位 | `RAN IN CLOUD`（12/6 正式版，从 `main`） | 代码在 main（PR #50–#53、#63、#88）。Databricks Free Edition（serverless，Xinran 自己注册的 workspace）。12/5 Xinran 从 Bronze 跑到 Gold 并发布了一次临时版（RUN_ID `20261205T230645Z`，用的是 PR #88 合并前的 branch 和旧 id_map）。12/6 她从 main `0bd509a` 重跑 03 + 04（Bronze、Silver 没动），发布正式版 RUN_ID `20261206T191043Z`：03 用了 936 秒，04 用了 62 秒；和临时版逐行比，只有 Tsakos `G9108L173` 的 4 行 ticker 从 TEN 改成 TNP（CLO-54 Xinran 12/6 19:27 UTC 的评论；CLO-54 已 Done）。Snowflake 里的结果见线 12 |
| Snowflake RAW | 原样落地：SEC 各表、id_map、Cloud SQL 镜像、股价快照、Gold | `RAN IN CLOUD` | 01 / 04 / 10 / 同步都跑过。10 跑过两次：12/5 临时版和 12/6 正式版；RAW 两个 run 都留着（`RAW.GOLD_13F_FUND_BUYING` 293,666 行 = 2 × 146,833，`RAW.GOLD_13F_HOLDERS_BY_CUSIP` 1,170,394 行 = 2 × 585,197），`LAST_ALTERED` 是 12/6 19:21 UTC；`STAGING.GOLD_13F_*` 只取最新 run，`_RUN_ID` 只有 `20261206T191043Z` 一个值（12/6 只读查询） |
| Snowflake STAGING | 类型转换、去重，每张表只有一个来源（Form 3/4/5 来自 `RAW.CLOUDSQL_*`） | `RAN IN CLOUD` | `02_staging.sql`，CLO-61（Done） |
| Snowflake MART | star schema（SCD2 维度、事实表、桥表）+ 2×2 信号 | `RAN IN CLOUD` | `05_mart.sql`（CLO-61、CLO-62）、`06_signal_quarter.sql`。12/6 04:00 UTC（芝加哥 12/5 22:00）按 32 季（2017Q4–2025Q3）全量重建：`INFORMATION_SCHEMA.QUERY_HISTORY` 里 05 的建表语句在这时，MART 各表 `LAST_ALTERED` 是 04:02 UTC，`FACT_FUND_HOLDING` 47,941,094 行、32 季（12/6 只读查询）。`SIGNAL_COMPANY_QUARTER` 还是 11/26 的（06 只算了 2025Q3） |
| Snowflake OPS | 证明数字对：对账（07）、数据测试（15）、同步日志、Gold 发布日志 | `RAN IN CLOUD` | 冻结后在同一窗口重跑（CLO-124，`docs/results/reconciliation.md`）：07 最新一批 `checked_at_utc = 2026-12-06 23:44:23.744`，2,031 项，1,976 MATCH / 55 DIFF（54 项是第 7 层 13F summary page，本来就会有 DIFF；1 项是已知的 SPY 缺 2025-04-14），和 06:11 那批逐项相同；Form 4 三方对账 batch `2026-12-06 23:57:57` 648 项全 MATCH（上一次是 11/30 22:53 UTC，CLO-68，逐项相同）；15 77 / 77 PASS。`OPS.GOLD_PUBLISH_LOG` 四行全 MATCH：12/5 23:20 UTC 临时版两行，12/6 19:21 UTC 正式版两行（146,833 / 585,197，12/6 只读查询） |
| Marketplace prices | 日频股价，Snowflake share；一次运行用到的那段复制进 `RAW.PRICE_SNAPSHOT`，带 `snapshot_date` | `RAN IN CLOUD` | `04_price_snapshot.sql`（CLO-60）；12/6 只读查询：两份快照，2026-11-27（覆盖 2025-07-01 起）和 2026-12-06（24,086,692 行，2018-05-01 → 2026-09-04） |
| Backtest（11 → 12） | 2018Q1–2025Q3 每季每家公司的 2×2 格子和超额收益（`MART.BACKTEST_EVENT`、`MART.EVENT_RETURN`），12 出报告 | `RAN IN CLOUD`（12/6，正式版 Gold，signals.yaml v6） | 代码 `11_backtest.sql`、`12_backtest_report.sql` 12/6 随 PR #56 合进 main（`73fd830`）。现在的数是 12/6 21:05–21:08 UTC 用正式版 Gold（`20261206T191043Z`）、signals.yaml v6（空档门槛 20 个交易日，Frank 12/6 定）从 #56 `bc73482`（和 main 上的逐字相同）跑的：第 0 节和输入检查（-20101 至 -20112）全部通过，`BACKTEST_EVENT` 171,831 行（`config_version` 全是 6）、`EVENT_RETURN` 337,425 行，`built_at_utc` 21:06:22 / 21:06:53；`backtest_check.py` 0 行不一致（CLO-72 12/6 21:16 UTC 的评论），冻结后 23:47 UTC 重核仍是 0 行（CLO-124，`docs/results/reconciliation.md` 第 7 节）。显著性检验结果在 `docs/results/backtest_significance.md`（CLO-73）。之前两次（12/6 06:45–07:14 UTC 用临时版 Gold 的试跑、20:26 UTC 门槛 5 的那次）都已被覆盖 |
| Streamlit app | 2×2 格子 A 的公司、公司时间线；页面上每个数旁边列出算它的 SQL | `RAN IN CLOUD` | 12/6 起是 Cloud Run service `insiders-app`（`deploy/app/`，CLO-80）：12/6 `gcloud run services describe` 显示 Ready，service account `streamlit-app`；用只读的 service user（角色 `AGENT`）登录 Snowflake。也能本地跑（`app/README.md` 的 "Run it locally"） |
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
| 7 | Cloud SQL → Snowflake `RAW.CLOUDSQL_*` | 有变化的申报，连同它的子表 | MERGE；watermark 是 `filing.updated_at_utc`，往回多读 5 分钟 | 增量，批量 | 手动执行 Cloud Run Job，没有定时（`deploy/sync/deploy.sh` 设了 `SYNC_SCHEDULE` 才建 Scheduler，现在没设） | `ingestion/sync/cloudsql_to_snowflake.py`（CLO-47，PR #48），12/6 起由 Cloud Run Job `cloudsql-sync` 跑 | `RAN IN CLOUD`（12/6 一次，手动） |
| 8 | GCS `staged/` → Snowflake RAW | SEC 各表和 id_map | gzip TSV、CSV，经 external stage + COPY | 批量 | 每次加载手动跑 | `snowflake/01_raw_copy.sql`（CLO-59、CLO-61） | `RAN IN CLOUD` |
| 9 | Marketplace → `RAW.PRICE_SNAPSHOT` | 日频股价（含 SPY） | Snowflake share，本身不复制数据；快照是复制出来的一份，带 `snapshot_date` | 批量 | 每次跑快照脚本 | `snowflake/04_price_snapshot.sql`（CLO-60） | `RAN IN CLOUD` |
| 10 | GCS `staged/13f/` → Databricks Bronze（→ Silver → Gold） | 13F 的 staged 表 | gzip TSV，先用 Python 客户端下载到 UC volume，再用 Spark 读，写成 Delta | 批量 | 每次跑 notebook | `spark/01_bronze_13f.py` → `02_silver_13f.py` → `03_gold_13f.py`（CLO-52 到 CLO-54） | `RAN IN CLOUD`（12/6 正式版；Bronze、Silver 是 12/5 跑的） |
| 11 | Databricks → GCS `gold/` | Gold 的两张表（`thirteenf_holders_by_cusip`、`thirteenf_fund_buying`），以及每次运行的 manifest | Parquet + CSV；每次运行写一个新目录 `run_id=<UTC 时间>` | 批量 | 每次发布 | `spark/04_publish_gold.py`（CLO-56） | `RAN IN CLOUD`（12/6 正式版 `20261206T191043Z`；12/5 临时版也留着） |
| 12 | GCS `gold/` → Snowflake `RAW.GOLD_13F_*` → `STAGING.GOLD_13F_*` | 同 11 | Parquet，经同一个 stage + COPY，再按 manifest 对行数 | 批量 | 每次发布 | `snowflake/10_gold_publish.sql`（CLO-56） | `RAN IN CLOUD`（12/6 正式版，`GOLD_PUBLISH_LOG` MATCH） |
| 13 | MART + STAGING Gold → Backtest | 每季候选公司、2×2 格子、入场价、各窗口超额收益 | `MART.BACKTEST_EVENT`、`MART.EVENT_RETURN`，每次整表重建 | 批量 | 每次回测 | `snowflake/11_backtest.sql` → `12_backtest_report.sql`（CLO-72，PR #56 已合进 main） | `RAN IN CLOUD`（12/6，用正式版 Gold，signals.yaml v6） |
| 14 | MART → Streamlit | 页面上的数，以及算出每个数的 SQL | SQL 查询，用 `AGENT` 只读角色 | 按需 | 打开页面时 | `app/`（CLO-80、CLO-82），12/6 起跑在 Cloud Run service `insiders-app` 上 | `RAN IN CLOUD` |
| 15 | MART → Claude + MCP | 回答问题时调用的只读查询 | SQL，`AGENT` 角色 + 只读 guard，最多 500 行 | 按需 | 提问时 | `mcp/server.py`（CLO-85） | `LOCAL ONLY` |

Snowflake 内部的几步没有单独画线，写在各层的标签上：RAW → STAGING 是 `02_staging.sql`，STAGING → MART 是 `05_mart.sql`，信号是 `06_signal_quarter.sql`，对账和数据测试是 `07_recon_checks.sql`、`15_data_tests.sql`，结果写进 OPS。

几条线为什么这样走：

- **11、12 不直接连 Snowflake。** Databricks Free Edition 连不上 Snowflake（account 域名解析失败，CLO-51），所以 Gold 先写成 Parquet 放进 GCS 的 `gold/`，再由 Snowflake 用 8 那个 stage COPY 进来（`docs/gold_13f_fund_buying.md` 第 8.5 节）。
- **7 写进 RAW 而不是 STAGING。** 同步把 Cloud SQL 原样镜像进 `RAW.CLOUDSQL_*`，`snowflake/02_staging.sql` 再从那里建 STAGING（CLO-61）。当初这样分，是因为 02 那时每次都整个重建 STAGING，直接 MERGE 进 STAGING 的行会被冲掉（CLO-47）。
- **6 和 7 是 OLTP → OLAP。** Form 4 先进 Cloud SQL（业务库，一份申报一个 transaction），仓库再从业务库建出来（CLO-47 11/23 的决定）。
- **7、8、12 是跨云。** GCS、Cloud SQL 在 GCP us-central1，Snowflake 账号在 AWS us-east-2（CLO-65）。数据从 GCP 出到 AWS 要付出口流量费，按要进 Snowflake 的量，Frank 估计一两美元，从 GCP 额度里扣（CLO-65，11/23）。12/6 起 14 也跨云，方向反过来：app 在 GCP 的 Cloud Run 上，查询结果从 Snowflake（AWS）回到 GCP；只是页面上的查询结果，量很小。图上 Streamlit 的位置没动，外面加了一个和 Google Cloud 大框同样式的虚线小框 "GCP · Cloud Run"，表示它在 GCP 上；线 14 从 Snowflake 框穿进这个小框，和 7、8、12 一样是跨云的画法。
- **9 是 share 加快照。** 共享表本身不复制数据，但复权价会被追溯修改，所以要把一次运行用到的那段存一份进 RAW，结果才能重现（`docs/data_model.md` 的"存快照"那条）。

## 数字的出处

- Cloud Storage 框里的 `50.4 GB raw (Nov 24)`：bucket 里 `raw/` 下所有对象的大小加起来，50,354,775,055 字节，11/24 用 ADC 和 `google-cloud-storage` 逐个对象加总。连 `staged/` 等前缀在内，整个 bucket 是 54.28 GB。12/6 用 `gcloud storage du -s` 复量，`raw/` 是 66,095,925,051 字节（66.1 GB），form345、13f、fsn 三个前缀和 12/5 一样大，增长全在每日快照 `raw/daily/`（34,314,018,387 字节；12/5 的数见 `docs/data_sources.md`）。图上仍写 11/24 的 50.4 GB 并带日期，和主 README "Big data" 那段的主数一致。
- Cloud SQL 框的 `1.81M Form 3/4/5 filings, 2017Q1–2025Q4` 和 `+ 317 live`：CLO-47 12/2 的同步结果表，filing 1,813,088 = dataset 1,812,771 + live 317。
- poller 的"~5 h"：Scheduler 12/1 21:50 UTC 开始，12/2 03:15 UTC 暂停（CLO-47 12/2）。
- OPS 框的 2,031 和 648：`SELECT checked_at_utc, COUNT(*), SUM(IFF(result = 'MATCH', 1, 0)) FROM OPS.RECON_CHECK GROUP BY 1`，12/6 只读查询。最新一批（2026-12-06 23:44:23.744 UTC，冻结后重跑，和 06:11 那批逐项相同）2,031 项里 55 项 DIFF：54 项是第 7 层（13F summary page 和 INFOTABLE 比，两边都是 SEC 原文件，本来就会有 DIFF，见 `snowflake/07_recon_checks.sql` 开头），1 项是已知的 SPY 2025-04-14 缺一天。v3 图上的 626 是 12/2 那一批。648 是 Form 4 三方对账：2026-11-30 22:53 UTC（CLO-68），冻结后 2026-12-06 23:57:57 UTC 重跑，逐项相同。
