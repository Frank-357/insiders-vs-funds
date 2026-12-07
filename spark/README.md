# spark/

Databricks（PySpark）的 notebook 和作业。

## 目录怎么分

| 放什么 | 在哪 | 测试和 lint |
|---|---|---|
| notebook | `spark/NN_*.py`（Databricks 源码格式，第一行 `# Databricks notebook source`） | 不进 pytest、不进 ruff：它们用 `spark` / `dbutils` / `display` 这些只有集群上才有的全局名 |
| notebook 调用的逻辑 | `spark/jobs/` | 普通 Python，照常 lint 和测试 |
| 这些逻辑的测试 | `spark/tests/` | `python -m pytest spark/tests` |

规矩（CLO-52 定）：**能不靠集群判断的事，都写进 `spark/jobs/`**。notebook 里只留 Databricks 特有的胶水——widget、`dbutils.secrets`、从 GCS 下载。这样路径怎么拼、加载哪些季度、行数对不对，本地 pytest 就能查出来，不用每次都起一个 workspace。

notebook 存成 `.py` 源码格式，diff 里只有代码、没有输出。提交前清掉输出。

## 怎么在自己的 workspace 里用（Free Edition 不能共用，每人一个）

1. 注册 Databricks Free Edition（<https://www.databricks.com/learn/free-edition>）。
2. 左边 **Workspace** → 创建 **Git folder**，URL 填 `https://github.com/Frank-357/insiders-vs-funds`。第一次要在 Databricks 里关联自己的 GitHub 账号。
3. 打开 `spark/00_smoke_test.py`，计算资源选 **Serverless**，运行。输出 `id` 一列，值 0 到 9，就算通了。

改 notebook 时在自己的 branch 上改，通过 Git folder 里的 Git 菜单 commit / push，开 PR 的规则和别的代码一样（见 `docs/WORKFLOW.md`）。

> 第 2 步的界面是按 Databricks 文档写的，还没有另外三人实际走过一遍。谁走通或卡住了，请在 CLO-29 下说一声，这里再改。

## 读 GCS 要先配凭证（每人一次）

CLO-51 的结论：serverless **不能**配 `gs://` connector，也**连不上 Snowflake**（account 域名 DNS 失败）。所以读 GCS 走 Python 客户端下载到 UC volume，再用 Spark 读 volume。

1. 找 Frank 要 service account `databricks-gcs` 的一把 key。
2. `databricks secrets create-scope team6`
3. `databricks secrets put-secret team6 gcs-sa-key`，把 JSON 内容存进去。
4. 删掉本地那个 JSON 文件。

key 不进 repo、不进 notebook、不经过聊天记录（`CLAUDE.md` 的"密钥"一节）。bucket 名不是密钥但也不写进代码：填 notebook 的 `bucket` widget，或者在同一个 scope 里存一个 `gcs-bucket`。值在 Linear CLO-27 的评论里。

## notebook

### `00_smoke_test.py`

最小测试，确认能连上 Serverless（CLO-29）。

### `01_bronze_13f.py` · Bronze：13F 原始表存成 Delta（CLO-52）

把 `staged/13f/<period>/<表名>.tsv.gz` 原样读进 Delta，加上四列加载信息。

| widget | 默认 | 说明 |
|---|---|---|
| `catalog` / `schema` / `volume` | `workspace` / `bronze` / `staged13f` | Delta 表写到 `<catalog>.<schema>.thirteenf_<表名>`，文件落在 `/Volumes/<catalog>/<schema>/<volume>/<period>/` |
| `bucket` | 空 | 空就去 `team6/gcs-bucket` 这个 secret 里取 |
| `periods` | 空 | 逗号分隔；空 = manifest 里有的所有季度 |
| `tables` | `bronze` | `bronze` = CLO-52 要的 4 张（COVERPAGE、INFOTABLE、SUBMISSION、SUMMARYPAGE）；`all` = 连 OTHERMANAGER、OTHERMANAGER2、SIGNATURE 一共 7 张 |
| `dry_run` | `false` | `true` 只打印计划表（每张表的 GCS 对象、volume 路径、Delta 表名、manifest 行数）就退出 |

几个会咬人的地方，都在 `spark/jobs/bronze_13f.py` 里有注释和测试：

- **volume 里按季度分目录**。每个季度的文件名都一样（都叫 `INFOTABLE.tsv.gz`），放平了后一个季度会盖掉前一个。
- **Spark 的 CSV reader 要关掉引号和转义**（`quote=""`、`escape=""`）。理由和 `snowflake/01_raw_copy.sql` 里 `ESCAPE_UNENCLOSED_FIELD = NONE` / `FIELD_OPTIONALLY_ENCLOSED_BY = NONE` 一样（CLO-110）：SEC 的文本里有反斜杠和双引号，按默认值读会把分隔符吞掉，行数就和 manifest 对不上了。
- **可重跑**：表按 `_source_period` 分区，每个季度用 `replaceWhere` 原地替换。直接 `mode("overwrite")` 会把其他 30 个季度删掉。
- **行数对照**是完成标准：拿 `manifests/staged_13f.jsonl` 的 `rows` 字段按（季度，表）逐个比，有一条 DIFF 就抛错。不是比整张表的总行数——那样"一个季度载了两遍、另一个没载"也会显示通过。

### `02_silver_13f.py` · Silver：清洗 13F（CLO-53）

读 Bronze 的 `thirteenf_submission` / `thirteenf_coverpage` / `thirteenf_infotable`，写两张 Silver 表：`<catalog>.silver.thirteenf_filing`（一行 = 一份申报，带更正版规则算出来的角色）和 `<catalog>.silver.thirteenf_holding`（一行 = 一行 INFOTABLE，清洗过）。两张都按 `quarter` 分区。

| widget | 默认 | 说明 |
|---|---|---|
| `catalog` / `bronze_schema` / `silver_schema` | `workspace` / `bronze` / `silver` | 读哪里、写哪里 |
| `periods` | 空 | 逗号分隔的 source period；空 = Bronze 里的全部。**正常跑法是留空**，填了只重建那几个 period，更正版规则可能只看到一个季度的部分申报 |
| `dry_run` | `false` | `true` 只读 SUBMISSION / COVERPAGE、打印每个季度的申报数和更正版分布就退出，不写表 |

四条清洗规则（VALUE 单位按申报日在 2023-01-03 换算、更正版 base + 追加、CUSIP 9 位大写、SH/PRN 和 put/call）全部写在 [`docs/silver_13f_rules.md`](../docs/silver_13f_rules.md)，逻辑在 `spark/jobs/silver_13f.py`，测试在 `spark/tests/test_silver_13f.py`。

几个会咬人的地方：

- **Silver 不删行**。期权、PRN、被替换的更正版都留着，只打标记，所以行数必须和 Bronze 逐表相等（notebook 最后一段检查这个）。要筛行用 `is_effective` + `is_stock_holding`。
- **`is_effective` 不是信号口径**。Silver 的更正版规则看的是 Bronze 里的全部申报（`as_of=None`）；"基金在买"要的是事件日当时公开的那些，CLO-54 得自己带事件日再调一次 `resolve_amendments`。
- **规则都在纯 Python 里，不是 Spark 表达式**。申报只有 40 万行、不同的 CUSIP 只有几十万个，所以这两份小输入在 driver 上算完再 broadcast 回 1.2 亿行的 INFOTABLE。这样规则只有一份实现，本地 pytest 就能覆盖，不会和 Snowflake 的口径悄悄分叉。

### `03_gold_13f.py` · Gold：三方 join + 持有基金数增长分位（CLO-54）

读 Silver，join `id_map`（CLO-49，一个季度一个 CSV 在 GCS 上），写两张 Gold 表加一张运行日志：`<catalog>.gold.thirteenf_holders_by_cusip`（一行 = 一个季度一个 CUSIP）、`thirteenf_fund_buying`（一行 = 一个季度一个发行公司 CIK）、`run_log`（append）。前两张按 `quarter` 分区。

| widget | 默认 | 说明 |
|---|---|---|
| `catalog` / `silver_schema` / `gold_schema` | `workspace` / `silver` / `gold` | 读哪里、写哪里 |
| `volume` | `idmap` | id_map CSV 下载到 `/Volumes/<catalog>/<gold_schema>/<volume>/<季度>/` |
| `bucket` | 空 | 空就取 `team6/gcs-bucket` 这个 secret |
| `quarters` | 空 | 逗号分隔；空 = Silver 里有、且 GCS 上有 id_map 的全部季度 |
| `dry_run` | `false` | `true` 只打印每个季度的事件日、顺延与否、id_map 路径就退出 |

规则全部写在 [`docs/gold_13f_fund_buying.md`](../docs/gold_13f_fund_buying.md)。几个会咬人的地方：

- **事件日要重算更正版**。Silver 的 `is_effective` 用的是 `as_of=None`，直接拿来当信号口径就是偷看未来。这个 notebook 把 `silver.thirteenf_filing` 整张读回来，按每个季度的事件日（季度末 + 45 天，顺延）重新调一次 `resolve_amendments`。重算要读**全部**季度，哪怕只重建一两个。
- **`is_fund_buying_lakehouse` 不是最终信号**。spec 第 2 节的 universe 有五个条件，Databricks 只能判断三个——Form 4 在 Cloud SQL、股价在 Snowflake。所以这一层排的分位是真 universe 的超集，列名带 `_lakehouse` 后缀，最终信号由 Snowflake 重算。
- **分位用 `percentile` 不用 `percentile_approx`**，判定是"严格大于"。持有基金数是整数，并列很多，`NTILE` / `PERCENT_RANK` 会把并列组随机切开。
- **两个季度按 CIK 配对，不按 CUSIP 配对**。反向拆股会换 CUSIP，按 CUSIP 配会读成 −100%。

### `04_publish_gold.py` · 把 Gold 发布到 GCS 给 Snowflake 读（CLO-56）

把 Gold 两张表写成 Parquet 传到 `gs://<bucket>/gold/<表名>/run_id=<时间戳>/`，再写一份 manifest 到 `gold/_manifests/`。Snowflake 那边由 [`snowflake/10_gold_publish.sql`](../snowflake/10_gold_publish.sql) 读，notebook 最后一格会把带上本次 run id 的命令打出来。

| widget | 默认 | 说明 |
|---|---|---|
| `catalog` / `gold_schema` | `workspace` / `gold` | 读哪里 |
| `volume` | `publish` | Parquet 先落 `/Volumes/<catalog>/<gold_schema>/publish/` |
| `bucket` | 空 | 空就取 `team6/gcs-bucket` 这个 secret |
| `stage` | `INSIDERS.RAW.GCS_RAW` | 只影响最后打印的 SQL |
| `dry_run` | `false` | `true` 只打印表名、行数和本次 run id 就退出，不写不传 |

**第一次跑之前**：除了 CLO-52 要的 `team6/gcs-sa-key`，还要找 Frank 给 `databricks-gcs` 加 `gold/` 前缀的写权限（`roles/storage.objectCreator` + IAM condition）。

几个会咬人的地方：

- **serverless 不能写 `gs://`**，和不能读一样。所以 Spark 写进 volume、再用 Python 客户端上传，是 CLO-52 读路径的反向。
- **`objectCreator` 不能覆盖**，所以 run id 用的是 UTC 时间戳不是日期（同一天跑两次不能撞路径），而且全程不删不改任何对象。上传前会先 `blob.exists()` 挡一道。
- **"可重跑"在 Snowflake 那边兑现**：RAW append 保留每次运行（lineage），STAGING 只取 `MAX(_run_id)`，所以跑第二遍 STAGING 行数不变。
- **不用新建 storage integration 或新 stage**：`00_setup.sql` 的 `STORAGE_ALLOWED_LOCATIONS` 和 stage URL 都是整个 bucket，`gold/` 本来就在里面。

本地跑测试（不需要 Spark，也不需要 Databricks）：

```
python -m pytest spark/tests -q
```

### `10_fsn_pit.py` · FSN → 按时间点的财报值（CLO-55）

FSN 的 `sub` + `num` → Bronze / Silver / Gold。`gold_fundamental_pit` 每个版本一行（`version_no` / `n_versions` / `is_first_report`），主键 `(cik, tag, ddate, qtrs, adsh)`。SQL 在 `spark/fsn_pit_sql.py`，本地用 sqlite 测：`python -m pytest ingestion/tests/test_fsn_pit_sql.py -q`。

需要上面"读 GCS 要先配凭证"那一步的 `team6` / `gcs-sa-key`；`bucket` 填 widget 或用 `team6/gcs-bucket`。
