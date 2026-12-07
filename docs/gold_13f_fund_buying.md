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
| `thirteenf_fund_buying` | 一个（季度, 发行公司 CIK）：持有数（所有股票类别合起来）、增长率、80 分位 | `quarter` |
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
- **0 股不算持有**（`signals.yaml` v5 新增，CLO-119）：读 `fund_buying.require_positive_shares`，为 true 时先把一家机构在这个（季度, CUSIP）上的 `shares` 加起来，合计 **不大于 0** 的那家机构整组去掉。有的机构（主要是券商 Concourse，CIK 0000752798）每季把上万只证券列成 0 股当占位申报，算进来会让持有数和 80 分位门槛随它交不交而整体移动（2025Q3 门槛 9.89% → 11.93%）。Silver 照样留这些行，只在这里数持有数时不算。

  **为什么先汇总再判、而不是逐行判**：Snowflake 的 `06_signal_quarter.sql` 过滤的是 `FACT_FUND_HOLDING.shares > 0`，而那张表的 grain 已经是（机构, CUSIP, 季度）、`shares` 是 INFOTABLE 多行加总的（`docs/data_model.md` 的 `MART.fact_fund_holding`）。Gold 这边还是 INFOTABLE 单行，逐行判就和 Snowflake 数的不是同一批机构：几行加起来正好抵消成 0 的机构会被这边留下，而 0 股 + 500 股的机构会被这边删掉。两种错法都会让 CLO-67 的对账出现查不出原因的差额。

  `shares` 为 NULL 时两边行为一致：SUM 结果是 NULL，`NULL > 0` 不成立，这家机构不算持有。

  配置怎么读（和 06 的 -20007 三条规则逐条相同）：`version <= 4` 缺这个键按 false（v4 就是这么数的）；`version >= 5` 缺键直接报错；值不是布尔，任何版本都报错（`require_positive_shares: 1` 不会被当成 true）。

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

## 5. 一家公司的持有数（D10 规则 A）、增长率、分位

**持有数按公司合起来算（D10，v4）**：同一个（季度, 发行公司 CIK）下有多个合格普通股 CUSIP（GOOG / GOOGL）时，持有数 = 持有**其中任何一只**的 13F 机构数，**按 `fund_cik` 去重**——两只都持有的只算一家。

```sql
-- 概念上等价于（注意不是把每只 CUSIP 的 holders 相加）：
SELECT h.quarter, m.cik, COUNT(DISTINCT h.fund_cik) AS holders
FROM silver.thirteenf_holding h
JOIN <当季 id_map 里合格的 (cusip -> cik)> m ON m.quarter = h.quarter AND m.cusip = h.cusip
WHERE h.is_stock_holding AND h.cusip_format_ok
  AND h.accession_number IN (<事件日当天有效的那些申报>)
GROUP BY h.quarter, m.cik
```

- **"合格"**沿用第 4 节那套，不新增条件：类别是 `common`，或者 `unknown` 且对上了 CIK、类别名不像优先股 / 债券 / 权证 / 基金（D1）；加上 **CUSIP 校验位对（D9）**。校验位不对只把**那只 CUSIP**排除在持有数之外，公司本身不排除——v3 的做法是主 CUSIP 校验位不对就整家公司出局。
- **每个季度用那个季度的 id_map**：`holders_df` 本来就是一季一张 id_map join 出来的，所以上季的持有是按上季的映射归到公司的。Snowflake 的 `06_signal_quarter.sql:88` 目前两个季度共用本季的映射（check-in 的简化），这一点记在 PR #55 上。
- **为什么改**（11/23 CLO-54 决定）：信号问的是基金看不看好**这家公司**。只看一只会丢掉其他类别的持有者；按本季持有数挑那只等于看了结果再挑，增长率偏高；公司新增类别时（Google 2014 年拆出 C 类）数字会突然跳。规则名写在 `config/signals.yaml` 的 `universe.multi_class.holders`，Gold 把它原样写进每行的 `holders_rule` 列。

**Gold 不挑取价的那只股票（规则 B）**。那需要入场日的股价，在 Snowflake，所以回测自己挑（CLO-72 / PR #56）。`cusip` / `ticker` / `category` / `title_of_class` 四列只是给人看的标签：取本季持有数最多的那只合格 CUSIP，并列按 CUSIP 字母序。**两张表里没有任何数字是从这四列算出来的**，所以用本季的数挑它不构成偷看未来。

**增长率**：`holders / holders_prev - 1`，存小数（0.15 就是 +15%）。两个季度**按 CIK 配对，不按 CUSIP 配对**——公司做反向拆股会换 CUSIP，按 CUSIP 配会读成 −100%，被错分到"基金没买"。上季度不存在或为 0 时是 NULL，不是 0、也不是无穷大。

**上一季必须在这一批里**。增长率、"上季 ≥ 10 家"这条门槛、以及 `in_universe_lakehouse` 三样都要读上季度的持有数。所以 notebook 读入和 join 的是 `BUILD_QUARTERS`（要写的季度 + 它们各自的上一季），只**写** `QUARTERS`。上一季在 Silver 里没有、或者没有 id_map 的季度，这一轮直接不写并打警告——否则这三列全是 NULL，而 `replaceWhere` 会拿这份 NULL 覆盖掉本来好好的分区。

**80 分位**：每个季度在 `in_universe_lakehouse = true` 且增长率非空的行里算 `percentile(holder_growth, 0.8)`，**严格大于**才算"在买"。

- 用 Spark 的 `percentile`（精确），**不用 `percentile_approx`**。信号是"严格大于这个数"，近似值会把股票挪到另一格。
- 不用 `NTILE` / `PERCENT_RANK`。持有基金数是整数，增长率并列非常多（10 → 11 家对每只股票都是 +0.1），这两个函数会把并列组随机切开。
- `percentile_cont()` 在 Python 里也写了一份（线性插值），测试拿已知值钉住，保证和 Snowflake 的 `PERCENTILE_CONT` 是同一个定义。

## 6. 列清单

`thirteenf_holders_by_cusip`（grain：一个季度一个 CUSIP）：

`quarter` · `cusip` · `holders` · `holding_rows` · `value_usd` · `cusip_check_digit_ok` · `title_of_class` · `title_looks_non_common` · `cusip6` · `cik` · `ticker` · `category` · `needs_review` · `in_universe_lakehouse`

`thirteenf_fund_buying`（grain：一个季度一个发行公司 CIK）：

`quarter` · `cik` · `cusip`（标签，不是算持有数用的那只）· `ticker` · `category` · `title_of_class` · `holders` · **`holders_rule`** · **`require_positive_shares`** · **`n_cusips`** · `prev_quarter` · `cusip_prev` · `holders_prev` · `holder_growth` · `holder_growth_p80_lakehouse` · `in_universe_lakehouse` · `is_fund_buying_lakehouse` · `holding_rows` · `value_usd` · `needs_review`

v4 新增的两列：

| 列 | 意思 |
|---|---|
| `holders_rule` | `holders` 是按哪条规则数的，取自 `config/signals.yaml` 的 `universe.multi_class.holders`（现在是 `combine_distinct_funds`）。每行都有。下游靠它判断这张表是不是 v4 口径，不用猜 config 版本号；PR #56 的回测读到缺这一列或值不对就停（-20104 / -20105）。 |
| `n_cusips` | 这家公司这个季度有几只合格普通股 CUSIP 被合进了 `holders`。多数是 1；大于 1 就是 D10 真正起作用的那些公司。 |

v5 新增的一列（CLO-119）：

| 列 | 意思 |
|---|---|
| `require_positive_shares` | 这次跑有没有把 0 股的占位申报排除在 `holders` 之外，取自 `config/signals.yaml` 的 `fund_buying.require_positive_shares`。每行都有。和 `holders_rule` 同一个用处：门槛数值一个没动，但两种口径的 `holders` 不一样（全部 31 季约 0.9% 的"基金在买"翻转），光看数字分不出是哪一种。v5 之前发布的行是 NULL，表示按旧规则数的。 |

`holding_rows` 和 `value_usd` 现在也是按公司合计的（所有合格 CUSIP），和 `holders` 同一个口径。`value_usd` 继承了 13F 的单位问题，不能当准确金额用（CLO-118，见 `docs/data_sources.md` 第 2 节的已知问题）；信号只用 `holders`。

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

四件必须记住的事：

1. **不要直接用 `is_fund_buying_lakehouse`**。在 Snowflake 里加上 Form 4 和股价两个条件，重新算每个季度的 `PERCENTILE_CONT(0.8)`，再判"严格大于"。
2. **`holders` 已经是事件日口径**，不要再按申报日过滤一次。
3. **一个季度一个发行公司只有一行**。`holders` 是这家公司所有合格普通股合起来、按基金去重的数（D10 规则 A），**不是** `cusip` 那一只的数——`cusip` 只是个标签。要挑回测取价的那只（规则 B），在 Snowflake 用 `thirteenf_holders_by_cusip` 按上季度自己挑。
4. **先看 `holders_rule`**。不等于 `signals.yaml` 的 `universe.multi_class.holders` 就不要用这张表，说明 Gold 是按别的规则数的（比如 v3 的单只股票口径）。PR #56 第 0 节已经这样挡了。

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

五个关键点：

1. **serverless 也不能写 `gs://`**，和读一样。所以 Spark 写进 volume，再用 Python 客户端上传，是 CLO-52 读路径的反向。
2. **`objectCreator` 不能覆盖**（IAM condition 限死在 `gold/` 前缀），所以每次运行写一个自己的路径 `run_id=<UTC 时间戳>`，不是日期——同一天跑两次不能撞路径。全程不删不改任何对象。
3. **"可重跑"在 Snowflake 这边兑现**：同一个 RUN_ID 跑两遍，COPY 按它自己的 load metadata 跳过已读文件，加 0 行；换一个 RUN_ID（notebook 又跑了一次），RAW 会多一份（这是 lineage，和 `01_raw_copy.sql` 对重传文件的做法一致），但 STAGING 只取 `MAX(_run_id)`，行数不变。`_run_id` 是时间戳格式，所以 MAX 就是最新。
4. **不需要新建 storage integration 或新 stage**。`00_setup.sql` 第 4 节的 `STORAGE_ALLOWED_LOCATIONS` 是整个 bucket，第 6 节的 stage URL 也是 bucket 根，`gold/` 本来就在里面。issue 里"待确认"的那条已经确认了。GCP 那边也确认了（Tianrun 11/27 查的 bucket IAM）：自定义角色 `snowflakeGcsReader` 绑在 bucket 级、没有 condition，所以 `gold/` 读得到。
5. **加列要走 `ALTER TABLE`，不是改 `CREATE`**。RAW 的两张表是 `CREATE TABLE IF NOT EXISTS`（和 `01_raw_copy.sql` 一致，重建会让 Snowflake 忘掉自己读过哪些文件、整个重新加载一遍），所以改 `CREATE` 里的列对一张已经存在的表没有任何作用。v4 的 `HOLDERS_RULE` 和 `N_CUSIPS` 是靠第 2 节那两句 `ALTER TABLE ... ADD COLUMN IF NOT EXISTS` 补上去的。**漏了这两句不会报错，是会悄悄丢列**——Tianrun 11/27 实测：把带这两列的 Parquet COPY 进旧形状的表，结果是 `LOADED`、3 行、0 个错误，多出来的列直接被丢掉（PR #53 的 review，和 Frank 11/25 在 CLO-54 第 5 条说的一致）。所以这两句就是全部的迁移手段，漏了的话一路到 #56 的 -20104 才会有人发现。v4 之前加载的行这两列是 NULL，这是对的：那些行本来就是按另一条规则数的。第 4 节后面多了一句 `GROUP BY HOLDERS_RULE`，正常应该只出来一行 `combine_distinct_funds`。

完成标准"行数对得上"是 `10_gold_publish.sql` 第 5 节：拿 GCS 上的 manifest 和 STAGING 的实际行数逐表比，每行都要 MATCH。结果记进 `OPS.GOLD_PUBLISH_LOG`（**不是** `OPS.RECON_CHECK`——那张表的报表按"最新一批"读，插进去会把 07 写的检查全挡住）。

## 9. 已知限制

- **12/6 从 main 跑过正式版**：Xinran 在她自己的 Free Edition workspace 里，用 main `0bd509a` 重跑 03 + 04，发布 RUN_ID `20261206T191043Z`（03 用了 936 秒，04 用了 62 秒，取自 CLO-54 的评论；上游 Bronze、Silver 是 12/5 跑的）。Spark 的读写、两处 broadcast join、Delta 写都真跑过了，运行时间记在 CLO-54 和 [`docs/results/pipeline_runs.md`](results/pipeline_runs.md) 第 6、7 步。12/5 还有一次临时版（`20261205T230645Z`，PR #88 合并前的 branch 和旧 id_map），只作为来历留在 Snowflake `RAW`。
- **id_map 只有建过的季度有**。现在建了 32 季（2017Q4–2025Q3，CLO-120 的 id_map v2 重建，见 [`docs/id_map_coverage.md`](id_map_coverage.md)），覆盖 31 个回测季度和第一季的上一季。要加季度，先跑 `fetch` + `build` + `v2` 再上传。
- **要先有 `signals.yaml` v4**。Gold 现在从 `config/signals.yaml` 读 `universe.multi_class.holders`、`fund_buying.min_holders` 和 `growth_percentile`，读不到 v4 的 `multi_class` 结构就直接报错，不会退回 v3 的数法。v4 的 yaml 随 PR #55 合进了 main（现在是 v6），**config 不是 v4 或以后的结构时这个 notebook 跑不了**，这是故意的：按 v3 的配置产出 v4 的表、再盖上 v4 的版本号，正是 PR #56 要挡的那种错。
- **和 Snowflake 的 `n_holders` 应该逐行相等**。v4 下两边"合格"只依赖类别（D1）、`include_unknown_if_mapped` 和校验位（D9），这三条 Databricks 全判得了，另外两条 universe 条件只决定公司进不进 universe、不改持有数。v3 下两边各自挑主 CUSIP，所以只能比量级。CLO-67 / CLO-68 对账可以按相等来比——前提是 `06_signal_quarter.sql:88` 那个"两季共用本季 id_map"的简化先修掉，否则 `holders_prev` 会对不上（记在 PR #55）。12/6 冻结后拿正式版 Gold 和 `FACT_FUND_HOLDING`（shares > 0）逐个（季度, CUSIP）比过：585,197 / 585,197 MATCH（[`docs/results/reconciliation.md`](results/reconciliation.md) 第 5 节）。
