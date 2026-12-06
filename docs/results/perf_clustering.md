# CLO-64 · 性能：clustering key、query profile、warehouse 大小

对应评分里的 "performance considered"。实验只读：用 TEMPORARY 表做排好序的副本，和 MART 原表比同一条查询，**没有给任何 MART 表加 clustering key，也没有改 warehouse**。

数字都来自 2026-12-02 07:02:10–07:02:47 UTC 这一次运行（`snowflake/16_perf_clustering.sql`，参数 `CIK=0001018724`（AMZN）、`QUARTER=2025Q3`）。表和图由 `analysis/perf_clustering.py` 从这次运行的输出生成：`perf_clustering_summary.md`、`perf_clustering.png`。

## 1. 给 slides 的一句话和一张表

MCP server 按 `issuer_cik` 查 `MART.FACT_INSIDER_TXN`（app 的公司时间线也按这一列过滤，见下一段）。这张表现在没有按任何 key 排过，查一家公司要扫 12 个 micro-partition 里的 11 个。比较排序本身的效果，要拿同样由 CTAS 重写成 8 个 partition 的两份副本比：按 `quarter` 排的副本上，MCP 的公司查询扫 8/8、读 55.6 MB，execution time 中位数 54 ms；按 `issuer_cik` 排的副本上只扫 1/8、读 2.0 MB（少 96%），execution 中位数 25 ms（54 → 25 ms，少约 54%）。MART 原表（05 的 MERGE 写的，12 个 partition）上是 65 ms，所以 65 → 25 ms 里约 11 ms 来自"重写一遍"，不是排序（Jonathan 12/3 review 第 1 条）。总耗时（elapsed）没有变短：中位数在按 `quarter` 排的副本上是 112 ms，按 `issuer_cik` 排的是 172 ms，多出来的是编译时间（44 / 147 ms）；表只有 180 MB，大部分时间花在编译上。

只测了 MCP 的查询（`txn_summary_sql`）。app 的公司时间线（`app/queries.py` 的 `insider_sales_sql`）也按 `issuer_cik` 过滤 `FACT_INSIDER_TXN`，但还要 join `BRIDGE_FILING_OWNER`：先按高管身份筛、按 `accession` 汇总，这一步不按 `issuer_cik` 过滤，桥表也没有排过。所以 app 这一页能快多少是推断，没有测（Jonathan 12/3 review 第 2 条）。

| 查询（真实场景） | 表的排列 | 扫的 partitions | TableScan 读的 MB | execution 中位数 (ms) | elapsed 中位数 (ms) |
|---|---|--:|--:|--:|--:|
| 一家公司的 Form 4 行（MCP 的 `txn_summary_sql`，`issuer_cik = AMZN`） | MART 原表（MERGE 写的，12 个 partition） | 11 / 12 | 54.3 | 65 | 116 |
| 同上 | 按 `quarter` 排的副本（对照：同样重写成 8 个 partition） | 8 / 8 | 55.6 | 54 | 112 |
| 同上 | 按 `issuer_cik` 排好的副本（优化后） | **1 / 8** | **2.0** | **25** | 172 |
| 一个季度的高管卖出行（06，`quarter = 2025Q3`） | MART 原表 | 11 / 12 | 10.6 | 59 | 238 |
| 同上 | 按 `quarter` 排好的副本 | **1 / 8** | **3.8** | 54 | 347 |

每格是同一条查询跑 5 次的中位数（partitions 和 MB 每次都一样）。warehouse 是 X-Small，5 次之间轮流跑三种排列，result cache 关掉。两种 key 互相冲突：按 `issuer_cik` 排，季度查询就扫满 8/8；按 `quarter` 排，公司查询也扫满 8/8（第 5 节）。

配图：`docs/results/perf_clustering.png`。左边是 TableScan 读的 MB 和扫的 partitions，右边是 execution time 中位数。

## 2. warehouse 和被测的表

**warehouse**（`SHOW WAREHOUSES LIKE 'TEAM6_WH'`，07:02 UTC）：`TEAM6_WH`，size X-Small，`resource_constraint = STANDARD_GEN_2`（Gen 2），单 cluster（min = max = 1），`auto_suspend = 60` 秒，`enable_query_acceleration = true`（max scale factor 8），resource monitor `TEAM6_RM`。本实验没有改它。

`snowflake/00_setup.sql` 建 warehouse 时只写了 `WAREHOUSE_SIZE = XSMALL`，没写 generation，也没开 query acceleration。现在是 Gen 2、开着 query acceleration，这两项是账号默认的，还是后来有人改的，没核对。按 Snowflake 的价目表，Gen 2 每小时的 credit 比 Gen 1 高；具体倍率没在本账号核对。这两项和 credit 有关，请 Frank 看一下。

**被测的表** `INSIDERS.MART.FACT_INSIDER_TXN`（`SHOW TABLES`，07:02 UTC）：3,800,464 行，一行是 Form 4 / 5（含 4/A）里 Table I 或 Table II 的一行交易，所有版本都在（`docs/data_model.md`）。大小 180,804,608 bytes，12 个 micro-partition，`cluster_by` 为空，automatic clustering OFF。

## 3. 现在的表是怎么排的

`SYSTEM$CLUSTERING_INFORMATION`（07:02 UTC）。average_depth 是一个值平均落在几个 partition 里：1 表示每个 partition 只有一段值；等于 partition 总数表示每个 partition 都有全部的值，什么都剪不掉。

| 表 | key | partitions | average_depth | 说明 |
|---|---|--:|--:|---|
| FACT_INSIDER_TXN | `issuer_cik` | 12 | 12.0 | 每个 partition 都有各家公司，app / MCP 按公司查剪不掉 |
| FACT_INSIDER_TXN | `quarter` | 12 | 12.0 | 06 按季度查也剪不掉 |
| FACT_INSIDER_TXN | `filing_date` | 12 | 7.75 | 只有一点自然顺序 |
| FACT_FUND_HOLDING | `quarter` | 8 | 1.0 | 已经按季度自然排好（8 个 partition 都只有一个季度），不用动 |
| FACT_FUND_HOLDING | `security_sk` | 8 | 8.0 | 没排 |
| FACT_DAILY_PRICE | `ticker` | 8 | 8.0 | 没排；表只有 1,698,907 行、18.9 MB（`SHOW TABLES`，06:49 UTC） |
| BRIDGE_FILING_OWNER | `accession` | 9 | 9.0 | 没排 |

所以挑 `FACT_INSIDER_TXN` 做例子：它是 MART 里最大的表（180 MB），被 app 和 MCP 交互地查，现在完全没有排过，前后的差别最清楚。

## 4. 实验怎么做

全部在 `snowflake/16_perf_clustering.sql` 里，一个 session 跑完：

1. 用 CTAS 造两份 TEMPORARY 副本：`PERF_TXN_BY_CIK`（`ORDER BY issuer_cik`）和 `PERF_TXN_BY_QUARTER`（`ORDER BY quarter`）。session 结束就没了。三份的行数和 `HASH_AGG(*)` 都一样（3,800,464 行，hash -2939132138087627322），内容相同。
2. 两条查询都是真实场景里的原文，只换表名：
   - **company**：MCP server 的 `txn_summary_sql`（PR #70 head `7b224b2`，`mcp/signal_tools.py`）。app 的公司时间线（PR #67 head `bc95163`，`app/queries.py` 的 `insider_sales_sql`）也按同一张表的 `issuer_cik` 过滤，但还 join `BRIDGE_FILING_OWNER`（不按 `issuer_cik` 过滤），这条查询本实验没有测，app 受益多少是推断（第 1 节）。connector 用的是默认的 pyformat 参数，在客户端把 `%(cik)s` 填成字面量，所以 Snowflake 收到的就是 `issuer_cik = '0001018724'`。
   - **quarter**：`06_signal_quarter.sql` 第 3 节的 `lines` CTE，原样照抄，只把 `SQ_PARAMS` 换成同样一行的 `PERF_PARAMS`，结果数一下行数，不存表。季度是通过 `CROSS JOIN` 一张临时表传进去的，和 06 一样。
3. 每条查询在三种排列上各跑 5 次。轮流跑（第 1 次 mart → by_cik → by_quarter，再第 2 次……），这样 warehouse 上别的负载对三种排列的影响差不多。跑之前 `ALTER SESSION SET USE_CACHED_RESULT = FALSE`。每次带 `QUERY_TAG = 'CLO-64|<query>|<layout>|<run>'`。
4. 时间从 `INFORMATION_SCHEMA.QUERY_HISTORY_BY_SESSION` 读，按 tag 分组取中位数。partitions 和 MB 从第 1 次运行的 query profile（`GET_QUERY_OPERATOR_STATS`，TableScan 那个 operator）读。

三种排列给出的结果相同：company 每次 7 行（`transaction_code × acquired_disposed` 一行），合计 3,817 条交易行。quarter 每次 4,689 行，涉及 1,586 家公司。一行是 2025Q3 里一份有合格卖出行的申报，还没按高管身份筛，也没按 event date 截止，所以不等于信号里的数。

## 5. 完整结果

07:02:22–07:02:43 UTC 这 30 次运行，每格是 5 次的中位数，括号里是最小值到最大值。queued 全部是 0 ms，没有排队。

| 查询 | 排列 | partitions | TableScan MB | execution | compilation | elapsed |
|---|---|--:|--:|--:|--:|--:|
| company | MART 原表 | 11 / 12 | 54.3 | 65 | 51 | 116 (103–198) |
| company | 按 `issuer_cik` | 1 / 8 | 2.0 | 25 | 147 | 172 (130–233) |
| company | 按 `quarter` | 8 / 8 | 55.6 | 54 | 44 | 112 (90–270) |
| quarter | MART 原表 | 11 / 12 | 10.6 | 59 | 166 | 238 (138–614) |
| quarter | 按 `issuer_cik` | 8 / 8 | 40.4 | 81 | 130 | 216 (146–234) |
| quarter | 按 `quarter` | 1 / 8 | 3.8 | 54 | 297 | 347 (128–772) |

时间单位都是 ms。elapsed = compilation + queued + execution。

**能不能重现**：06:56 和 07:00 UTC 又各跑过一次同样的查询。那两次的脚本只少一条 `SHOW TABLES`、quarter 查询的输出列名不同，被测的查询一样。partitions 三次完全一样。company 的 execution 中位数：原表 67 / 76 / 65 ms，按 `issuer_cik` 25 / 23 / 25 ms。副本读的 MB 每次略有不同（1.8–2.0 MB），因为每次 CTAS 切 partition 的边界不完全一样。

## 6. query profile：优化前后

company 查询第 1 次运行的 operator 树，两边一样：Result ← Sort ← Aggregate ← Filter ← TableScan。不同的只在 TableScan：

| | 优化前（MART 原表） | 优化后（按 `issuer_cik` 排的副本） |
|---|---|---|
| partitions scanned / total | 11 / 12 | 1 / 8 |
| bytes scanned | 54,283,264 | 1,998,848 |
| TableScan 输出行数 | 3,817 | 3,817 |
| 读的列 | ACCESSION, TABLE_KIND, ISSUER_CIK, TRANSACTION_DATE, TRANSACTION_CODE, ACQUIRED_DISPOSED, SHARES, VALUE_USD, IS_CURRENT_VERSION | 同左 |
| query ID（在 Snowsight 的 Query History 里打开 profile，可以截图） | `01c8cbc6-020a-2bd4-0013-56c60005b362` | `01c8cbc6-020a-2b5d-0013-56c600058352` |

两边 TableScan 输出的都是 3,817 行，也就是 Filter 收到的行数一样。差别全在 Snowflake 靠每个 partition 的 min / max 直接跳过了多少 partition。profile 里每个 operator 的时间占比（`overall_percentage`）都是 0.0：查询太短，profile 没给出时间分布。所以时间用 QUERY_HISTORY 的 execution_time 来比。

## 7. 怎么读这些数字（坑）

1. **elapsed 主要是编译时间。** 表只有 180 MB，execution 只有几十 ms。compilation 在 36–713 ms 之间跳，所以 elapsed 的中位数忽高忽低，看不出排列的影响。比较时先看 partitions 和 MB，再看 execution。
   - 剪得掉 partition 的那份副本，compilation 反而更高：company 在按 `issuer_cik` 排的副本上是 147 ms，原表是 51 ms；三次运行都是这样。
   - Snowflake 的静态 pruning 在编译阶段做，可能和这个有关，没核对。
2. **副本是 8 个 partition，原表是 12 个。** 原表由 05 的 MERGE 写入，partition 怎么切是写入时定的；CTAS 一次重写，切成了 8 个更大的 partition。为了排除"新写一份就变快"，看同样是 8 个 partition 的两份副本：company 查询在按 `issuer_cik` 排的副本上扫 1/8、读 2.0 MB；在按 `quarter` 排的副本上扫 8/8、读 55.6 MB。差别来自排序本身。
3. **都是热缓存。** 每次 TableScan 的 `percentage_scanned_from_cache` 都是 1.0：CTAS 和 `HASH_AGG` 刚把整张表读进 warehouse 的本地缓存。冷启动（从远端存储读）要先 suspend warehouse，本实验不改 warehouse，所以没测（未验证）。冷读的时候，少读 96% 数据的好处应该更明显。
4. **两种 bytes 口径不同。** QUERY_HISTORY 的 `BYTES_SCANNED` 比 profile 里 TableScan 的 `bytes_scanned` 大一个数量级，比如 company 在原表上分别是约 695 MB 和 54.3 MB。两者口径为什么差这么多，没核对。表里一律用 TableScan 的数字。
5. **quarter 查询在原表上本来就读得少（10.6 MB）。** 原表扫了 11/12 个 partition，读的 MB 却远少于按 `issuer_cik` 排的副本（40.4 MB，8/8），可能和原表按写入先后的自然顺序有关。原因没核对。所以按 `quarter` 排对 06 的帮助很小：execution 从 59 ms 到 54 ms。
6. **06 通过 join 传季度，照样能剪 partition。** 06 不是写死季度，而是 `CROSS JOIN` 一张临时参数表。在按 `quarter` 排的副本上它仍然只扫 1/8，这一点本次实测确认了。
7. **warehouse 上同时有别的查询。** 实验期间协调会话在重载 RAW.FORM345_*。06:00 UTC 以后 TEAM6_WH 上一共 725 条查询，带本实验 tag 的 255 条。本实验所有运行的 queued 都是 0 ms。

## 8. 建议的 clustering key（建议，Frank 定；本实验没有执行）

1. **`MART.FACT_INSIDER_TXN`：key 建议用 `issuer_cik`。**
   - 交互式的读者（app 的公司时间线、MCP 的 `company_timeline`）都按 `issuer_cik` 过滤，用户在等结果。实测的只有 MCP 的查询；app 的时间线还要 join 桥表，受益多少是推断（第 1 节）。
   - 06 按 `quarter` 过滤，但它一季度跑一次，而且在原表上本来就只读 10.6 MB（第 7 节第 5 条）。
   - PR #56 的回测一次读全部 31 个季度。表里 86% 的行（3,285,492 / 3,800,464，07:05 UTC）落在 2018Q1–2025Q3，所以用哪个 key 最多也只能跳过约 14%。
   - 这两种 key 互相冲突（第 1 节），所以只选一个。
2. **现在开不开 automatic clustering：我倾向先不开。** 理由是在现在的规模上用户感觉不到：execution 少了约 29 ms（同样 8 个 partition 的两份副本比，54 → 25 ms，第 1 节），elapsed 没有变短（第 7 节第 1 条）。而 automatic clustering 开着就会在后台持续花 credit，05 每次 MERGE 改了数据以后它还要再排一次。如果 Frank 决定开，语句是 `ALTER TABLE INSIDERS.MART.FACT_INSIDER_TXN CLUSTER BY (issuer_cik);`。开之后用 `INFORMATION_SCHEMA.AUTOMATIC_CLUSTERING_HISTORY` 看它花了多少 credit；初次重排和之后维护各要多少 credit，没测（未验证）。
3. **`MART.FACT_FUND_HOLDING`：现在不用动。** 它已经按 `quarter` 自然排好（depth 1.0）。现在只有 2025Q2、2025Q3 两个季度，一共 4,024,995 行（06:52 UTC）。全部历史加载以后表会大很多，按现在每季约 200 万行粗估是几千万行（未验证）。到时候 app 的 `holders_sql`（按公司的 `security_sk` 跨季度查）会是下一个值得测的地方，可以照本脚本的做法再测。
4. **warehouse 大小：保持 X-Small。** 本实验每条被测查询的 execution 都在 100 ms 以内，queued 为 0，没有理由加大。

## 9. 怎么重跑

```bash
snow sql -c <connection_name> -f snowflake/16_perf_clustering.sql \
  -D "CIK=0001018724" -D "QUARTER=2025Q3" --format json > perf_runs.json
python analysis/perf_clustering.py perf_runs.json --out docs/results/perf_clustering
```

用 TRANSFORMER 跑：副本是 INSIDERS.MART 里的临时表，要有在 MART 建表的权限。脚本倒数第三条输出是 SQL 自己算的中位数表，要和 `analysis/perf_clustering.py` 打印的那张一致（本次一致）。`perf_runs.json` 里有 query ID，不进 repo。

## 10. 花了多少 credit

- **最后这次运行**：session 墙钟 36.8 s，所有查询的 execution 合计 18.1 s（脚本最后一条输出）。
- **整个 warehouse**：`INFORMATION_SCHEMA.WAREHOUSE_METERING_HISTORY`（07:06 UTC 查的）显示 TEAM6_WH 在 06:00–07:00 UTC 用了 0.312 credit，07:00–08:00 这一小时到查询时用了 0.107 credit（这一小时还没结束）。这是整个 warehouse 的账，包括同一时间协调会话的重载和别人的查询。
- **本实验的份额**：06:00 以后，带本实验 tag 的查询 execution 合计 62.8 s，warehouse 上全部查询合计 164.2 s（07:03 UTC 查的）。三次完整运行加上探查都包括在内。
- **结论**：两段相加 0.419 credit。就算全算在本实验头上，也在 0.5 credit 以内。
