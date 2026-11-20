# Gold · 13F 三方 join 和持有基金数增长（CLO-54）

Databricks 上 13F Gold 层的规则书。Silver（CLO-53）的清洗结果进来，出去的是"每只股票每季度有多少家基金持有、比上季度涨了多少、在同季度里排第几分位"。

代码在 [`spark/jobs/gold_13f.py`](../spark/jobs/gold_13f.py)，测试在 [`spark/tests/test_gold_13f.py`](../spark/tests/test_gold_13f.py)，notebook 是 [`spark/03_gold_13f.py`](../spark/03_gold_13f.py)。口径依据是 [`docs/signal_spec.md`](signal_spec.md) 第 2 节（universe）、3.2 节（基金在买）、第 4 节（事件日）。

## 0. 两句话先说清楚

1. **这里的 `is_fund_buying_lakehouse` 不是最终信号。** 原因见第 4 节：spec 第 2 节的 universe 有五个条件，Databricks 只能判断三个。最终信号由 Snowflake 在完整 universe 上重算，Gold 提供它需要的输入（`holders`、`holders_prev`、`holder_growth`），这三列不会变。
2. **更正版在这一层重新算了一遍。** Silver 用的是 `as_of=None`（SEC 后来交的全算），Gold 必须只看事件日当天已经公开的申报。直接拿 Silver 的 `is_effective` 当信号口径就是偷看未来。

## 1. 输入和输出

**输入**

| 来源 | 是什么 |
|---|---|
| `<catalog>.silver.thirteenf_filing` | 一份申报一行，CLO-53 |
| `<catalog>.silver.thirteenf_holding` | 一行 INFOTABLE 原始行，清洗过，CLO-53 |
| `gs://$GCS_BUCKET/staged/id_map/<Q>/id_map_v1_<Q>.csv` | CUSIP → CIK → ticker，一个季度一个文件，CLO-49（上传是手工的，见 `ingestion/id_map/README.md`） |

**输出**（都在 `<catalog>.gold.`）

| 表 | 一行是什么 | 分区 |
|---|---|---|
| `thirteenf_holders_by_cusip` | 一个（季度, CUSIP）：事件日当天有多少家基金持有 | `quarter` |
| `thirteenf_fund_buying` | 一个（季度, 发行公司 CIK）：主 CUSIP、持有数、增长率、80 分位 | `quarter` |
| `run_log` | 一次运行的一个阶段：秒数、行数 | 无（append） |

一个季度要同时具备 Silver 持仓**和** id_map 文件才会被构建。id_map 是手工一个季度一个季度建的，通常是短板，缺的季度 notebook 会打警告跳过，不会写一张只 join 了一半的表。

## 2. 事件日：季度末 + 45 天，顺延

```
event_date(Q) = rollforward(quarter_end(Q) + 45 天)
```

顺延用的是 pandas 的美国联邦假日日历，和 `ingestion/eda/thirteenf_eda.py` 判断 13F 截止日用的是同一套。这套日历**不是** NYSE 日历（它留着哥伦布日和退伍军人节，NYSE 那两天开市；它没有耶稣受难日，NYSE 那天休市），但对 13F 截止日来说两者结果完全一样：2013Q2–2026Q2 每个季度都比过，没有一个截止日会落在两套日历不同的那几天上（涉及的只有 2/14、5/15、8/14、11/14 四个日子）。

2017Q4–2025Q3 里需要顺延的正好是 spec 第 4 节列的 7 个季度：2020Q3、2020Q4、2021Q1、2021Q2、2021Q3、2022Q1、2022Q2。`test_exactly_the_seven_quarters_the_spec_lists_roll` 钉住了这个集合。

**为什么是"当天也算"**：SEC 的 13F 截止日和 spec 的事件日是同一天，截止那天交上来的申报当天就公开了，要算进来。

## 3. 持有基金数

```sql
-- 概念上等价于：
SELECT quarter, cusip, COUNT(DISTINCT fund_cik) AS holders
FROM silver.thirteenf_holding
WHERE is_stock_holding AND cusip_format_ok
  AND accession_number IN (<事件日当天有效的那些申报>)
GROUP BY quarter, cusip
```

三条都来自 spec 3.2：

- **只算股票持仓**：`is_stock_holding`（= `SSHPRNAMTTYPE = 'SH'` 且 `PUTCALL` 为空）。持有看涨 / 看跌期权不等于持有股票。
- **只算事件日当天已公开的申报**：拿 `silver.thirteenf_filing` 重新调一次 `resolve_amendments(filings, as_of={季度: 事件日})`。重算要读**全部**季度的申报，哪怕只重建一两个季度——更正版规则按（机构, 季度）分组，而一个季度的申报散在好几个数据集文件里（53 个季度里 52 个这样，CLO-76）。
- **按机构去重，不是数行数**：同一家机构同一只 CUSIP 可以报好几行（不同投资经理、不同投资权限）。

notebook 第 2 段会打印"Silver 不设截止日时有多少份有效申报、事件日砍掉了多少份"。这个差值是 0 的话，说明截止日没起作用，要查。

## 4. 三方 join 和 universe

`id_map` 把 CUSIP 接到发行公司 CIK（Form 4 那边的键）和 ticker（股价那边的键）上。id_map 一个季度 5–10k 行，持仓一个季度 200–400 万行，所以 id_map 是 **broadcast**，不走 shuffle。

**Databricks 能判断的三个 universe 条件**（spec 第 2 节）：

| 条件 | 怎么判断 |
|---|---|
| 证券类别 | `category = 'common'`；或者 `category = 'unknown'` 且对上了 CIK 且 `TITLEOFCLASS` 不像优先股 / 债券 / 权证 / 基金。**不含 ADR**（D1：ADR 公司的高管不交 Form 4，算进来会全部落进"高管没卖"那组） |
| CUSIP 校验位 | `cusip_check_digit_ok`（D9） |
| 基金数门槛 | 上季度 ≥ 10 家（D2） |

**判断不了的两个**，所以这一层的列名都带 `_lakehouse` 后缀：

1. 发行公司在事件日前 4 个季度内交过 Form 3/4/5 —— 在 Cloud SQL 里。
2. 入场那天有股价 —— 在 Snowflake 的 Marketplace 表里。

所以这里排的分位是在**真 universe 的超集**上排的。故意做成超集：Snowflake 只要往下筛，不用把行加回来。`UNIVERSE_CONDITIONS_NOT_APPLIED` 这个常量把这两条写死在代码里，有测试盯着——哪天它变短了，说明有人把 Form 4 或股价接进来了，列名也该跟着改。

**`TITLEOFCLASS` 怎么判**：按 token 比，不按子串比，否则 `UNITED STATES STL` 会被 `UNIT` 吃掉。`PFD` `PREF` `NOTE` `BOND` `DEBT` `WARRANT` `RIGHT` `ETF` 这几个当词干用（能match `PREFERRED`、`NOTES`），`WT` `UNIT` `FUND` 太短，只match 原词和复数。同一个（季度, CUSIP）下取**出现次数最多**的那个 title（并列按字母序），免得一行错字决定一只证券算不算普通股。

这条规则有两份实现：Python 的 `title_looks_non_common()` 给测试用，Spark 的 `rlike` 正则给逐行判断用。`test_the_regex_and_the_python_rule_agree` 拿一组真实样子的 title 同时跑两边，要求每一个都一致。

## 5. 主 CUSIP、增长率、分位

**主 CUSIP（D10）**：同一个（季度, 发行公司 CIK）下有多个 CUSIP（GOOG / GOOGL）时，取持有基金数最多的那只；并列按 CUSIP 字母序，保证两次运行、以及湖仓两边挑的是同一只。

> **一处 spec 内部不一致，等 Frank 定。** 第 2 节 D10 写的是"取**上季度**持有机构数最多的那只"，3.2 节写的是"本季和上季**各用自己那个季度**的主 CUSIP"。这里按 3.2 实现，因为 3.2 就是定义这个计算的那一段，而且自洽（一个季度的主 CUSIP 不依赖一个可能不存在的季度）。按 D10 实现的话，一家公司在它第一个季度没有主 CUSIP。已在 CLO-54 的评论里提出来。

**增长率**：`holders / holders_prev - 1`，存小数（0.15 就是 +15%）。两个季度**按 CIK 配对，不按 CUSIP 配对**——公司做反向拆股会换 CUSIP，按 CUSIP 配会读成 −100%，被错分到"基金没买"。上季度不存在或为 0 时是 NULL，不是 0、也不是无穷大。

**80 分位**：每个季度在 `in_universe_lakehouse = true` 且增长率非空的行里算 `percentile(holder_growth, 0.8)`，**严格大于**才算"在买"。

- 用 Spark 的 `percentile`（精确），**不用 `percentile_approx`**。信号是"严格大于这个数"，近似值会把股票挪到另一格。
- 不用 `NTILE` / `PERCENT_RANK`。持有基金数是整数，增长率并列非常多（10 → 11 家对每只股票都是 +0.1），这两个函数会把并列组随机切开。
- `percentile_cont()` 在 Python 里也写了一份（线性插值），测试拿已知值钉住，保证和 Snowflake 的 `PERCENTILE_CONT` 是同一个定义。

## 6. 列清单

`thirteenf_holders_by_cusip`（grain：一个季度一个 CUSIP）：

`quarter` · `cusip` · `holders` · `holding_rows` · `value_usd` · `cusip_check_digit_ok` · `title_of_class` · `title_looks_non_common` · `cusip6` · `cik` · `ticker` · `category` · `needs_review` · `in_universe_lakehouse`

`thirteenf_fund_buying`（grain：一个季度一个发行公司 CIK）：

`quarter` · `cik` · `cusip`（本季主 CUSIP）· `ticker` · `category` · `title_of_class` · `holders` · `prev_quarter` · `cusip_prev` · `holders_prev` · `holder_growth` · `holder_growth_p80_lakehouse` · `in_universe_lakehouse` · `is_fund_buying_lakehouse` · `holding_rows` · `value_usd` · `needs_review`

`run_log`（grain：一次运行的一个阶段）：

`run_at_utc` · `stage` · `seconds` · `rows` · `note` · `quarters` · `partitioned_by`

## 7. 性能（评分里的 "performance considered"）

- **两张 Gold 表都按 `quarter` 分区**。下游每一次读都是按季度读；重跑一个季度用 `replaceWhere` 原地替换那个分区，其他 50 个不动。
- **两处 broadcast**：id_map（一季 5–10k 行）和"事件日当天有效的申报号"集合（几十万行的字符串，比持仓表小三个数量级），都广播，不让两边都 shuffle。
- **更正版在 driver 上算**，输入是申报表（几十万行）不是持仓表（上亿行），和 Silver 已有的做法一致；结果进 Spark 时只是一个小广播集合。
- 每个阶段的秒数和行数写进 `gold.run_log`，append 不覆盖，方便和下一次（更多季度）比。

## 8. 下游（Snowflake / CLO-56）怎么用

```sql
-- 一个季度的 2x2 基金那一边，重算分位之前
SELECT quarter, cik, ticker, holders, holders_prev, holder_growth
FROM <catalog>.gold.thirteenf_fund_buying
WHERE quarter = '2025Q3' AND holder_growth IS NOT NULL
```

三件必须记住的事：

1. **不要直接用 `is_fund_buying_lakehouse`**。在 Snowflake 里加上 Form 4 和股价两个条件，重新算每个季度的 `PERCENTILE_CONT(0.8)`，再判"严格大于"。
2. **`holders` 已经是事件日口径**，不要再按申报日过滤一次。
3. **一个季度一个发行公司只有一行**，`cusip` 是那个季度的主 CUSIP，和上季度的 `cusip_prev` 可能不是同一只（反向拆股）。

## 8.5 怎么进 Snowflake（CLO-56）

Databricks Free Edition 连不上 Snowflake（CLO-51：account 域名 DNS 失败），所以走 Parquet → GCS → COPY：

```
spark/04_publish_gold.py                      snowflake/10_gold_publish.sql
gold.<表>  →  volume 里写 Parquet             RAW.GOLD_13F_*   （COPY，append，保留每次运行）
           →  Python 客户端上传到                ↓
              gs://<bucket>/gold/<表>/        STAGING.GOLD_13F_*（只取最新 _run_id）
              run_id=<时间戳>/
           →  manifest 写到 gold/_manifests/
```

四个关键点：

1. **serverless 也不能写 `gs://`**，和读一样。所以 Spark 写进 volume，再用 Python 客户端上传，是 CLO-52 读路径的反向。
2. **`objectCreator` 不能覆盖**（IAM condition 限死在 `gold/` 前缀），所以每次运行写一个自己的路径 `run_id=<UTC 时间戳>`，不是日期——同一天跑两次不能撞路径。全程不删不改任何对象。
3. **"可重跑"在 Snowflake 这边兑现**：同一个 RUN_ID 跑两遍，COPY 按它自己的 load metadata 跳过已读文件，加 0 行；换一个 RUN_ID（notebook 又跑了一次），RAW 会多一份（这是 lineage，和 `01_raw_copy.sql` 对重传文件的做法一致），但 STAGING 只取 `MAX(_run_id)`，行数不变。`_run_id` 是时间戳格式，所以 MAX 就是最新。
4. **不需要新建 storage integration 或新 stage**。`00_setup.sql` 第 4 节的 `STORAGE_ALLOWED_LOCATIONS` 是整个 bucket，第 6 节的 stage URL 也是 bucket 根，`gold/` 本来就在里面。issue 里"待确认"的那条已经确认了。唯一还要确认的是 GCP 那边给 Snowflake 的 service account 的读权限是 bucket 级还是只给了 `staged/`（CLO-28 第 5 步）。

完成标准"行数对得上"是 `10_gold_publish.sql` 第 5 节：拿 GCS 上的 manifest 和 STAGING 的实际行数逐表比，每行都要 MATCH。结果记进 `OPS.GOLD_PUBLISH_LOG`（**不是** `OPS.RECON_CHECK`——那张表的报表按"最新一批"读，插进去会把 07 写的检查全挡住）。

## 9. 已知限制

- **还没在 Databricks 上真跑过**：上游的 Bronze（CLO-52）也没跑过，workspace 缺 `team6/gcs-sa-key`，在 CLO-52 下等 Frank 的 key。验证过的是规则本身（pytest 覆盖每一条），**没验证过的是**：Spark 的读写、两处 broadcast join、Delta 写、以及完成标准里的"运行时间记录"——那个按定义必须真跑一次才有数。
- **id_map 只有建过的季度有**。CLO-49 目前建了少数几个季度，31 个回测季度要全量跑一遍 `fetch` + `build` 再上传，那是 CLO-49 的 follow-up，不在这条里。
- **D10 的口径分歧**见第 5 节，按 3.2 实现，等 Frank 定。
