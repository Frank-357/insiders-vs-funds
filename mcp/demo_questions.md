# 演示问题和核对过的答案（CLO-87）

MCP 演示（Linear CLO-17）用的 5 个问题。每个问题写了：问题原文、预期 Claude 会调哪个工具（工具名和参数以 `mcp/signal_tools.py` 为准）、核对用的 SQL 原文、答案（数字、行数、一行代表什么、查询时间）和注意点。工具本身见 [`README.md`](README.md)。

## 怎么核对的

- **两边各跑一次**：每题先直接跑下面的 SQL，再在本地用 `signal_tools.py` 的工具函数（`flagged_companies`、`company_timeline`、`run_readonly_sql`，跑法和 `server.py` 一样，用 `connection_runner` 包一个 Snowflake 连接）调一次，比较两边的数字。48 项比较全部一样。核对脚本只在本地跑，没有放进 repo。最后一次完整运行在 **2026-12-02 06:59:37–06:59:41 UTC**；每题写的是这次运行里那一题的时间。
- **用的是 TRANSFORMER，不是 AGENT**。`server.py` 连上后会切到 AGENT 并关掉 secondary roles，这次本地调工具函数用的是 TRANSFORMER，原因有两个：
  1. AGENT 还没授给任何用户。`SHOW GRANTS OF ROLE AGENT` 只有 1 行，授给的是 SYSADMIN 角色（07:00:46 UTC 查的）。`14_agent_access.sql` 那时还没跑（这是 12/2 的情况；12/6 已授权，见 [`docs/results/agent_smoke.md`](../docs/results/agent_smoke.md) 第 2 节）。
  2. 这次核对只跑 SELECT / SHOW / DESCRIBE，没有执行 `USE ROLE`、`USE SECONDARY ROLES`。
  
  5 题读的都是 MART 的表和 view。AGENT 对 `MART.SIGNAL_EVENT_V` 有 SELECT（`SHOW GRANTS ON VIEW`，07:00:46 UTC），MART 的表靠 future grants 也能读（CLO-85 review 里核对过）。所以用 AGENT 应该读到同样的行，但 12/2 这次**没有在 AGENT 会话里实际跑过**。12/6 CLO-128 用 AGENT（secondary roles 关掉）通过 MCP 重跑了 5 题，数字和这份一致（`docs/results/agent_smoke.md` 第 4 节）。第 5 题注意点里查脚注用的 `STAGING.FOOTNOTE`，AGENT 读不到，MCP 里的 Claude 也看不到。
- **数据是哪一刻的**：2026-12-02 约 07:00 UTC 的共享 MART。`MART.SIGNAL_EVENT_V` 是 06:48 UTC 建的，现在读的是 `SIGNAL_COMPANY_QUARTER`（2025Q3，`signals.yaml` v3）。以后重跑 05 / 06，或者 view 换成读 `BACKTEST_EVENT`（v4，`13_signal_event_view.sql` 第 3 节），第 1–3 题的数字会变，录像前要重新核对。v4 的 `n_holders` 口径也不一样。

## 数据现状和题目里的时间范围

2026-12-02 06:49–06:59 UTC 查的。

| 数据 | MART 里有什么 | 对题目的影响 |
|---|---|---|
| 信号 `SIGNAL_EVENT_V` | 只有 2025Q3，5,885 行（一行 = 一家候选公司 × 一个信号季度），v3 | 只能问 2025Q3；问别的季度，工具会说"没有数据"（第 1 题追问） |
| Form 4 `FACT_INSIDER_TXN` | 3,800,464 行（一行 = 一份 Form 4 / 5 的一行交易），申报日 2017-01-03 到 2025-12-31。12/6 MART 重建后是 3,801,266 行，多出的 802 行是实时 feed 的申报（申报日 2026-11-30、2026-12-01；2026-01 到 2026-10 没有）（CLO-128） | "这周"改成"2025 年最后一周"：申报日 2025-12-29 到 2025-12-31（第 5 题，Frank 12/6 定的问法） |
| 13F `FACT_FUND_HOLDING` | 2025Q2、2025Q3 两季，4,024,995 行（一行 = 一家机构 × 一只证券 × 一个季度） | "上个季度"改成 2025Q3，也就是 MART 里最新的一季（第 4 题）。STAGING 里 13F 已经有到 2026-08 的申报，但没进 MART |
| `DIM_SECURITY`（id_map） | 只有 2025Q3 一份 | CUSIP → ticker 用的是 2025Q3 的对照 |
| 股价 `FACT_DAILY_PRICE` | 2025-07-01 到 2026-08-27；HOOD、SPY 的快照日是 2026-11-27 | 第 3 题的 180 个交易日窗口到 2026-08-07，在范围内 |

已知的数据问题，题目都避开了：

| 问题 | 对这几题的影响 |
|---|---|
| CLO-118：部分 2025 年 13F 的 `value_usd` 小了 1000 倍 | 第 4 题的 Berkshire 不受影响：GOOGL 持仓的 `value_usd / shares` = 243.10 美元，价格表 2025-09-30 的 `close_raw_usd` 是 242.51 美元，量级一致。别的机构的金额没核对，演示时不要拿金额排名 |
| CLO-119：0 股的占位申报 | Berkshire 两季 0 股的行都是 0。第 4 题比持仓的 SQL 两季都只取 `shares > 0` 的行（和 signals.yaml v5 数持有机构的口径一样），换成会报占位申报的机构，也不会凭空多出"新买""清仓" |
| CLO-117（#80）：05 按多季 id_map 重跑以后，只有最新一季 id_map 里的 CUSIP 有 `is_current` 的版本 | 第 4 题不再用 `is_current` 接 `DIM_SECURITY`，改成按持仓行的 `security_sk` 接（这一季该用的那一版）。现在 2025Q2 的 41 行 `security_sk` 都是 NULL（id_map 只有 2025Q3），清仓的 DHI 名字要等 05 按 32 季重跑后才有 |
| CLO-69：201 行交易日期是错的 | 201 行里，第 5 题那一周申报的有 0 行，HOOD 和 GETY 的也是 0 行（`clo69` 那条 SQL，06:59:39 UTC） |

```sql
SELECT COUNT(*) AS n_bad_date_lines,
       COUNT_IF(filing_date BETWEEN '2025-12-29' AND '2025-12-31') AS n_bad_in_last_week,
       COUNT_IF(issuer_cik IN ('0001783879', '0001898496')) AS n_bad_hood_or_gety
FROM INSIDERS.MART.FACT_INSIDER_TXN
WHERE transaction_date < '2006-01-01' OR transaction_date > '2027-12-31'
```

1 行。一行就是整张表的一个汇总：`n_bad_date_lines` = 201，`n_bad_in_last_week` = 0，`n_bad_hood_or_gety` = 0。

---

## 第 1 题：2025Q3 哪些公司是"高管在卖、基金在买"？

**问题原文**："2025Q3 有哪些公司被标成高管在卖、基金在买（cell A）？一共几家？四个组各几家？"

**预期工具**：`flagged_companies(quarter="2025Q3")`。`cell` 默认是 `sell_buy`，`limit` 默认 100。

**核对 SQL**（不读 view，直接读 view 的来源表）：

```sql
SELECT cell, COUNT(*) AS n_companies
FROM INSIDERS.MART.SIGNAL_COMPANY_QUARTER
WHERE quarter = '2025Q3' AND in_universe
GROUP BY cell
ORDER BY cell
```

```sql
SELECT COUNT(*) AS n_candidates, COUNT_IF(in_universe) AS n_universe,
       MIN(event_date) AS event_date, MIN(config_version) AS config_version,
       (SELECT LISTAGG(ticker, ', ') WITHIN GROUP (ORDER BY ticker)
          FROM (SELECT ticker FROM INSIDERS.MART.SIGNAL_COMPANY_QUARTER
                WHERE quarter = '2025Q3' AND in_universe AND cell = 'sell_buy'
                ORDER BY ticker, issuer_cik LIMIT 5)) AS first_5_tickers
FROM INSIDERS.MART.SIGNAL_COMPANY_QUARTER
WHERE quarter = '2025Q3'
```

**答案**（06:59:37 UTC）：

| | 工具 `summary` | SQL |
|---|--:|--:|
| 候选公司 `n_candidates` | 5,885 | 5,885 |
| universe `n_universe` | 3,709 | 3,709 |
| A `sell_buy`（高管卖、基金买） | **101** | 101 |
| B `sell_nobuy` | 324 | 324 |
| C `nosell_buy` | 641 | 641 |
| D `nosell_nobuy` | 2,643 | 2,643 |
| 事件日 / `config_version` | 2025-11-14 / 3 | 2025-11-14 / 3 |
| 按 ticker 排的前 5 家 | AAOI、AEHR、AIR、AIRO、ALAB | 同左 |

- 第一条 SQL 返回 4 行，一行 = 一个组，值是 2025Q3 universe 里这个组的公司数。4 组加起来是 3,709。第二条 SQL 返回 1 行，是这个季度的汇总。
- 工具的 `companies` 返回 100 行，一行 = cell A 的一家公司，`truncated = true`。

**追问**："那 2024Q4 呢？" → `flagged_companies(quarter="2024Q4")`。返回 `n_candidates = 0`，`available_quarters` 只有 2025Q3（5,885 / 3,709），`note` 写着"no data for that quarter, not zero flagged companies"。Claude 应该回答"没有 2024Q4 的数据"，不能回答"0 家"。

**注意点**：

- cell A 有 101 家，`limit` 默认 100，所以列表少 1 家，`truncated = true`。总数要用 `summary.n_sell_buy`，不能用 `companies.row_count`。要列全的话传 `limit=200`。
- 101 家是 v3 的口径：`n_holders` 数的是主 CUSIP 的 13F 申报人；高管信号排除 10b5-1，只数事件日以前申报的 Form 4。
- **别和 check-in 的 105 家混用**：`docs/results/checkin_2025q3_summary.md`（CLO-71，用的是 11/14 的 MART）里 A 组是 105 家，今天的 MART 是 101 家。11/14 的 MART 已经不在了，两边差 4 家，具体是哪些公司进出、为什么变，没有查（未验证）。slides 和录像里要用同一个口径。

---

## 第 2 题：Robinhood（HOOD）为什么在 cell A？是谁在卖？

**问题原文**："Robinhood（HOOD）2025Q3 为什么被分到 cell A？是哪几位高管在卖？"

**预期工具**：`company_timeline(company="HOOD", transaction_code="S", limit=150)`。用默认的 `limit=50` 会出问题，见注意点。

**核对 SQL**：按 spec 3.1 和 `06_signal_quarter.sql` 第 3 节的规则，重新数 HOOD 2025Q3 的卖出者。规则是：Form 4、Table I、代码 S、不是 10b5-1、事件日 2025-11-14 当时有效的版本、officer 或 director，一份申报只算 `owner_cik` 最小的那个人。

```sql
WITH f AS (
  SELECT t.accession, t.shares, t.value_usd
  FROM INSIDERS.MART.FACT_INSIDER_TXN t
  WHERE t.issuer_cik = '0001783879' AND t.quarter = '2025Q3'
    AND t.document_type IN ('4', '4/A') AND t.table_kind = 'N'
    AND t.transaction_code = 'S' AND NOT t.is_10b5_1
    AND t.filing_date <= '2025-11-14' AND t.root_filing_date <= '2025-11-14'
    AND (t.superseded_filing_date IS NULL OR t.superseded_filing_date > '2025-11-14')
), p AS (
  SELECT a.accession, MIN(b.owner_cik) AS person_cik
  FROM (SELECT DISTINCT accession FROM f) a
  JOIN INSIDERS.MART.BRIDGE_FILING_OWNER b
    ON b.accession = a.accession AND (b.is_officer OR b.is_director)
  GROUP BY a.accession
)
SELECT p.person_cik, b.owner_name_as_filed, b.officer_title, b.is_officer, b.is_director, p.accession,
       COUNT(*) AS n_lines, SUM(f.shares) AS shares, SUM(f.value_usd) AS value_usd
FROM p
JOIN INSIDERS.MART.BRIDGE_FILING_OWNER b ON b.accession = p.accession AND b.owner_cik = p.person_cik
JOIN f ON f.accession = p.accession
GROUP BY p.person_cik, b.owner_name_as_filed, b.officer_title, b.is_officer, b.is_director, p.accession
ORDER BY b.owner_name_as_filed
```

基金这边：从 `FACT_FUND_HOLDING` 重新数主 CUSIP 的持有机构，再算 2025Q3 "在买"的门槛：

```sql
SELECT s.n_insider_sellers, s.n_holders_prev, s.n_holders, s.holder_growth_pct, s.holder_growth_pctile, s.cell,
       (SELECT COUNT(DISTINCT fund_cik) FROM INSIDERS.MART.FACT_FUND_HOLDING
         WHERE cusip = s.primary_cusip AND quarter = '2025Q2') AS holders_2025q2_recount,
       (SELECT COUNT(DISTINCT fund_cik) FROM INSIDERS.MART.FACT_FUND_HOLDING
         WHERE cusip = s.primary_cusip AND quarter = '2025Q3') AS holders_2025q3_recount,
       (SELECT PERCENTILE_CONT(0.80) WITHIN GROUP (ORDER BY holder_growth_pct)
          FROM INSIDERS.MART.SIGNAL_COMPANY_QUARTER WHERE quarter = '2025Q3' AND in_universe) AS growth_cutoff
FROM INSIDERS.MART.SIGNAL_COMPANY_QUARTER s
WHERE s.issuer_cik = '0001783879' AND s.quarter = '2025Q3'
```

**答案**（06:59:37 UTC）：

- 工具：`cik` = 0001783879。`signal_quarters` 1 行（一行 = 一个信号季度），`cell = sell_buy`。
- **高管在卖**：`n_insider_sellers` = 5，不少于 3 人。第三个人进来的那份申报是 2025-08-19 交的（`insider_signal_date`）。
- **基金在买**：持有机构 1,007 → 1,234，增长 `holder_growth_pct` = 0.2254（+22.5%）。这个季度 universe 3,709 家的 `PERCENTILE_CONT(0.80)` 是 0.0989，HOOD 比它高，排在 0.921 分位，`is_fund_buying = true`。
- 第一条 SQL 返回 5 行，一行 = 一份算进去的 Form 4。这里正好一人一份，也就是 5 个人：

| 申报人 | 身份 | 行数 | 股数 | 金额（美元） |
|---|---|--:|--:|--:|
| Tenev Vladimir | CEO，也是 director | 5 | 3,525,932 | 403,974,607.13 |
| Bhatt Baiju | director | 2 | 1,578,939 | 157,863,583.38 |
| Malka Meyer | director | 3 | 1,173,808 | 121,934,994.36 |
| Gallagher Daniel Martin Jr | Chief Legal Officer | 1 | 225,000 | 22,493,250.00 |
| Warnick Jason | CFO | 1 | 100,000 | 11,093,000.00 |
| 合计 | 5 人 | 12 | 6,603,679 | 717,359,434.87 |

- 第二条 SQL 返回 1 行：重新数出来的持有机构是 1,007 / 1,234，和信号表一样；门槛 0.0989。
- 工具和 SQL 对上了：工具的 `transactions` 里 2025Q3、不是 10b5-1、Form 4、officer 或 director 的行，正好是这 5 份申报、12 行，股数和金额都一样。

**注意点**：

- **`limit` 默认 50 不够**：交易按日期从新到旧排，HOOD 2025Q4 的 S 行就有 99 行，所以前 50 行全是 2025Q4，看不到 2025Q3（`truncated = true`）。`limit=150` 时返回 150 行，2025Q3 的 31 行都在里面。也可以改用 `run_readonly_sql` 只查 2025Q3。
- **不能直接从交易列表数人头**：2025Q3 的 S 行一共 31 行、20 份申报、7 个申报人，其中 19 行是 10b5-1 计划内的。直接数会得到 7 人，信号是 5 人。要先筛掉 `is_10b5_1`，只留 Form 4，只留 officer 或 director。另外，工具用的是 `is_current_version`（现在知道的最新一版），信号用的是事件日当时有效的版本；HOOD 这一季算进去的 5 份申报，两种版本下是同一批。下面这条 SQL 查的就是"直接数"会得到的数（07:00:45 UTC，1 行：7 个申报人、20 份申报、31 个"交易行 × 申报人"）：

```sql
SELECT COUNT(DISTINCT b.owner_cik) n_owners_all_q3_s_lines, COUNT(DISTINCT t.accession) n_filings, COUNT(*) n_line_owner_pairs
FROM INSIDERS.MART.FACT_INSIDER_TXN t JOIN INSIDERS.MART.BRIDGE_FILING_OWNER b ON b.accession=t.accession
WHERE t.issuer_cik='0001783879' AND t.quarter='2025Q3' AND t.table_kind='N' AND t.transaction_code='S' AND t.is_current_version
```

- 持有机构数是 v3 的口径，只数主 CUSIP 770700102 的 13F 申报人。

---

## 第 3 题：HOOD 被标记以后跑赢 SPY 了吗？

**问题原文**："HOOD 被标记以后，股价跑赢 SPY 了吗？按事件日后第一个交易日的收盘价入场，看 30、90、180 个交易日。"

**预期工具**：`run_readonly_sql(sql=...)`，SQL 就是下面这条。事件日 2025-11-14 来自第 2 题的 `signal_quarters`。工具说明里写了"Prices are not included; read MART.FACT_DAILY_PRICE with run_readonly_sql"。

```sql
WITH entry AS (
  SELECT MIN(date) AS entry_date
  FROM INSIDERS.MART.DIM_DATE
  WHERE is_trading_day AND date > '2025-11-14'
), win AS (
  SELECT e.entry_date, w.n, dx.date AS exit_date
  FROM entry e
  JOIN INSIDERS.MART.DIM_DATE d0 ON d0.date = e.entry_date
  CROSS JOIN (SELECT column1 AS n FROM VALUES (30), (90), (180)) w
  JOIN INSIDERS.MART.DIM_DATE dx ON dx.trading_day_seq = d0.trading_day_seq + w.n
)
SELECT w.n AS window_trading_days, w.entry_date, w.exit_date,
       h0.close_adj_usd AS hood_entry_usd, h1.close_adj_usd AS hood_exit_usd,
       s0.close_adj_usd AS spy_entry_usd, s1.close_adj_usd AS spy_exit_usd,
       h1.close_adj_usd / h0.close_adj_usd - 1 AS hood_return,
       s1.close_adj_usd / s0.close_adj_usd - 1 AS spy_return,
       (h1.close_adj_usd / h0.close_adj_usd - 1) - (s1.close_adj_usd / s0.close_adj_usd - 1) AS excess_return
FROM win w
LEFT JOIN INSIDERS.MART.FACT_DAILY_PRICE h0 ON h0.ticker = 'HOOD' AND h0.date = w.entry_date
LEFT JOIN INSIDERS.MART.FACT_DAILY_PRICE h1 ON h1.ticker = 'HOOD' AND h1.date = w.exit_date
LEFT JOIN INSIDERS.MART.FACT_DAILY_PRICE s0 ON s0.ticker = 'SPY' AND s0.date = w.entry_date
LEFT JOIN INSIDERS.MART.FACT_DAILY_PRICE s1 ON s1.ticker = 'SPY' AND s1.date = w.exit_date
ORDER BY w.n
```

**核对 SQL**：换一种写法，按交易日的个数核对出场日，再单独取每一天的价格：

```sql
WITH x AS (
  SELECT column1::DATE AS exit_date FROM VALUES ('2025-12-31'), ('2026-03-30'), ('2026-08-07')
), n AS (
  SELECT x.exit_date, COUNT(*) AS trading_days_after_entry
  FROM x JOIN INSIDERS.MART.DIM_DATE d
    ON d.is_trading_day AND d.date > '2025-11-17' AND d.date <= x.exit_date
  GROUP BY x.exit_date
)
SELECT n.exit_date, n.trading_days_after_entry,
       h0.close_adj_usd AS hood_entry_usd, h1.close_adj_usd AS hood_exit_usd,
       s0.close_adj_usd AS spy_entry_usd, s1.close_adj_usd AS spy_exit_usd,
       h1.snapshot_date
FROM n
JOIN INSIDERS.MART.FACT_DAILY_PRICE h0 ON h0.ticker = 'HOOD' AND h0.date = '2025-11-17'
JOIN INSIDERS.MART.FACT_DAILY_PRICE s0 ON s0.ticker = 'SPY' AND s0.date = '2025-11-17'
LEFT JOIN INSIDERS.MART.FACT_DAILY_PRICE h1 ON h1.ticker = 'HOOD' AND h1.date = n.exit_date
LEFT JOIN INSIDERS.MART.FACT_DAILY_PRICE s1 ON s1.ticker = 'SPY' AND s1.date = n.exit_date
ORDER BY n.exit_date
```

**答案**（06:59:39 UTC）：两条 SQL 都返回 3 行，一行 = 一个收益窗口。入场日是 2025-11-17（2025-11-14 之后的第一个交易日，算第 0 天），HOOD 入场价 115.41 美元，SPY 659.31 美元（`close_adj_usd`）。

| 窗口（交易日） | 出场日 | HOOD 出场价 | HOOD 收益 | SPY 出场价 | SPY 收益 | 超额收益 |
|--:|---|--:|--:|--:|--:|--:|
| 30 | 2025-12-31 | 112.43 | −2.58% | 677.50 | +2.76% | **−5.34 个百分点** |
| 90 | 2026-03-30 | 64.52 | −44.09% | 627.23 | −4.87% | **−39.23 个百分点** |
| 180 | 2026-08-07 | 93.60 | −18.90% | 771.38 | +17.00% | **−35.90 个百分点** |

核对 SQL 数出来，入场日到三个出场日之间正好是 30 / 90 / 180 个交易日；6 个价格和工具的结果一样；价格快照日是 2026-11-27。

**注意点**：

- **这是一家公司的例子，不是回测结论**。"高管对还是基金对"要看 cell A 全部公司的超额收益：check-in 的一个季度在 CLO-71（`snowflake/08_checkin_result.sql`，结果在 `docs/results/checkin_2025q3_summary.md`），全部 31 个季度在 CLO-72 / 73（`MART.EVENT_RETURN`，现在 MART 里还没有这张表）。演示时要讲清楚这一点，不要用 HOOD 一家说明高管对了。
- **和 check-in 的算法对过**：把 `08_checkin_result.sql` 建 `CR_ROWS` 的那条 SELECT 单独拿出来，加上 `AND s.issuer_cik = '0001783879'`，表名补全成 `INSIDERS.MART.*`，不建临时表直接跑（07:04:21 UTC，3 行，一行 = HOOD × 一个窗口）。入场日、出场日、4 个价格和 3 个超额收益和上表完全一样，`is_truncated` 都是 false。
- 入场、出场的规则按 `signals.yaml` 的 `returns`：入场是事件日后第一个交易日的收盘价，出场是 `trading_day_seq + N`，用 `close_adj_usd`。三个出场日都有价，用不到"往前找 5 个交易日"那条规则，也没有截断。
- 复权价会追溯修改（spec 5.5），换了快照，数字可能会变。

---

## 第 4 题：Berkshire 上一季新买了什么？

**问题原文**（Linear 原题"Berkshire 上个季度新买了什么？"，改写成数据里有的季度）："Berkshire Hathaway 在 2025Q3（MART 里最新一季 13F，期末 2025-09-30）新买了什么？清仓了什么？"

**预期工具**：两次 `run_readonly_sql`。

1. 先找机构的 CIK：

```sql
SELECT f.fund_cik, f.name,
       (SELECT COUNT(*) FROM INSIDERS.MART.FACT_FUND_HOLDING h
         WHERE h.fund_cik = f.fund_cik AND h.quarter IN ('2025Q2', '2025Q3')) AS n_holding_rows
FROM INSIDERS.MART.DIM_FUND f
WHERE f.name ILIKE '%BERKSHIRE HATHAWAY%'
ORDER BY f.fund_cik
```

2. 再比 2025Q3 和 2025Q2 的持仓：

```sql
WITH q3 AS (
  SELECT cusip, security_sk, shares, value_usd FROM INSIDERS.MART.FACT_FUND_HOLDING
  WHERE fund_cik = '0001067983' AND quarter = '2025Q3' AND shares > 0
), q2 AS (
  SELECT cusip, security_sk, shares, value_usd FROM INSIDERS.MART.FACT_FUND_HOLDING
  WHERE fund_cik = '0001067983' AND quarter = '2025Q2' AND shares > 0
), c AS (
  SELECT COALESCE(q3.cusip, q2.cusip) AS cusip,
         COALESCE(q3.security_sk, q2.security_sk) AS security_sk,
         CASE WHEN q2.cusip IS NULL THEN 'new'
              WHEN q3.cusip IS NULL THEN 'exited'
              WHEN q3.shares > q2.shares THEN 'added'
              WHEN q3.shares < q2.shares THEN 'trimmed'
              ELSE 'unchanged' END AS change,
         q2.shares AS shares_2025q2, q3.shares AS shares_2025q3,
         q2.value_usd AS value_usd_2025q2, q3.value_usd AS value_usd_2025q3
  FROM q3 FULL OUTER JOIN q2 ON q2.cusip = q3.cusip
), named AS (
  -- the version the holding row points to: 05 links each 13F row to the DIM_SECURITY version valid on
  -- the quarter's period end (security_sk), so no is_current is needed
  SELECT c.*, s.ticker, s.name_13f, s.title_13f
  FROM c
  LEFT JOIN INSIDERS.MART.DIM_SECURITY s ON s.security_sk = c.security_sk
)
SELECT change, cusip, ticker, name_13f, title_13f,
       shares_2025q2, shares_2025q3, value_usd_2025q2, value_usd_2025q3,
       COUNT(*) OVER (PARTITION BY change) AS n_in_group
FROM named
ORDER BY change, cusip
```

为什么不用 `DIM_SECURITY.is_current` 接名字：CLO-117（#80）以后，只有最新一季 id_map 里的 CUSIP 有当前版本；不在最新一季 id_map 里的 CUSIP（没人持有了，或者持有的机构不到 2 家）一个当前版本都没有，`is_current` 一接，`ticker`、`name_13f` 就成了 NULL。持仓行的 `security_sk` 是 05 按季度末那天有效的版本接的，指向这一季该用的那一版，所以按它接。现在 MART 的 id_map 只有 2025Q3，2025Q2 的持仓行 `security_sk` 都是 NULL：只在 2025Q2 出现的 CUSIP（清仓的 DHI）今天跑这条 SQL，`ticker`、`name_13f` 是空的；32 季 id_map 加载、05 重跑以后才会接上（未验证，12/8 数据冻结后用 AGENT 重核）。两季都只取 `shares > 0` 的行：0 股的占位行不算持有（CLO-119，signals.yaml v5）。

**核对 SQL**：用 `EXCEPT` 比两个季度的 CUSIP 集合，再核对两季的合计，并用隐含价格检查金额单位（CLO-118）：

```sql
SELECT 'new' AS change, cusip FROM (
  SELECT cusip FROM INSIDERS.MART.FACT_FUND_HOLDING WHERE fund_cik = '0001067983' AND quarter = '2025Q3' AND shares > 0
  EXCEPT
  SELECT cusip FROM INSIDERS.MART.FACT_FUND_HOLDING WHERE fund_cik = '0001067983' AND quarter = '2025Q2' AND shares > 0)
UNION ALL
SELECT 'exited', cusip FROM (
  SELECT cusip FROM INSIDERS.MART.FACT_FUND_HOLDING WHERE fund_cik = '0001067983' AND quarter = '2025Q2' AND shares > 0
  EXCEPT
  SELECT cusip FROM INSIDERS.MART.FACT_FUND_HOLDING WHERE fund_cik = '0001067983' AND quarter = '2025Q3' AND shares > 0)
ORDER BY 1, 2
```

```sql
SELECT h.quarter, COUNT(*) AS n_rows, COUNT(DISTINCT h.source_accession) AS n_filings,
       MIN(h.filing_date) AS filing_date, BOOLOR_AGG(h.is_amendment) AS any_amendment,
       COUNT_IF(h.shares = 0) AS n_zero_share_rows, SUM(h.value_usd) AS value_usd
FROM INSIDERS.MART.FACT_FUND_HOLDING h
WHERE h.fund_cik = '0001067983' AND h.quarter IN ('2025Q2', '2025Q3')
GROUP BY h.quarter
ORDER BY h.quarter
```

```sql
SELECT h.cusip, h.shares, h.value_usd, h.value_usd / h.shares AS implied_price_usd,
       p.close_raw_usd AS close_raw_usd_on_period_end, h.period_end_date
FROM INSIDERS.MART.FACT_FUND_HOLDING h
JOIN INSIDERS.MART.DIM_SECURITY s ON s.security_sk = h.security_sk
LEFT JOIN INSIDERS.MART.FACT_DAILY_PRICE p ON p.ticker = s.price_ticker AND p.date = h.period_end_date
WHERE h.fund_cik = '0001067983' AND h.quarter = '2025Q3' AND h.cusip = '02079K305'
```

**答案**（06:59:39 UTC）：

- 找 CIK 的 SQL 返回 3 行，一行 = `DIM_FUND` 里名字带 "Berkshire Hathaway" 的一家 13F 申报机构。两季有持仓行的只有 **0001067983 Berkshire Hathaway Inc**（82 行，两季各 41 行）。Homestate Insurance、Life Insurance Co of Nebraska 都是 0 行。
- 比持仓的 SQL 返回 42 行，一行 = 两季里至少一季持有的一只证券（CUSIP）：新买 1、清仓 1、加仓 6、减仓 5、不变 29。
- **新买**：**Alphabet A 类股（GOOGL，CUSIP 02079K305），17,846,142 股，`value_usd` 4,338,397,121**（约 43.4 亿美元）。
- **清仓**：D.R. Horton（DHI，CUSIP 23331A109），2025Q2 时持有 1,485,350 股，`value_usd` 191,491,322。
- 加仓（6 只）：CB、SIRI、DPZ、LEN、LAMR、LEN-B。减仓（5 只）：AAPL（280,000,000 → 238,212,764 股）、BAC、DVA、VRSN、NUE。
- `EXCEPT` 的 SQL 返回 2 行（新买 02079K305，清仓 23331A109），和工具一样。
- 合计的 SQL 返回 2 行，一行 = 一季：

| 季度 | 持仓行 | 申报份数 | 申报日 | 更正版 | 0 股的行 | `value_usd` 合计 |
|---|--:|--:|---|---|--:|--:|
| 2025Q2 | 41 | 1 | 2025-08-14 | 无 | 0 | 257,521,776,925 |
| 2025Q3 | 41 | 1 | 2025-11-14 | 无 | 0 | 267,334,501,955 |

  工具那 42 行按季度加起来，行数和金额与这张表一样。这两个合计假设 Berkshire 每一行的金额单位都一样，只用 GOOGL 一行验过单位（下一条）；CLO-118 写明 2025 年部分 13F 的 `value_usd` 小了 1000 倍，`value_usd` 不能当准确金额用（`docs/gold_13f_fund_buying.md`），演示时金额只说量级。
- 隐含价格的 SQL 返回 1 行：GOOGL 持仓 4,338,397,121 / 17,846,142 = 243.10 美元。价格表 2025-09-30 的 `close_raw_usd` 是 242.51 美元，所以金额单位是美元，不是千美元。
- 12/6 00:18–00:20 UTC（TRANSFORMER，MART 还没按 #80 和 32 季 id_map 重跑 05）按改过的 SQL 重跑：比持仓的 SQL 42 行，五组还是新买 1、清仓 1、加仓 6、减仓 5、不变 29，新买那行是 GOOGL / ALPHABET INC。清仓的 DHI 那行 `ticker`、`name_13f` 是 NULL：它只在 2025Q2 出现，而现在 2025Q2 的持仓行没有 `security_sk`（id_map 只有 2025Q3）。另有一行 Liberty Media（531229854）`ticker` 是 NULL，是 `DIM_SECURITY` 那一版本来就没有 ticker（`name_13f` 是 LIBERTY MEDIA CORP DEL），和接法无关。`EXCEPT` 2 行、合计 2 行和上面一样，隐含价格 1 行（243.10 对 242.51）。32 季 id_map 加载、05 重跑以后，DHI 那行应该接上 2025-06-30 有效的版本（未验证），12/8 数据冻结后用 AGENT 重核时确认。

**注意点**：

- "上个季度"按 MART 算，就是 2025Q3。STAGING 里 13F 已经有 2026Q2 的申报（Berkshire 2026-08-14 交的），但 MCP 只读 MART，所以 Claude 只能答 2025Q3。下面这条 SQL 是 TRANSFORMER 在 STAGING 里查的，AGENT 读不到（07:00:45 UTC，7 行，一行 = Berkshire 的一份 13F 申报）。期末 2025-09-30 的只有 2025-11-14 交的那一份 13F-HR，没有更正版：

```sql
SELECT accession_number, filing_date, submissiontype, periodofreport, source_period
FROM INSIDERS.STAGING.FORM13F_SUBMISSION WHERE cik = '0001067983' AND periodofreport >= '2025-03-31' ORDER BY periodofreport, filing_date
```

- `FACT_FUND_HOLDING` 一行是"机构 × CUSIP × 季度"，已经把 13F INFOTABLE 的多行合起来了；只算 `SH`、不算期权；只算事件日以前交的申报（spec 3.2）。"新买"指上一季没有这只 CUSIP、这一季有。同一家公司的另一类股也算另一只证券；这次新买的 GOOGL，2025Q2 也没有 Alphabet 的 C 类股（GOOG），所以确实是新建仓。
- 名字搜 "BERKSHIRE" 会搜到 8 家机构（`SELECT fund_cik, name FROM INSIDERS.MART.DIM_FUND WHERE name ILIKE '%BERKSHIRE%'`，06:50:33 UTC，8 行），搜 "BERKSHIRE HATHAWAY" 也有 3 家，要看哪一家真有持仓。

---

## 第 5 题：2025 年最后一周，哪家公司的高管集中卖出？

**问题原文**（Linear 原题"这周哪家公司的高管集中卖出？"。12/2 时 MART 的 Form 4 到 2025-12-31 为止，所以改成那一周；12/6 以后 MART 里还有实时 feed 的两天，Frank 12/6 定了明确问 2025 年最后一周，答案不变，CLO-128）："Form 4 申报日在 2025-12-29 到 2025-12-31（2025 年最后一周）的，哪家公司卖出的高管最多？"

"集中卖出"的口径沿用 spec 3.1 数人头的规则：Form 4 / 4A、Table I、代码 S、officer 或 director、一份申报只算 `owner_cik` 最小的那个人。不同的是，**按申报日划这一周**，用现在的最新版本（`is_current_version`），10b5-1 不排除，单独列出不是 10b5-1 的人数。

**预期工具**：

1. `run_readonly_sql(sql=...)`，SQL 就是下面这条：

```sql
WITH s AS (
  SELECT DISTINCT t.issuer_cik, t.accession, t.is_10b5_1
  FROM INSIDERS.MART.FACT_INSIDER_TXN t
  WHERE t.filing_date BETWEEN '2025-12-29' AND '2025-12-31'
    AND t.document_type IN ('4', '4/A') AND t.table_kind = 'N'
    AND t.transaction_code = 'S' AND t.is_current_version
), rep AS (
  SELECT s.issuer_cik, s.accession, BOOLOR_AGG(s.is_10b5_1) AS any_10b5_1, MIN(b.owner_cik) AS person_cik
  FROM s
  JOIN INSIDERS.MART.BRIDGE_FILING_OWNER b
    ON b.accession = s.accession AND (b.is_officer OR b.is_director)
  GROUP BY s.issuer_cik, s.accession
)
SELECT r.issuer_cik, c.name AS company_name,
       COUNT(DISTINCT r.person_cik) AS n_sellers,
       COUNT(DISTINCT IFF(NOT r.any_10b5_1, r.person_cik, NULL)) AS n_sellers_not_10b5_1,
       COUNT(*) AS n_filings
FROM rep r
LEFT JOIN INSIDERS.MART.DIM_COMPANY c ON c.cik = r.issuer_cik AND c.is_current
GROUP BY r.issuer_cik, c.name
ORDER BY n_sellers DESC, r.issuer_cik
LIMIT 5
```

2. 再看第一名的明细：`company_timeline(company="GETY", transaction_code="S", limit=20)`。

**核对 SQL**：不取代表人，直接数 GETY 这一周的申报人、行数、股数和金额；再确认 2025 年的最后申报日：

```sql
SELECT COUNT(DISTINCT b.owner_cik) AS n_owners, COUNT(DISTINCT t.accession) AS n_filings,
       COUNT(*) AS n_lines, SUM(t.shares) AS shares, SUM(t.value_usd) AS value_usd,
       MIN(t.transaction_date) AS first_txn, MAX(t.transaction_date) AS last_txn,
       MIN(t.price_per_share_usd) AS min_price, MAX(t.price_per_share_usd) AS max_price,
       COUNT_IF(t.is_10b5_1) AS n_lines_10b5_1,
       COUNT_IF(NOT (b.is_officer OR b.is_director)) AS n_not_officer_director
FROM INSIDERS.MART.FACT_INSIDER_TXN t
JOIN INSIDERS.MART.BRIDGE_FILING_OWNER b ON b.accession = t.accession
WHERE t.issuer_cik = '0001898496'
  AND t.filing_date BETWEEN '2025-12-29' AND '2025-12-31'
  AND t.document_type IN ('4', '4/A') AND t.table_kind = 'N'
  AND t.transaction_code = 'S' AND t.is_current_version
```

```sql
SELECT MAX(IFF(YEAR(filing_date) = 2025, filing_date, NULL)) AS last_filing_date_2025,
       MAX(filing_date) AS last_filing_date_all,
       COUNT_IF(filing_date BETWEEN '2025-12-29' AND '2025-12-31') AS n_lines_in_week,
       COUNT(DISTINCT IFF(filing_date BETWEEN '2025-12-29' AND '2025-12-31', filing_date, NULL)) AS n_filing_days_in_week
FROM INSIDERS.MART.FACT_INSIDER_TXN
```

**答案**（06:59:40 UTC）：

- 排名的 SQL 返回 5 行，一行 = 一家公司（发行人 CIK）：

| 名次 | 公司 | 卖出的高管（人） | 其中不是 10b5-1 的 | 申报份数 |
|--:|---|--:|--:|--:|
| 1 | **Getty Images Holdings（GETY，0001898496）** | **11** | 11 | 11 |
| 2 | SoundHound AI（0001840856） | 7 | 4 | 7 |
| 3 | Alignment Healthcare（0001832466） | 5 | 5 | 5 |
| 4 | Nano Nuclear Energy（0001923891） | 5 | 0 | 5 |
| 5 | Jack in the Box（0000807882） | 4 | 4 | 4 |

- 核对 SQL 返回 1 行：GETY 这一周 11 个申报人、11 份申报、12 行交易，一共 82,776 股，105,125.52 美元。交易日都是 2025-12-24，价格都是 1.27 美元（加权平均）。10b5-1 的行是 0，不是 officer 或 director 的也是 0。11 人里有 CEO（Peters Craig Warren，也是 director）、CFO、General Counsel 等。
- `company_timeline(GETY, S, 20)` 返回 20 行，`truncated = true`。其中申报日在这一周的 12 行，股数和金额与核对 SQL 一样，都是 2025-12-30 交的。它的 `signal_quarters`：GETY 2025Q3 在 `sell_nobuy`（cell B），`n_insider_sellers` = 12，持有机构 96 → 97。
- 第二条核对 SQL 返回 1 行：2025 年的最后申报日是 2025-12-31；这一周（3 个申报日）一共 3,016 行交易，什么代码、哪个 Table 都算在内。`last_filing_date_all` 是 2026-12-01（12/6 AGENT 重跑，CLO-128）：实时 feed 的申报在 MART 里，所以题目要写明 2025 年。

**注意点**：

- **"集中卖出"不一定是坏消息**。GETY 这 11 份申报的脚注都写着 "non-discretionary sales to cover mandatory tax withholding obligations in connection with the vesting and settlement of restricted stock units"，也就是 RSU 归属时卖股交税。脚注还说这些卖出 "were effected pursuant to Rule 10b5-1 trading plan instructions"，但 10b5-1 的勾选框没勾，所以 `is_10b5_1 = false`。这是 TRANSFORMER 在 `STAGING.FOOTNOTE` 里查的（07:00:44 UTC，1 行：11 份里 11 份有这段话）。AGENT 读不到 STAGING，MCP 里的 Claude 只看得到"11 个人都在 1.27 美元卖了一点"，看不到原因：

```sql
SELECT COUNT(*) n_filings_in_week, COUNT_IF(EXISTS (SELECT 1 FROM INSIDERS.STAGING.FOOTNOTE f WHERE f.accession=a.accession AND f.footnote_text ILIKE '%sales to cover%')) n_sell_to_cover
FROM (SELECT DISTINCT accession FROM INSIDERS.MART.FACT_INSIDER_TXN WHERE issuer_cik='0001898496' AND filing_date BETWEEN '2025-12-29' AND '2025-12-31' AND table_kind='N' AND transaction_code='S') a
```

- 同样的情况也进了信号：下面这条 SQL 按 06 第 3 节的条件数 GETY 2025Q3 算进高管信号的申报（Form 4 / 4/A、Table I、代码 S、不是 10b5-1、交易日在这一季；officer 或 director，一份申报算 `owner_cik` 最小的那个人；事件日 2025-11-14 当时有效的版本：申报日和原件申报日都不晚于事件日，事件日以前没有被 4/A 取代）。结果是 13 份申报、12 个人（有一个人 9/12、9/26 各交了一份），12 就是 `SIGNAL_COMPANY_QUARTER.n_insider_sellers`；13 份的脚注都有 "sales to cover"（12/6 00:10:05 UTC，TRANSFORMER，1 行）。不加 06 那几个条件的话，也是 13 份：13 份都是原件、都由 officer 或 director 申报、都在 9/12 或 9/26 交的、没有被取代。spec 3.1 规定 2023-04 以后只看勾选框，所以按规则这些都算"高管在卖"。要不要排除这种卖股交税，是信号定义（CLO-24）的问题，这里只记下来：

```sql
WITH sq AS (
  SELECT issuer_cik, quarter, event_date, n_insider_sellers FROM INSIDERS.MART.SIGNAL_COMPANY_QUARTER
  WHERE issuer_cik = '0001898496' AND quarter = '2025Q3'
), lines AS (   -- 06 section 3: Form 4 / 4/A, Table I, code S, not 10b5-1, transaction date in the quarter
  SELECT DISTINCT t.accession, t.root_filing_date, t.filing_date, t.superseded_filing_date
  FROM INSIDERS.MART.FACT_INSIDER_TXN t JOIN sq ON sq.issuer_cik = t.issuer_cik AND sq.quarter = t.quarter
  WHERE t.document_type IN ('4', '4/A') AND t.table_kind = 'N' AND t.transaction_code = 'S' AND NOT t.is_10b5_1
), f AS (       -- officer or director, smallest owner CIK; the version counted on the event date (D4)
  SELECT l.accession, MIN(b.owner_cik) AS person_cik
  FROM lines l CROSS JOIN sq
  JOIN INSIDERS.MART.BRIDGE_FILING_OWNER b ON b.accession = l.accession AND (b.is_officer OR b.is_director)
  WHERE l.filing_date <= sq.event_date AND l.root_filing_date <= sq.event_date
    AND (l.superseded_filing_date IS NULL OR l.superseded_filing_date > sq.event_date)
  GROUP BY l.accession
)
SELECT (SELECT COUNT(*) FROM lines) AS n_filings_before_06_filters,
       COUNT(*) AS n_filings, COUNT(DISTINCT f.person_cik) AS n_people,
       (SELECT n_insider_sellers FROM sq) AS n_insider_sellers,
       COUNT_IF(EXISTS (SELECT 1 FROM INSIDERS.STAGING.FOOTNOTE x
                        WHERE x.accession = f.accession AND x.footnote_text ILIKE '%sales to cover%')) AS n_sell_to_cover
FROM f
```

  返回 1 行：`n_filings_before_06_filters` 13，`n_filings` 13，`n_people` 12，`n_insider_sellers` 12，`n_sell_to_cover` 13。

- 第 5 名是 4 人，不止一家公司是 4 人，`LIMIT 5` 按 `issuer_cik` 取了 Jack in the Box。演示时只讲第 1 名。
- 这一周按申报日划。交易日在 12 月最后几天、2026 年 1 月才申报的那些，不在 MART 里。
- 真正的"这周"：12/6 MART 重建后，实时 feed 的申报进了 `FACT_INSIDER_TXN`（申报日 2026-11-30 153 行、2026-12-01 649 行），中间 2026-01 到 2026-10 没有数据。演示按 Frank 12/6 的决定只问 2025 年最后一周。
