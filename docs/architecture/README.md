# docs/architecture

架构图（CLO-92），以及图上每条线代表什么（CLO-113，11/18 check-in 时老师的反馈）。

| 文件 | 是什么 |
|---|---|
| `architecture_v2.svg` / `.png` | 现在用的版本（11/21）。线旁边的编号 1–12 对应下面"每条线是什么"那张表的行。PNG 是 3840×2160（16:9），给 slides 用 |
| `architecture_checkin.svg` / `.png` | 11/18 check-in 课上用的那一版，原样保留。用 commit `8b5071e` 的 `make_arch.py` 重新生成，SVG 和这份逐字节相同 |
| `make_arch.py` | 画 v2 的脚本，只用 Python 标准库。重新生成 SVG 和 PNG 的命令写在文件开头的 docstring 里 |

## 怎么重新生成

```bash
python3 docs/architecture/make_arch.py docs/architecture/architecture_v2.svg
```

PNG 用 docstring 里的 Chrome headless 命令，按 2 倍截 SVG。

**图上的编号就是下面这张表的行号。** 改了线（加线、删线、改走向），这张表要一起改；反过来也一样。

## 图例

- 框的状态：BUILT 是已经建好，PARTLY BUILT 是建了一部分，PLANNED 是还没建。每个框为什么标成这样，依据写在 Linear CLO-92 的评论里。
- 线：粉色实线是已经跑通过（2025Q3 那一次），灰色虚线是 12/11 前要建的，蓝色点线是 Snowflake share。
- 线旁边的短标注写的是"流的是什么 · 批量还是实时"。格式、频率和由哪个程序产出，看下面的表。
- Cloud Storage 框里的 `50.4 GB raw (Nov 24)`：bucket 里 `raw/` 下所有对象的大小加起来，50,354,775,055 字节，11/24 用 ADC 和 `google-cloud-storage` 逐个对象加总。连 `staged/` 等前缀在内，整个 bucket 是 54.28 GB。check-in 版的 34.6 GB（11/13）是同一种量法，和 `docs/data_sources.md` 的 34,634,432,286 字节一致；多出来的 15,720,342,769 字节全部是 11/14 以后每天的 companyfacts 和 ticker 快照（`raw/daily/`，33 个文件）。

## 每条线是什么

| # | 从 → 到 | 流的是什么 | 格式 | 批量 / 实时 | 频率 | 谁产出（程序） | 现在的状态 |
|---|---|---|---|---|---|---|---|
| 1 | SEC EDGAR → GCS `raw/` | Form 3/4/5（每季度一期）、13F（每 3 个月一期）、FSN（每月一期）的数据集，以及 companyfacts 和 ticker 文件的每日快照 | zip、JSON，原样存，不改 | 批量 | 数据集：SEC 发新一期以后手动跑；每日快照：本机 launchd 每天 19:00 触发（`docs/data_sources.md` 的 companyfacts 一节） | `ingestion/sec_download.py`（CLO-33 到 CLO-36） | 跑过 |
| 2 | id_map → GCS `staged/id_map/<季度>/` | CUSIP → 发行公司 CIK → 当时的 ticker | CSV（`id_map_v1_<季度>.csv`） | 批量 | 每个季度 build 完以后手动上传（`ingestion/id_map/README.md`） | `ingestion/id_map/`（CLO-49） | 跑过（2025Q3） |
| 3 | SEC → Cloud Run `form4-poll` | 新交的 Form 4 / 4/A | Atom feed（`owner=only`），再取每份申报的 XML | 准实时 | 每 5 分钟一次；另有每天 07:00（纽约时间）读 daily index 补漏 | `ingestion/form4/poll.py`（CLO-43，PR #47） | 待建：本地测过，还没部署 |
| 4 | Cloud Run → Cloud SQL `ops` | 解析后的申报：filing、申报人、交易行、脚注 | 表里的行，一份申报一个 transaction | 准实时 | 每 5 分钟（和 3 是同一次运行） | `ingestion/form4/parser.py`（CLO-41）+ `load.py`（CLO-42） | 待建 |
| 5 | GCS → Cloud SQL `ops` | Form 4 的历史，来自 SEC 数据集里的 `<季度>_form345.zip` | TSV → 表里的行 | 批量 | 每个季度手动跑一次 | Cloud Run Job `form4-load-dataset`（CLO-47，PR #48） | 待建 |
| 6 | Cloud SQL → Snowflake `RAW.CLOUDSQL_*` | 有变化的申报，连同它的子表 | MERGE；watermark 是 `filing.updated_at_utc` | 增量，批量 | 还没定 | `ingestion/sync/cloudsql_to_snowflake.py`（CLO-47，PR #48） | 待建 |
| 7 | GCS → Snowflake RAW | `staged/` 里的 SEC 各表和 id_map；以后还有 `gold/` 里的 Gold 表 | gzip TSV、CSV；Gold 是 Parquet。都经 external stage + COPY | 批量 | 每次加载手动跑 | `snowflake/01_raw_copy.sql`（CLO-59）；Gold 用 `snowflake/10_gold_publish.sql`（CLO-56，PR #53） | 跑过（2025Q3）；Gold 部分待建 |
| 8 | GCS → Databricks | 13F 的 staged 表，FSN 的数据集 | gzip TSV、zip。先用 Python 客户端下载到 UC volume，再用 Spark 读 | 批量 | 每次跑 notebook | `spark/01_bronze_13f.py`（CLO-52，PR #50）；FSN 用 `spark/10_fsn_pit.py`（CLO-55，PR #46） | 待建 |
| 9 | Databricks → GCS `gold/` | Gold 的两张表（`thirteenf_holders_by_cusip`、`thirteenf_fund_buying`），以及每次运行的 manifest | Parquet + CSV；每次运行写一个新目录 `run_id=<UTC 时间>` | 批量 | 每次发布 | `spark/04_publish_gold.py`（CLO-56，PR #53） | 待建 |
| 10 | Marketplace → `RAW.PRICE_SNAPSHOT` | 日频股价（含 SPY） | Snowflake share，本身不复制数据；快照是复制出来的一份，带 `snapshot_date` | 批量 | 每次跑快照脚本 | `snowflake/04_price_snapshot.sql`（CLO-60） | 跑过（2025-07-01 起的一段） |
| 11 | MART → Streamlit | 页面上的数，以及算出每个数的 SQL | SQL 查询，用 `AGENT` 只读角色 | 按需 | 打开页面时 | `app/`（CLO-80） | 跑过（本地） |
| 12 | MART → Claude + MCP | 回答问题时调用的只读查询 | SQL，只读角色 | 按需 | 提问时 | MCP server（CLO-85） | 待建 |

几条线为什么这样走：

- **9 不直接连 Snowflake。** Databricks Free Edition 连不上 Snowflake（account 域名解析失败，CLO-51），所以 Gold 先写成 Parquet 放进 GCS 的 `gold/`，再由 Snowflake 用 7 那个 stage COPY 进来。
- **6 写进 RAW 而不是 STAGING。** 同步把 Cloud SQL 原样镜像进 `RAW.CLOUDSQL_*`，`snowflake/02_staging.sql` 再从那里 MERGE 进 STAGING（CLO-61）。当初这样分，是因为 02 那时每次都整个重建 STAGING，直接 MERGE 进 STAGING 的行会被冲掉（CLO-47）。
- **6 和 7 是跨云。** GCS、Cloud SQL 在 GCP us-central1，Snowflake 账号在 AWS us-east-2（CLO-65）。数据从 GCP 出到 AWS 要付出口流量费，按要进 Snowflake 的量，Frank 估计一两美元，从 GCP 额度里扣（CLO-65，11/23）。
- **10 是 share 加快照。** 共享表本身不复制数据，但复权价会被追溯修改，所以要把一次运行用到的那段存一份进 RAW，结果才能重现（`docs/data_model.md` 的"存快照"那条）。
