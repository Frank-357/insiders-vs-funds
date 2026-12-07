# CLO-124 · 冻结后统一重核（reconciliation）

对应评分第 4 项（results checked against the source）和第 5 项（runs from the repo）。数据 12/6 晚冻结（Frank 12/6 定，提前到 12/6，不等原计划的 12/8）以后，把所有对账和检查在**同一个时间窗口**里重跑一遍，结果都记在这里。slides 第 14 / 15 / 16 页的数以这份为准。

各步骤每次跑了多久、用了多少行，见 [`pipeline_runs.md`](pipeline_runs.md)。

## 0. 这次跑的是哪份数据

全部由 Claude（CLO-124 的执行 subagent，Frank 的 Snowflake 连接 `team6_v2`）在 **2026-12-06 23:44–23:58 UTC**（17:44–17:58 CT）跑。代码是 main `6c13ff9`（worktree，未改代码）。

| 冻结点 | 核实结果（23:36 UTC 只读查询） |
|---|---|
| 信号配置 | `OPS.SIGNAL_CONFIG` 最新是 v6，sha256 `04e548d4…`，和 main 的 `config/signals.yaml`（v6，`security_gap_trading_days: 20`）重算出来的一样；表里还有 v3、v5 |
| 正式 Gold | `STAGING.GOLD_13F_FUND_BUYING` 146,833 行 / 31 季（2018Q1–2025Q3），`GOLD_13F_HOLDERS_BY_CUSIP` 585,197 行 / 32 季（2017Q4–2025Q3），两张表 `_RUN_ID` 都只有 `20261206T191043Z`；`OPS.GOLD_PUBLISH_LOG` 这个 run 两行 MATCH（19:21:35 UTC） |
| MART | `FACT_FUND_HOLDING` 47,941,094 行 / 32 季（2017Q4–2025Q3）；`FACT_DAILY_PRICE` 12,043,346 行，`snapshot_date` 只有 `2026-12-06` |
| 回测 | `MART.BACKTEST_EVENT` 171,831 行 / 31 季，`config_version` 全是 6，`built_at_utc` 2026-12-06 21:06:22；`MART.EVENT_RETURN` 337,425 行 |
| 之后没人动过 | `INFORMATION_SCHEMA.TABLES.LAST_ALTERED`：STAGING / MART 最后一次改动是 12/6 03:57–04:02 UTC（第一阶段重跑，12/5 晚 CT）、19:21 UTC（Gold 发布）、21:06 UTC（11 回测），之后没有改动 |
| 回测代码 | main 上的 `snowflake/11_backtest.sql`、`12_backtest_report.sql`、`analysis/backtest_check.py`、`config/signals.yaml` 和跑回测时用的 PR #56 `bc73482` 逐字相同 |

这次**只跑**了 07、Form 4 三方对账、15、10 第 1 / 4 / 5 节（只读部分，不写 `GOLD_PUBLISH_LOG`）、`backtest_check.py` 和只读查询。没有跑 01–06、08、11、12，没有重建 MART / STAGING，没有删 RAW。写入只有两处：07 和三方对账照常往 `OPS.RECON_CHECK` 各追加一批，07 照常 `CREATE OR REPLACE` 两个 view `OPS.RECON_13F_SUMMARYPAGE`、`OPS.RECON_MART_TOTALS`。其余步骤只建了会话级的临时对象（15 的 `DATA_TESTS`、10 第 1 节的 `TEMPORARY VIEW RAW.GOLD_MANIFEST`、第 5.2 / 6 节当时用的 `TEMPORARY TABLE MART.T_RECON_GOLD_FFH` / `T_RECON_PX`），会话结束就没了；下面所说的"只读"都是这个意思。

## 1. 结果一览

| 检查 | 批次时间（UTC） | 项数 | MATCH | DIFF | 上一次 |
|---|---|--:|--:|--:|---|
| 07 第 1–4、7、8 层 | `OPS.RECON_CHECK` `checked_at_utc = 2026-12-06 23:44:23.744` | 2,031 | 1,976 | 55（都是已知的） | 12/6 06:11:00.667 那批，2,031 项，每一项的两个数和结果都一样（逐项比，0 处不同） |
| Form 4 三方对账（第 5、6 层） | `checked_at_utc = 2026-12-06 23:57:57` | 648 | 648 | 0 | 11/30 22:53:23，648 项，0 DIFF；两批逐项比，0 处不同 |
| 15 数据测试 | 23:46:25–23:46:39 | 77 | 77 PASS | 0 | 12/6 04:04 UTC（12/5 晚 CT，第一阶段）77 / 77 PASS |
| 10 第 5 节 Gold manifest | 23:47:03–23:47:11（只读） | 2 | 2 | 0 | 12/6 19:21 两行 MATCH |
| Gold holders ↔ `FACT_FUND_HOLDING`（shares > 0） | 23:47:16–23:47:23 | 585,197 个（季度, CUSIP） | 585,197 | 0 | 12/6 只比过 2025Q2、2025Q3（临时版 Gold） |
| `backtest_check.py` | 23:47:43–23:47:51 | 171,831 行 | 171,831 | 0 行不一致 | 12/6 21:16 UTC（CLO-72），0 行不一致 |
| 隐含价 ↔ 收盘价抽查 | 23:47:32–23:47:37 | 166,528 行（6 只股票 × 8 季） | 中位数比值 0.997–1.005 | 见第 6 节 | 第一次做 |

## 2. 07 对账（`snowflake/07_recon_checks.sql`）

命令（和 `make recon` 的默认值一样；期间参数和 12/6 04:03、06:11 两批相同，从那两批第 1 层的 `check_name` 核对过：Form 3/4/5 5 期，13F 全部 54 期）：

```bash
scripts/run_snowflake.sh snowflake/07_recon_checks.sql \
  -D "FORM345_PERIODS=2024q4|2025q1|2025q2|2025q3|2025q4" -D "FORM13F_PERIODS=[^/]+"
```

TRANSFORMER，secondary roles 关掉（脚本自动加 `USE SECONDARY ROLES NONE`）。47 秒，exit 0。

| 层（比的是什么） | 项数 | MATCH | DIFF | 说明 |
|---|--:|--:|--:|---|
| 1 SEC 文件 → RAW（行数） | 251 | 251 | 0 | 13F 54 期 × 4 张表 = 216；Form 3/4/5 5 期 × 7 张表 = 35 |
| 2 RAW → STAGING（行数） | 507 | 507 | 0 | 13F 216 + Cloud SQL 来源的 Form 4 259 + id_map 32 季 |
| 3 STAGING → MART（行数） | 6 | 6 | 0 | 例：`FACT_INSIDER_TXN` 3,801,266 = 3,801,266；`DIM_SECURITY` 31,768 个 CUSIP；`DIM_FUND` 16,517 |
| 4 NYSE 日历 vs SPY（天数） | 1 | 0 | 1 | **已知**：SPY 2,098 天 vs NYSE 交易日 2,099 天，差的是 2025-04-14，数据源那天没有任何价格（CLO-60） |
| 7 13F 汇总页 vs 明细（申报数） | 54 | 0 | 54 | **按设计**：比的是 SEC 自己的两个文件，每期一项。326,141 份申报里 273,293 份两个合计都对上（83.80%），其余分类见下表 |
| 8 STAGING → MART（合计） | 1,212 | 1,212 | 0 | Form 4 每季 × 交易代码的 `SUM(shares)` 1,116 项；13F 32 季 × 行数 / 股数 / 金额 96 项 |
| **合计** | **2,031** | **1,976** | **55** | 55 个 DIFF = 第 4 层 1 + 第 7 层 54，都在上面解释了 |

第 8 层 2025Q3 的几行（slides 第 14 页 ② 用）：

| 检查 | STAGING | MART | 结果 |
|---|--:|--:|---|
| 13F 行数 | 2,818,264 | 2,818,264 | MATCH |
| 13F `SUM(shares)` | 683,637,115,732 | 683,637,115,732 | MATCH |
| 13F `SUM(value_usd)` | 58,917,574,290,376 | 58,917,574,290,376 | MATCH |
| Form 4 代码 S `SUM(shares)` | 2,132,130,018.64 | 2,132,130,018.64 | MATCH |

`value_usd` MATCH 只说明加载没丢没重，不说明金额本身对（CLO-118，第 6 节）。

第 7 层的 DIFF 是什么（`OPS.RECON_13F_SUMMARYPAGE.diff_kind`，54 期全部申报）：

| diff_kind | 申报数 | 占比 |
|---|--:|--:|
| 00 MATCH | 273,293 | 83.80% |
| 01 金额只差四舍五入（每行 ≤ $1） | 31,925 | 9.79% |
| 12 行数和金额都不同 | 5,558 | 1.70% |
| 06 行数差 1、金额相等 | 3,898 | 1.20% |
| 11 只有金额不同，看不出规律 | 2,976 | 0.91% |
| 04 汇总页 0 行 / $0，明细全是 VALUE 0 | 2,425 | 0.74% |
| 03 汇总页按千美元、明细按美元 | 2,313 | 0.71% |
| 07 行数差 1 以上、金额相等 | 1,759 | 0.54% |
| 02 明细按千美元、汇总页按美元 | 702 | 0.22% |
| 其余 6 类（05、05b、08、09、10、00b） | 1,292 | 0.40% |

和上一批比：12/6 06:11:00.667 那批（#89 合并后第一次带第 8 层）也是 2,031 项。两批按 `check_name` 全外连接，`source_value`、`warehouse_value`、`result` 三列 0 处不同。12/6 04:03:15 那批（819 项，没有第 8 层）的第 1–7 层也和这次一样。

## 3. Form 4 三方对账（`ingestion/recon/form4_three_way.py`，第 5、6 层）

比的是同一份 SEC 原始 zip、Cloud SQL `ops` 库、Snowflake `RAW.CLOUDSQL_*` 三处，每个季度 × 每张 SEC 表：

- 第 5 层 SEC 文件 → Cloud SQL：行数（7 张表），加上 `NONDERIV_TRANS`、`DERIV_TRANS` 的 `TRANS_SHARES` 合计（防止行在、数丢了）；
- 第 6 层 Cloud SQL → Snowflake：同样的数，比 Cloud SQL 和同步进 Snowflake 的 `RAW.CLOUDSQL_*`。

一个季度 = `filing.source_file` 是那个 zip、`source = 'dataset'` 的申报（实时 feed 进来的 `live` 申报不算在 zip 下）。

怎么跑的：36 个季度（2017q1–2025q4）的 zip 从 GCS `raw/form345/<period>/` 下到本机临时目录；本机起 Cloud SQL Auth Proxy（Frank 的 gcloud 登录，project ID 见 CLO-27），密码由程序自己从 Secret Manager 读，不打印。

```bash
cloud-sql-proxy --port 3307 <project>:us-central1:team6-ops &
GCP_PROJECT_ID=<project> CLOUDSQL_PORT=3307 python -m ingestion.recon.form4_three_way \
  --zip <dir>/2017q1_form345.zip ... --zip <dir>/2025q4_form345.zip --connection <snowflake_connection>
```

程序的 Snowflake 连接不切换角色，用的是连接的默认角色 TRANSFORMER；secondary roles 没有关（用户默认是 ALL，这个程序不像 `run_snowflake.sh` 那样先发 `USE SECONDARY ROLES NONE`）。23:46:49–23:57:59 UTC，11 分 10 秒，exit 0，输出 `{"checks": 648, "diff": 0}`，写进 `OPS.RECON_CHECK` 的 batch `checked_at_utc = 2026-12-06 23:57:57`。

| 层 | 项数 | MATCH | DIFF |
|---|--:|--:|--:|
| 5 SEC 文件 → Cloud SQL（行数，36 季 × 7 张表） | 252 | 252 | 0 |
| 5 SEC 文件 → Cloud SQL（shares 合计，36 季 × 2 张表） | 72 | 72 | 0 |
| 6 Cloud SQL → Snowflake（行数） | 252 | 252 | 0 |
| 6 Cloud SQL → Snowflake（shares 合计） | 72 | 72 | 0 |
| **合计** | **648** | **648** | **0** |

36 季合计 1,812,771 份申报、13,203,223 行（7 张表的行数加起来）。2025Q3 举例：SUBMISSION 35,457、REPORTINGOWNER 39,104、NONDERIV_TRANS 55,125 行 / 21,057,342,343.48 股、DERIV_TRANS 19,341 行 / 20,065,823,376.77 股、FOOTNOTES 85,363，三处都一样。

和 11/30 那批（Tianrun 在 CLO-114 跑的，`checked_at_utc = 2026-11-30 22:53:23`）按 `check_name` 逐项比：648 项的两个数和结果 0 处不同。12/2、12/6 的两次增量同步只进了 `live` 的申报，不影响按 zip 数的 `dataset` 部分。

## 4. 15 数据测试（`snowflake/15_data_tests.sql`）

`scripts/run_snowflake.sh snowflake/15_data_tests.sql`，TRANSFORMER，14 秒，exit 0，最后一句输出 `all data tests passed`。

| 类别 | 项数 | 坏行 |
|---|--:|--:|
| pk（主键唯一） | 15 | 0 |
| not_null（键列不为空） | 40 | 0 |
| fk（外键找得到，按日期取当时的版本） | 10 | 0 |
| scd2（版本不重叠、当前版本唯一） | 12 | 0 |
| **合计** | **77** | **0** |

第 3 节的报告项（不算失败，和 12/6 04:04 UTC 那次一样）：`DIM_SECURITY` 里 1,263 个 `issuer_cik`（3,671 个版本）不在 `DIM_COMPANY`（没交过 Form 3/4/5 的发行人）；`SIGNAL_COMPANY_QUARTER` universe 外 1,118 行同理；`FACT_INSIDER_TXN` 201 行（110 份申报）的 `transaction_date` 不在 `DIM_DATE`（按申报原样保留的日期，例如 0025-07-25）。

## 5. Gold ↔ Snowflake：10 第 5 节，和持有数逐行对账

### 5.1 10 第 1、4、5 节（只读）

从 `snowflake/10_gold_publish.sql` 取第 1 节（读 GCS 上的 manifest，LOADER）和第 4、5 节（TRANSFORMER），`-D "RUN_ID=20261206T191043Z"`。没有跑第 2、3 节（COPY、重建 STAGING）和第 6 节（写 `GOLD_PUBLISH_LOG`）。

| 表 | manifest 的 RUN_ID | STAGING 的 RUN_ID | manifest 行数 | STAGING 行数 | 差 | 结果 |
|---|---|---|--:|--:|--:|---|
| `thirteenf_fund_buying` | `20261206T191043Z` | `20261206T191043Z` | 146,833 | 146,833 | 0 | MATCH |
| `thirteenf_holders_by_cusip` | `20261206T191043Z` | `20261206T191043Z` | 585,197 | 585,197 | 0 | MATCH |

第 4 节粒度：两张表行数 = 不同键数（146,833 个（季度, CIK）、585,197 个（季度, CUSIP）），MATCH。`HOLDERS_RULE` 只有一个值 `combine_distinct_funds`，146,833 行，2018Q1–2025Q3。

### 5.2 Gold holders ↔ `FACT_FUND_HOLDING`（shares > 0），按（季度, CUSIP）逐行

问题：Databricks 数出来的持有基金数，和 Snowflake 自己从 13F 建的 `FACT_FUND_HOLDING` 数出来的，是不是同一个数？v5 起两边都只数 shares > 0 的机构（CLO-119），grain 也一样：`FACT_FUND_HOLDING` 一行 = 一家机构 × 一只 CUSIP × 一个季度，已经把 INFOTABLE 的多行合起来了。

口径：Gold 一侧是 `STAGING.GOLD_13F_HOLDERS_BY_CUSIP.holders`；Snowflake 一侧是 `FACT_FUND_HOLDING` 按（季度, CUSIP）分组的 `COUNT_IF(shares > 0)`。两边按（季度, CUSIP）全外连接，32 季全部比。

<details><summary>查询（角色 TRANSFORMER，先 <code>USE SECONDARY ROLES NONE;</code>，只读）</summary>

23:47 那次是先把全外连接的结果存进会话级临时表 `MART.T_RECON_GOLD_FFH` 再分组数；下面是同样的逻辑写成一条 SELECT，12/7 02:57 UTC 重跑过一遍，输出和下表一样（`MATCH` 585,197 / 32 季 / 两边合计 47,643,595；`ffh_only` 21,251，`ffh_pos_zero` 21,251，`in_id_map` 2,869；没有 `DIFF`、`gold_only` 行）。

```sql
WITH f AS (  -- Snowflake 一侧：每个（季度, CUSIP）shares > 0 的机构数
  SELECT quarter, cusip, COUNT_IF(shares > 0) AS ffh_holders_pos
  FROM INSIDERS.MART.FACT_FUND_HOLDING GROUP BY 1, 2
),
g AS (       -- Databricks 一侧：正式 Gold 的 holders
  SELECT quarter, cusip, holders FROM INSIDERS.STAGING.GOLD_13F_HOLDERS_BY_CUSIP
),
t AS (
  SELECT COALESCE(g.quarter, f.quarter) AS quarter, COALESCE(g.cusip, f.cusip) AS cusip,
         g.holders AS gold_holders, f.ffh_holders_pos,
         CASE WHEN g.cusip IS NULL THEN 'ffh_only'
              WHEN f.cusip IS NULL THEN 'gold_only'
              WHEN g.holders = f.ffh_holders_pos THEN 'MATCH' ELSE 'DIFF' END AS result
  FROM g FULL OUTER JOIN f ON f.quarter = g.quarter AND f.cusip = g.cusip
),
m AS (SELECT DISTINCT quarter, cusip FROM INSIDERS.STAGING.ID_MAP)
SELECT t.result, COUNT(*) AS n_keys, COUNT(DISTINCT t.quarter) AS n_quarters,
       SUM(t.gold_holders) AS gold_sum, SUM(t.ffh_holders_pos) AS ffh_pos_sum,
       COUNT_IF(t.ffh_holders_pos = 0) AS ffh_pos_zero,
       COUNT_IF(m.cusip IS NOT NULL) AS in_id_map
FROM t LEFT JOIN m ON m.quarter = t.quarter AND m.cusip = t.cusip
GROUP BY 1 ORDER BY 1;
```

</details>

| 结果 | （季度, CUSIP）个数 | Gold holders 合计 | FFH shares>0 合计 |
|---|--:|--:|--:|
| 两边都有，相等（MATCH） | **585,197** | 47,643,595 | 47,643,595 |
| 两边都有，不相等（DIFF） | **0** | | |
| 只在 Gold | **0** | | |
| 只在 `FACT_FUND_HOLDING` | 21,251 | | 0 |

- Gold 的 585,197 行全部 MATCH，32 季每季都是 0 DIFF。
- 只在 `FACT_FUND_HOLDING` 的 21,251 个（季度, CUSIP）**全部是 shares > 0 的机构数为 0**，也就是这只 CUSIP 那一季只有 0 股的持仓行。Gold 只为有持有人的 CUSIP 写行，所以这是口径一致的结果，不是缺行。其中 2,869 个在那一季的 id_map 里，18,382 个不在。
- 结论：两条独立的路（Databricks Silver → Gold；Snowflake STAGING → MART）数出来的持有数，每个（季度, CUSIP）都一样。

## 6. 隐含价 ↔ 收盘价抽查

问题：13F 的 `VALUE`（金额）单位对不对？SEC 从 2023-01-03 起把 `VALUE` 从千美元改成美元，05 按申报日换算（之前 ×1000）。隐含价 = `value_usd / shares`，应该约等于季末收盘价（未复权，13F 报的是当时的股数和市值）。

抽样：6 只大盘股（AAPL `037833100`、MSFT `594918104`、AMZN `023135106`、JNJ `478160104`、JPM `46625H100`、XOM `30231G102`）× 8 个季度（2018Q2、2019Q4、2020Q4、2021Q4、2022Q3、2022Q4、2023Q4、2025Q3），这些股票每一行 shares > 0 的 `FACT_FUND_HOLDING`，共 166,528 行。收盘价取 `FACT_DAILY_PRICE.close_raw_usd`，季末那天或之前 7 天内最近的交易日，ticker 用 `DIM_SECURITY` 在季末有效的 `price_ticker`。比值 = 隐含价 ÷ 收盘价。

**每只股票每季的中位数比值在 0.997–1.005 之间**（48 组全部），例如 AMZN 2018Q2 隐含价中位数 $1,699.80 vs 收盘 $1,699.90（拆股前），2025Q3 $219.57 vs $218.96。单位换算在大多数申报上是对的。

按申报日分开看（行数）。几列的区间都含两端：0.9–1.1 是 `ratio BETWEEN 0.9 AND 1.1`；≈ 0.001 是 `BETWEEN 0.0009 AND 0.0011`；≈ 1000 是 `BETWEEN 900 AND 1100`；"其他"是剩下的行。区间放宽，后两列的数会变（例如按 [0.0005, 0.002] 和 [500, 2000] 算，2023-01-03 以前 / 以后两行分别是 ≈ 0.001 13 / 7,878、≈ 1000 1,156 / 13），但行数和 0.9–1.1 那列不变。

| 申报日 | 行数 | 比值在 0.9–1.1 | ≈ 0.001（0.0009–0.0011，明细按千美元填） | ≈ 1000（900–1100，按美元填又被 ×1000） | 其他 |
|---|--:|--:|--:|--:|--:|
| 2023-01-03 以前 | 91,663 | 89,147（97.26%） | 10 | 1,125 | 1,381 |
| 2023-01-03 及以后 | 74,865 | 66,259（88.50%） | 7,776 | 12 | 818 |

- 两个方向的单位问题都看得到，和 CLO-118 的结论一致：2023 年以后有一批申报明细还按千美元填（比值 ≈ 0.001，2022Q4 季报——2023 年 2 月交——最多，18–20% 的行）；2023 年以前有少量申报已经按美元填、05 又乘了 1000（比值 ≈ 1000，约 1.2% 的行）。Frank 12/4 定的是方案 B：不修，写成已知问题（README Known limitations、`docs/data_sources.md`）。
- 信号和 2×2 只数持有机构，不用金额，所以不受影响（第 5.2 节的持有数逐行相等）。

<details><summary>查询（角色 TRANSFORMER，先 <code>USE SECONDARY ROLES NONE;</code>，只读）</summary>

23:47 那次是先把每行的比值存进会话级临时表 `MART.T_RECON_PX` 再分组；下面是同样的逻辑写成 SELECT，12/7 02:57 UTC 重跑过一遍，输出和上表一样（`FALSE` 91,663 / 89,147 / 10 / 1,125 / 1,381；`TRUE` 74,865 / 66,259 / 7,776 / 12 / 818）。

```sql
WITH s AS (  -- 6 只大盘股：AAPL、MSFT、AMZN、JNJ、JPM、XOM
  SELECT column1 AS cusip FROM VALUES ('037833100'),('594918104'),('023135106'),('478160104'),('46625H100'),('30231G102')
),
q AS (       -- 8 个季度
  SELECT column1 AS quarter FROM VALUES ('2018Q2'),('2019Q4'),('2020Q4'),('2021Q4'),('2022Q3'),('2022Q4'),('2023Q4'),('2025Q3')
),
h AS (       -- 这些股票每一行 shares > 0 的持仓
  SELECT f.quarter, f.cusip, f.period_end_date, f.filing_date, f.shares, f.value_usd
  FROM INSIDERS.MART.FACT_FUND_HOLDING f JOIN s ON s.cusip = f.cusip JOIN q ON q.quarter = f.quarter
  WHERE f.shares > 0
),
sec AS (
  SELECT d.cusip, d.price_ticker, d.valid_from, d.valid_to
  FROM INSIDERS.MART.DIM_SECURITY d JOIN s ON s.cusip = d.cusip
),
px AS (      -- 季末那天或之前 7 天内最近的交易日；ticker 取季末有效的 DIM_SECURITY 版本
  SELECT h.quarter, h.cusip, MAX(sec.price_ticker) AS ticker, MAX(p.date) AS px_date
  FROM (SELECT DISTINCT quarter, cusip, period_end_date FROM h) h
  JOIN sec ON sec.cusip = h.cusip AND h.period_end_date BETWEEN sec.valid_from AND sec.valid_to
  JOIN INSIDERS.MART.FACT_DAILY_PRICE p
    ON p.ticker = sec.price_ticker AND p.date <= h.period_end_date AND p.date > h.period_end_date - 7
  GROUP BY 1, 2
),
r AS (       -- 每行的 隐含价 ÷ 收盘价
  SELECT h.quarter, h.cusip, px.ticker, p.close_raw_usd,
         h.value_usd / h.shares AS implied_px,
         (h.value_usd / h.shares) / NULLIF(p.close_raw_usd, 0) AS ratio,
         h.filing_date >= '2023-01-03' AS filed_after_unit_change
  FROM h JOIN px ON px.quarter = h.quarter AND px.cusip = h.cusip
  JOIN INSIDERS.MART.FACT_DAILY_PRICE p ON p.ticker = px.ticker AND p.date = px.px_date
)
SELECT filed_after_unit_change, COUNT(*) AS n_rows,
       COUNT_IF(ratio BETWEEN 0.9 AND 1.1)        AS within_10pct,
       COUNT_IF(ratio BETWEEN 0.0009 AND 0.0011)  AS ratio_0001,
       COUNT_IF(ratio BETWEEN 900 AND 1100)       AS ratio_1000,
       n_rows - within_10pct - ratio_0001 - ratio_1000 AS other
FROM r GROUP BY 1 ORDER BY 1;
```

每只股票每季的中位数比值（48 组，0.99658–1.00538）和 AMZN 的两个例子：把上面最后一段 `SELECT filed_after_unit_change ...` 换成下面这段。

```sql
, grp AS (
  SELECT quarter, ticker, ROUND(MEDIAN(implied_px), 2) AS median_implied, ROUND(ANY_VALUE(close_raw_usd), 2) AS close_raw,
         MEDIAN(ratio) AS median_ratio
  FROM r GROUP BY 1, 2
)
SELECT COUNT(*) AS n_groups, ROUND(MIN(median_ratio), 5) AS min_median_ratio, ROUND(MAX(median_ratio), 5) AS max_median_ratio,
       MAX(IFF(ticker='AMZN' AND quarter='2018Q2', median_implied || ' vs ' || close_raw, NULL)) AS amzn_2018q2,
       MAX(IFF(ticker='AMZN' AND quarter='2025Q3', median_implied || ' vs ' || close_raw, NULL)) AS amzn_2025q3
FROM grp;
```

</details>

## 7. 回测核对（`analysis/backtest_check.py`）

把 `MART.BACKTEST_EVENT`（171,831 行）和 `MART.EVENT_RETURN`（337,425 行）全表导出成 CSV，再跑：

```bash
python analysis/backtest_check.py --events backtest_event.csv --returns event_return.csv
```

- `events: 171,831 rows · 31 quarters · rows that disagree with the rules: 0`，exit 0。每季的 80 分位门槛（`PERCENTILE_CONT`）、"严格大于"、每行的格子，用 Python 从行本身重算，和 SQL 写进表里的全部一致。
- universe 112,475 个公司季度；A 组（insiders sell, funds buy）3,134 个公司季度、31 季都有。各格：A 3,134 / B 9,917 / C 19,298 / D 80,126。
- `EVENT_RETURN` = 112,475 × 3 个窗口，没有 `window_not_available`；180 天 truncated 4,511、`no_price_after_entry` 21。
- 2025Q3：universe 3,700，A / B / C / D = 98 / 331 / 641 / 2,630，80 分位门槛 11.94%。

超额收益（相对 SPY，全部 31 季，含截断的事件；脚本按 12 第 3 句的口径重算）：

| 格子 | 窗口 | n | 平均 | 中位数 | 胜率 | 截断占比 |
|---|--:|--:|--:|--:|--:|--:|
| A sell_buy | 30 | 3,134 | −0.93% | −2.08% | 43.7% | 0.22% |
| A sell_buy | 90 | 3,134 | −1.85% | −5.38% | 40.1% | 0.99% |
| A sell_buy | 180 | 3,134 | −2.41% | −9.04% | 38.4% | 2.52% |
| B sell_nobuy | 30 | 9,917 | −0.79% | −1.31% | 43.7% | 0.34% |
| B sell_nobuy | 90 | 9,917 | −2.12% | −4.06% | 40.9% | 1.22% |
| B sell_nobuy | 180 | 9,917 | −1.91% | −6.94% | 39.7% | 2.65% |
| C nosell_buy | 30 | 19,298 | −0.72% | −2.40% | 42.7% | 0.69% |
| C nosell_buy | 90 | 19,298 | −2.88% | −7.33% | 38.0% | 2.41% |
| C nosell_buy | 180 | 19,298 | −3.81% | −12.92% | 35.6% | 4.63% |
| D nosell_nobuy | 30 | 80,126 | −0.65% | −1.74% | 43.2% | 0.51% |
| D nosell_nobuy | 90 | 80,126 | −2.17% | −4.89% | 40.1% | 1.86% |
| D nosell_nobuy | 180 | 80,126 | −2.21% | −8.37% | 38.6% | 4.11% |

| 对比（平均） | 30 天 | 90 天 | 180 天 |
|---|--:|--:|--:|
| A − C | −0.21% | +1.03% | +1.40% |
| A − B | −0.14% | +0.27% | −0.50% |
| (A − B) − (C − D) | −0.07% | +0.98% | +1.11% |
| A − C（中位数） | +0.32% | +1.95% | +3.88% |

和 CLO-72 12/6 21:16 UTC 评论的数一样（180 天 A − C +1.40%、交互项 +1.11%、A − C 中位数 +3.88%、90 天 A − C +1.03%；nosell_buy 180 天截断 4.63%）。显著性检验是 CLO-73 的事，这里不做。

## 8. 大表耗时

这次（12/6 23:44 UTC 起，X-Small warehouse `TEAM6_WH`，`INFORMATION_SCHEMA.QUERY_HISTORY`）：

| 语句 | 读的表（行数） | 秒 | 扫描 |
|---|---|--:|--:|
| 07：写 `OPS.RECON_CHECK` 的 INSERT（第 1–8 层全部的比较） | `STAGING.FORM13F_INFOTABLE`（124,012,468）等 | 33.3 | — |
| 07：第 8 层明细查询 | `FACT_INSIDER_TXN`、`FACT_FUND_HOLDING` 和 STAGING | 4.4 | 5.97 GB |
| 15：建 `DATA_TESTS`（77 项测试） | MART 全部 | 10.2 | 8.36 GB |
| Gold ↔ FFH 逐行对账 | `FACT_FUND_HOLDING`（47,941,094）+ Gold 585,197 | 3.6 | 1.14 GB |
| 导出 `BACKTEST_EVENT` / `EVENT_RETURN` 到 CSV（`SELECT *`） | 171,831 / 337,425 行 | 0.75 / 1.42 | — |

表里的秒数都是 `QUERY_HISTORY` 的 `total_elapsed_time`（Snowflake 一侧）。CSV 导出算上把结果下载到本机、写文件，客户端自己计的墙钟时间是 2.3 / 3.9 秒。

建表时的耗时（12/6 03:50–04:04 UTC 第一阶段重跑，即 12/5 晚 CT；12/6 21:05 起的回测）在 [`pipeline_runs.md`](pipeline_runs.md) 第 3 节，最慢的一句是 02 里 `STAGING.FORM13F_INFOTABLE` 的 MERGE（1.24 亿行，225.9 秒）。

## 9. 没做的、要注意的

- **slides 第 16 页（性能）的数没有重测**：那是 CLO-64 在 12/2 的只读实验（`docs/results/perf_clustering.md`），这次没跑 `16_perf_clustering.sql`。第一阶段全量重跑（12/6 03:50–04:04 UTC）后 `FACT_INSIDER_TXN` 是 3,801,266 行、186.1 MB（186,104,832 bytes）；12/2 实验时是 3,800,464 行、180.8 MB（180,804,608 bytes，`perf_clustering.md` 第 2 节）。micro-partition 也从 12 个变成 14 个（`EXPLAIN` 显示按 `issuer_cik` 查 AMZN 时 14 / 14 assigned）。第 16 页写的 "11 of 12" 是 12/2 的表。
- 只读重跑了 slides 第 14 页 ③ 的 MCP 查询（AMZN，`mcp/signal_tools.py` 的 `txn_summary_sql`）：7 行，S 3,014 行 / 482 份 / 112,593,123 股，M 514 / 307 / 2,347,423，G（D）164 / 119 / 15,971,526，和 `docs/queries.md` 第 5 节一样。
- `MART.SIGNAL_COMPANY_QUARTER` 还是 11/26 的 check-in 结果（只有 2025Q3、config v3），这次没有重跑 06。全部历史的信号在 `BACKTEST_EVENT`（v6）。
