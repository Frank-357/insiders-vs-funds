# 数据源

每个数据源写清楚：**多大或多快、怎么拿到、我们有什么权利用它、难在哪**（课程评分项 2）。大小是 GCS 上实测的，不是提案时的估计；取数方法见每一节的命令。新发现先写进对应 issue 的评论，再把结论更新到这里。

## 一览（slides 直接用）

| 数据 | 大小或速率 | 怎么拿到 | 使用权 |
|---|---|---|---|
| **Form 3/4/5**（高管交易）2006Q1–2026Q3 | 压缩 **0.93 GB** / 解压约 5.67 GB，83 个季度文件；Table I 约 **720 万行**；每个工作日新增申报中位数 **474 份** | `sec_download.py --source form345` → GCS | 美国政府作品，公共领域 |
| **Form 4 实时**（EDGAR Atom feed） | 每 5 分钟轮询一次；12/1 在 Cloud Run 上实跑 **65 次**，收进 **221 份** live 申报，SEC 受理 → Cloud SQL 中位数 **177.6 秒**、p95 **384.4 秒**；之后暂停 | `ingestion/form4/poll.py`，Cloud Run Job `form4-poll` + Cloud Scheduler（`deploy/poller/`） | 同上 |
| **13F**（基金持仓）2013Q2 起 | 压缩 **3.05 GB** / 解压约 12.62 GB，54 个文件；持仓 **124,012,468 行** | `sec_download.py --source 13f` → GCS | 同上 |
| **FSN**（财报正文和附注）2009Q1–2026M10 | 压缩 **27.80 GB** / 解压约 **178.61 GB**，80 个文件；**只落了 GCS，没有进 pipeline**（第 3 节） | `sec_download.py --source fsn` → GCS | 同上 |
| **companyfacts + ticker 对照**（每日快照） | 每天约 **1.43 GB**（companyfacts 解压约 19.33 GB） | `sec_download.py --source daily`，每天一次 | 同上 |
| **每日股价**（含 SPY、复权价） | **172,402,620 行**，2018-05-01 → 2026-09-04（12/5 查询；CLO-63 时是 170,329,290 行），**延迟约 3 个月** | Snowflake Marketplace listing `GZTSZ290BV255` 共享进账号 | Snowflake Data Terms of Service（免费 listing，只在 Snowflake 内查询） |
| **CUSIP → ticker** | 按需查询；无 key **25 次/分 × 10 个** / 免费 key **25 次/6 秒 × 100 个** | OpenFIGI `/v3/mapping` | OpenFIGI 免费 API 条款，只缓存映射结果 |

**GCS 上 `raw/` 合计 50,354,775,055 字节（50.4 GB，压缩态，11/24 逐个对象加总）**，解压后约 **216 GB**；另有 Snowflake 里 1.7 亿行股价。
- 50.4 GB 的出处和量法见 [`docs/architecture/README.md`](architecture/README.md#数字的出处) 的"数字的出处"一节。check-in 时（11/13）同一种量法是 34,634,432,286 字节（34.63 GB）；多出来的 15,720,342,769 字节全是 11/14 以后每天的 companyfacts 和 ticker 快照（`raw/daily/`，33 个文件）。两个数相加对得上。
- 12/5 只读复量（`gcloud storage du -s`）：`raw/` 现在是 64,664,598,946 字节（64.7 GB），其中 form345 930,961,831、13f 3,051,500,359、fsn 27,799,444,474 字节，和上表一致；`raw/daily/` 已经涨到 32,882,692,282 字节。增长全在每日快照，所以引用时要带日期（11/24 是 50.4 GB）。
- 所以 50.4 GB 里有一部分是同一份 companyfacts 的多日副本，不全是不同的数据。不算每日快照，三个批量 SEC 源（Form 3/4/5、13F、FSN）压缩态合计约 31.8 GB（上表 0.93 + 3.05 + 27.80 GB 相加）。
- 解压估计是 5.67 + 12.62 + 178.61 + 19.33 GB，其中 FSN 和 companyfacts 的解压值来自 SEC 页面和 10/26 实测，没有重新解压验证。

## 满足"大数据"要求

课程要求数据"大于一台电脑"（或是实时 / 流式）。我们的论证分两条腿，每条都写清**哪些已经在云上处理了、哪些还没有**：

1. **量：raw 只放在云上，处理也在云上。**
   - 落地：GCS `raw/` 50.4 GB（压缩），解压约 216 GB，是常见笔记本内存的十倍以上，所以原始数据只落 GCS，不在本地留副本。其中 FSN 解压占 178.61 GB，但 FSN 只落了地、没有进 pipeline（第 3 节），这部分只能算"落地的量"，不能算"处理过的量"。
   - **13F 全部 54 个文件、124,012,468 行已经在 Snowflake 里**：`RAW.FORM13F_INFOTABLE` 和清洗后的 `STAGING.FORM13F_INFOTABLE` 都是 124,012,468 行（12/5 `SHOW TABLES`）。05 在 12/5 晚重跑了全部 32 季（2017Q4–2025Q3，CLO-72 第一阶段重跑），`MART.FACT_FUND_HOLDING` 现在是 **47,941,094 行**（一家机构 × 一只证券 × 一个季度）。
   - **Form 4 历史在 Cloud Run 上并行写进 Cloud SQL**：2017Q1–2025Q4 共 36 个季度、1,812,771 份申报、5,203,366 行交易，7 个任务并行，每个季度写完马上和 zip 对账，324 项 0 差异（CLO-114，11/30）；再同步进 Snowflake `RAW.CLOUDSQL_*`，加上 live 申报后是 1,813,088 份、5,204,343 行（CLO-47；12/5 `SHOW TABLES` 一致）。
   - **1.7 亿行股价只在 Snowflake 里查询**，不导出（第 5 节）。
   - **Databricks Spark（13F Bronze → Silver → Gold，54 期）**：代码在 main（`spark/`），在 Xinran 自己注册的 Databricks Free Edition 里跑。12/5 她跑完 Bronze → Silver（Bronze 1,200 秒、Silver 210 秒），接着跑了一次临时版 Gold（RUN_ID `20261205T230645Z`，用的是 PR #88 合并前的 branch 和旧 id_map）。**12/6 从 main（`0bd509a`）重跑 03 + 04，发布了正式版 Gold**（RUN_ID `20261206T191043Z`；03 用了 936 秒，04 用了 62 秒；Bronze、Silver 没重跑。Databricks 一侧的用时都取自 CLO-54 的评论，在她的 workspace 里，Snowflake 里查不到）。Snowflake 一侧核对过：`STAGING.GOLD_13F_FUND_BUYING` 146,833 行、31 季（2018Q1–2025Q3），`STAGING.GOLD_13F_HOLDERS_BY_CUSIP` 585,197 行、32 季（2017Q4–2025Q3），两张表的 `_RUN_ID` 都只有这一个；`OPS.GOLD_PUBLISH_LOG` 里两张表都和 manifest MATCH；Gold 的持有数和 Snowflake 自己从 `FACT_FUND_HOLDING` 数的逐个（季度, CUSIP）比，585,197 / 585,197 MATCH（[`docs/results/reconciliation.md`](results/reconciliation.md) 第 0、5 节，[`docs/results/pipeline_runs.md`](results/pipeline_runs.md) 第 5–7 步）。临时版只作为来历留在 `RAW`（CLO-54、CLO-56）。12/5 定的备选（改在 Snowflake 里用 `FACT_FUND_HOLDING` 算基金一侧，PR #93）没有用上，PR 已关闭。
2. **流入：有持续的新数据，管线按增量设计。** Form 4 每个工作日新增中位数 **474 份**申报；实时 poller 12/1 在 Cloud Run 上每 5 分钟跑一次、连续 65 次，SEC 受理到写进 Cloud SQL 中位 177.6 秒（第 1 节）。13F 每季度一批，companyfacts 每晚重建。这是每 5 分钟一次的微批（micro-batch），不是 Spark Structured Streaming。

## 1. Form 3/4/5 · 高管交易

- **来源**：[SEC Insider Transactions Data Sets](https://www.sec.gov/data-research/sec-markets-data/insider-transactions-data-sets)（季度批量）+ 实时的 [EDGAR current filings Atom feed](https://www.sec.gov/cgi-bin/browse-edgar?action=getcurrent&type=4&owner=only&count=100&output=atom)（`browse-edgar?action=getcurrent&type=4&owner=only`，每份申报再下载原始 XML，CLO-40 / CLO-43）。EDGAR daily index 只用来补 feed 漏掉的（`poll.py --backfill`），这个补漏 job（`form4-backfill`）写好了但没有部署。
- **大小 / 速率**：压缩 0.93 GB、83 个季度文件（2006Q1–2026Q3，另有 1 个字段文档）；Table I（非衍生品交易行）约 **720 万行**（由 CLO-75 报的 S 行 2,657,384 占 36.8% 反推，不是直接数的）；2026Q3 每个工作日申报中位数 **474 份**（只算 Form 4 是 464 份）。
- **怎么拿到**：`./.venv/bin/python ingestion/sec_download.py --source form345 --with-docs`，落在 `gs://<GCS_BUCKET>/raw/form345/<period>/`。2017Q1–2025Q4 再由 Cloud Run Job `form4-load-dataset` 7 路并行写进 Cloud SQL `ops`（CLO-114），同步进 Snowflake `RAW.CLOUDSQL_*`（CLO-47）。
- **实时那条路**（`ingestion/form4/poll.py`，部署见 [`deploy/poller/README.md`](../deploy/poller/README.md)）：Cloud Run Job `form4-poll`，由 Cloud Scheduler `form4-poll-every-5min`（`*/5 * * * *` UTC）触发。一次运行 = 拉一次 feed（最新 100 条，约 50 份申报），库里没有的 Form 4 / 4/A 下载 XML、解析、写进 Cloud SQL（`source = 'live'`），feed 的 `<updated>` 记成 `accepted_at_utc`。
- **实时实测（12/1，出处：Linear CLO-47 Tianrun 12/2 的评论）**：
  - Scheduler 从 12/1 21:50 UTC 到 12/2 03:10 UTC（ET 16:50–22:10）触发 **65 次**，`form4-poll` **65 次全部成功**；每次轮询本身最多 19.8 秒。
  - Scheduler 开了以后受理的 live 申报 **221 份**（215 份 4、6 份 4/A）。SEC 受理 → 写进 Cloud SQL（`loaded_at_utc − accepted_at_utc`）：最小 27.2 秒、**中位数 177.6 秒**、p90 328.1 秒、**p95 384.4 秒**、最大 404.2 秒，没有超过 10 分钟的。延迟大部分是在等下一次轮询。
  - 之后 Scheduler 暂停（PAUSED，没有删）。Cloud SQL → Snowflake 那时只有一次手动同步（66.5 秒）。12/6 同步已经部署成 Cloud Run Job `cloudsql-sync`（[`deploy/sync/README.md`](../deploy/sync/README.md)），手动触发，没有开定时，第一次跑 23.4 秒；poller 暂停期间没有新申报要同步，所以这一段仍然没有持续的延迟数据。
  - 只跑了约 5 小时 20 分钟；没有拿 daily index 核对这几个小时有没有漏（CLO-47 遗留第 3 条）。
- **已知问题**（详见 [`docs/eda/form4/form4_eda.md`](eda/form4/form4_eda.md)，CLO-75）：
  - **申报有延迟**：S（公开市场卖出）行只有 92% 在法定的 2 个工作日内申报。季度仍按**交易日**划（spec 3.1），但只算**申报日 ≤ 事件日**的 Form 4（事件日 = 季度末 + 45 天，遇周末或假日顺延，见 [`docs/signal_spec.md`](signal_spec.md) D4）。不设这个截止，就会把事件日那天还没公开的卖出算进来（look-ahead）。
  - **只有 S 和 P 行的价格可用**：A（授予）64% 的价格是 0，M（行权）13% 没有价格。
  - **10b5-1 勾选框 2023Q2 才有**，更早只能靠脚注文字判断。
  - **数据里有 typo**：820 行单行金额超过 20 亿美元（例如价格写成 $525,600,000/股）。仓库里**没有**加单行金额上限：信号只数不同的卖出人（`config/signals.yaml` 的 `insider_selling.min_distinct_people: 3`），不用金额，所以金额 typo 不影响信号；EDA 算卖出总额时把这 820 行去掉了（`ingestion/eda/form4_eda.py` 的 `SUSPECT_LINE_USD`）。要展示卖出金额的地方要先过滤。
  - **联合申报在批量数据里只出现一次**，而我们的 parser 是每个申报人一行，和 Cloud SQL 对账时要按申报人数去重。
  - 日期格式是 `DD-MON-YYYY`（例 `31-JUL-2025`），不是 ISO，COPY 进 Snowflake 要带 `DATE_FORMAT`（CLO-37）。
- **申报时效有两个口径，数差很多**（出处 [`form4_eda.md`](eda/form4/form4_eda.md) 第 3 节，CLO-75）：

  | 口径 | 范围 | 2 天内申报的比例 |
  |---|---|--:|
  | 日历日 ≤ 2（10/26 提案的估计，原来写在这份文档里） | — | 69% |
  | 日历日 ≤ 2 | 2026Q3、全部交易代码 | 67.1% |
  | 日历日 ≤ 2 | S 行、全部年份 | 71.1% |
  | **工作日 ≤ 2（法定期限的算法）** | **S 行、全部年份** | **92.2%**（2023 年起 93.6%） |

  差这么多，是因为周四交易、下周一申报是合规的（2 个工作日），但日历日是 4 天。这里的工作日只扣周末，没有扣美国法定假日，所以 92.2% 略偏低。法定期限按工作日算，所以我们用工作日口径；信号的截止也按申报日（事件日 = 季度末 + 45 天，顺延到交易日），不按交易日。

## 2. 13F · 基金持仓

- **来源**：[SEC Form 13F Data Sets](https://www.sec.gov/data-research/sec-markets-data/form-13f-data-sets)。
- **大小**：压缩 3.05 GB、54 个数据文件（2013Q2 起，另有 1 个字段文档）；持仓 **124,012,468 行**（实测，CLO-76）。单期 INFOTABLE 最大 330 万行、解压约 400 MB。全部 54 个文件已经加载进 Snowflake：`RAW.FORM13F_INFOTABLE`、`STAGING.FORM13F_INFOTABLE` 都是 124,012,468 行（12/5 `SHOW TABLES`）；`MART.FACT_FUND_HOLDING` 有 2017Q4–2025Q3 共 32 季、47,941,094 行（12/5 晚 05 重跑以后）。
- **怎么拿到**：`./.venv/bin/python ingestion/sec_download.py --source 13f --with-docs`，落在 `gs://<GCS_BUCKET>/raw/13f/<period>/`。
- **已知问题**（详见 `docs/eda/13f/thirteenf_eda.md`，CLO-76，随 PR #29 合并）：
  - **一个季度的申报会跨多个文件**：53 个季度里有 52 个如此（迟交和更正随后面的申报窗口发货），按文件分别数会把同一家机构数两次。必须按 `PERIODOFREPORT` 分组、并对（季度, CUSIP, 申报人 CIK）全局去重。
  - **`VALUE` 的单位在 2023-01-03 换过**：之前是千美元、之后是美元，而且**按申报日切**，同一个季度末会同时存在两种单位。
  - **按申报日换算以后，仍有申报差 1000 倍**（CLO-118，定为已知数据问题，不修）：有的机构没照规定的单位填。分三种：第 1 种按汇总页判断，第 2、3 种按每份申报的隐含股价（`VALUE ÷ SSHPRNAMT`）对季末收盘价判断明细实际用的单位（报告期 2018Q2 起才有股价）。
    1. 2023-01-03 以后交的、汇总页看得出来（自报合计 `TABLEVALUETOTAL` = 明细合计 × 1000）：**338 份、127 家、138,138 行**。
    2. 2023-01-03 以后交的、按市价判断明细仍按千美元填的：约 **9,278 份、1,561 家、402 万行**，在 `MART.FACT_FUND_HOLDING` 的 2025Q2、2025Q3 里占 7.3% 的行（CLO-118 12/4 的数，那时 MART 只有这两季）。其中汇总页看得出来的只有 329 份（第 1 种里对市价确认的那些）；其余约 8,949 份汇总页看不出来（典型情况是两页都按千美元填、汇总页对得上）。和第 1 种有重叠，份数不能相加。其中可能有一部分其实是金额对、股数大了 1000 倍，所以不能一律乘 1000。
    3. 2023-01-03 以前交的、明细已经按美元填、`snowflake/05_mart.sql` 又乘了 1000：约 **1,397 份、325 家、93 万行**（只数了报告期 2018Q2–2022Q3），会占这些季度 13F 金额合计的 86%–94%。
    - **05 跑完 32 季以后在 MART 里的实际数**（2026-12-06 只读查询，SQL 在下面）：第 3 种是 **1,129 份、272 家、372,700 行**（全在 2018Q2–2022Q3，占这 18 季 MART 行的 1.5%）；它们的 `value_usd` 在 18 季里有 15 季占全季合计的 85.9%–90.6%，另外 3 季是 46.1%（2018Q3）、77.8%（2019Q2）、76.3%（2020Q4）。第 2 种是 7,085 份、2,348,665 行，占 2022Q4–2025Q3 MART 行的 11.0%。MART 的数比上面少，一是 MART 只有这 32 季，而且每家机构每季只取事件日能看到的那份申报（迟交的、截止日以后的更正不进），二是判断方法略有不同：只看 MART 里有股价的行，每份申报取（`value_usd ÷ shares`）÷ 季末收盘价的中位数，在 10^2.5–10^3.5 之间算第 3 种、在 10^−3.5–10^−2.5 之间算第 2 种。用同样的方法算 2025Q2、2025Q3 的第 2 种是 291,318 行（7.2%），CLO-118 的数是 292,934 行（7.3%），两种方法很接近。

      <details><summary>查询（角色 TRANSFORMER，先 <code>USE SECONDARY ROLES NONE;</code>，只读）</summary>

      ```sql
      WITH td AS (  -- 每个季末之前最后一个交易日（SPY 有价）
        SELECT h.period_end_date, MAX(p.date) AS px_date
        FROM (SELECT DISTINCT period_end_date FROM INSIDERS.MART.FACT_FUND_HOLDING) h
        JOIN INSIDERS.MART.FACT_DAILY_PRICE p
          ON p.ticker = 'SPY' AND p.date <= h.period_end_date AND p.date > h.period_end_date - 10
        GROUP BY 1
      ),
      r AS (  -- 每行的 隐含股价 ÷ 收盘价（季末那天有效的 DIM_SECURITY 版本给 ticker）
        SELECT f.source_accession, f.fund_cik, f.filing_date,
               f.value_usd::FLOAT / f.shares::FLOAT / p.close_raw_usd AS ratio
        FROM INSIDERS.MART.FACT_FUND_HOLDING f
        JOIN td ON td.period_end_date = f.period_end_date
        JOIN INSIDERS.MART.DIM_SECURITY s
          ON s.cusip = f.cusip AND f.period_end_date >= s.valid_from
         AND (s.valid_to IS NULL OR f.period_end_date < s.valid_to)
        JOIN INSIDERS.MART.FACT_DAILY_PRICE p
          ON p.ticker = s.price_ticker AND p.date = td.px_date
        WHERE f.shares > 0 AND f.value_usd > 0 AND p.close_raw_usd > 0
      ),
      acc AS (  -- 每份申报一个中位数
        SELECT source_accession, ANY_VALUE(filing_date) AS filing_date,
               MEDIAN(LOG(10, NULLIF(ratio, 0))) AS med_log_ratio
        FROM r GROUP BY 1
      ),
      flag AS (
        SELECT source_accession,
               CASE WHEN filing_date <  '2023-01-03' AND med_log_ratio BETWEEN 2.5 AND 3.5 THEN 'case3'
                    WHEN filing_date >= '2023-01-03' AND med_log_ratio BETWEEN -3.5 AND -2.5 THEN 'case2' END AS kind
        FROM acc
      )
      SELECT f.quarter,
             COUNT(*) AS mart_rows,
             COUNT_IF(g.kind = 'case3') AS case3_rows,
             COUNT_IF(g.kind = 'case2') AS case2_rows,
             COUNT(DISTINCT IFF(g.kind = 'case3', f.source_accession, NULL)) AS case3_filings,
             COUNT(DISTINCT IFF(g.kind = 'case2', f.source_accession, NULL)) AS case2_filings,
             COUNT(DISTINCT IFF(g.kind = 'case3', f.fund_cik, NULL)) AS case3_funds,
             ROUND(100 * SUM(IFF(g.kind = 'case3', f.value_usd, 0)) / SUM(f.value_usd), 1) AS case3_value_pct
      FROM INSIDERS.MART.FACT_FUND_HOLDING f
      LEFT JOIN flag g ON g.source_accession = f.source_accession
      GROUP BY ROLLUP (f.quarter) ORDER BY f.quarter NULLS LAST;
      ```

      </details>
    - **怎么用**：信号和 2×2 只数持有机构，不用金额，不受影响。`value_usd` 不能当准确金额用：展示 13F 持仓金额的地方要么不放，要么注明这条；按规模加权的稳健性检验用股数，不用金额（CLO-73）。
  - **截止日遇到周末或假日要顺延**：2025Q4 的 45 天截止日是周六，不顺延会把 3,092 份按时申报误判成超期。
  - **期权和 PRN 行占 6.2%**，算持有机构数和金额前要去掉。
  - **`FIGI` 列只有 3.8% 的行有值**，三方 join 仍要靠 `id_map`（CLO-49）。CUSIP 校验位正确率 99.82%，可以当连接键。
  - **有 0 股的占位申报**（CLO-119，Frank 12/4 定方案 A）：有的机构把上万只证券列进 13F，股数和金额都填 0。全部 54 期里，整份都是 0 股的申报 **4,078 份、1,110 家、34,592 行**，另外 11,324 份申报里有部分行是 0 股，0 股行一共占 SH 持仓行（不含期权）的 **0.58%**（670,625 / 116,297,147 行，12/5 只读复算一致）。大头是一家券商（CIK 0000752798）：2018Q3 起每季列 6,100–11,800 行 0 股，2025Q2 那份 11,759 行全是 0 股，2025Q3 起不再交。它交不交，几乎每家公司的持有机构增长率都跟着动，80 分位门槛整体移动：check-in 的 2025Q3 门槛从 9.89% 变成 11.93%，A 组 101 → 97 家（出处：Linear CLO-119 Frank 12/4 评论）。
    - **怎么处理**：`MART.FACT_FUND_HOLDING` **照样保留 0 股行**（05 不改，和 SEC 原文的行数对账不受影响）；`config/signals.yaml` v5 加了 `fund_buying.require_positive_shares: true`，数持有机构时**只数 `shares > 0` 的行**（[`docs/signal_spec.md`](signal_spec.md) 第 60 行，PR #85）。Snowflake 06 和 Databricks Gold 两边都要按这一条数；Gold 的过滤随 PR #88 在 12/5 晚（CT）合并进 main；12/5 那次临时版 Gold 用的是合并前的这段代码（见上面"满足大数据要求"一节的 Databricks 那条）。这是看了数量以后定的，没看收益（CLO-24）。
  - zip 内部结构不一致：有的把 TSV 放在根目录，有的套一层以期命名的文件夹。

## 3. FSN · 财报正文和附注

- **来源**：[SEC Financial Statement and Notes Data Sets](https://www.sec.gov/data-research/sec-markets-data/financial-statement-notes-data-sets)。
- **大小**：压缩 **27,799,444,474 字节（27.80 GB）**、**80 个文件**，2009Q1–2026M10；解压约 **178.61 GB**（SEC 页面的数字，我们没有实际解压验证）。单文件最大 `2021q1_notes.zip` 849,812,918 字节。
- **怎么拿到**：`./.venv/bin/python ingestion/sec_download.py --source fsn`，落在 `gs://<GCS_BUCKET>/raw/fsn/<period>/`。期的粒度两种：2020 年及以前按季度（`2009q1`），2021 年起 SEC 改成按月（`2026m10`）；个别季度被拆成 `_0` / `_1` 两个文件。
- **处理到哪一步了（照实写）**：
  - **落地**：全部 80 个文件已经由 `sec_download.py` 落到 GCS，这一步是完整的。
  - **按时间点取值（point-in-time，CLO-55）没有全量做**：代码在 draft PR #46（Silver `silver_fsn_value` + Gold `gold_fundamental_pit`），只在本地用 sqlite 对 2009q4、2010q4 两个 zip 核对过 Apple 2009 财年总负债的两个版本（26,019,000,000 → 15,861,000,000，CLO-55 Jonathan 11/16 评论），**没有在 Databricks 上跑过**。PR #46 最后更新 12/3。
  - **EDA（CLO-77）还没有**：`docs/eda/` 下没有 FSN。CLO-77 描述里只有 10/26 的初测（Apple 有 245 个期间的数字改过超过 1%，GE 有 2,999 个），没有 notebook 和图。
  - **接下来**：按 12/5 的决定，全量 PIT 不做（CLO-55），改由 Jonathan 做精简版 FSN 画像（1–2 个季度 + 修订频率，CLO-77，12/8 截止）。做出来以后把数和链接补到这里和 [`docs/eda/README.md`](eda/README.md)。
  - **对主结果的影响**：FSN 只用在 spec 第 7 节事先声明的账面健康子样本，主结果（2×2 和回测）不用它。所以上面 178.61 GB 只能算"落地的量"，不能算"处理过的量"。
- **已知问题**：
  - **这是落地量里最大的一块**，转格式和加载都要按 178 GB 的量级规划，不能照搬 13F 的做法；这也是全量 PIT 没做的原因之一。
  - 页面上**没有字段文档链接**（`--with-docs` 返回 0 个），字段说明要另外找。
  - 下载期间 SEC 多次在传输中途重置连接（CLO-35），所以下载器两侧都要重试；重跑是安全的，manifest 会跳过已有的文件。
  - 公司会回头修改财报数字，回测只能用**当时已经公开**的值（point-in-time，CLO-21 / CLO-55）。

## 4. companyfacts 和 ticker 对照 · 每日快照

- **来源**：[SEC EDGAR APIs](https://www.sec.gov/edgar/sec-api-documentation) 的 `companyfacts.zip`、`company_tickers.json`、`company_tickers_exchange.json`。
- **大小 / 速率**：每天一份，三个文件合计约 **1.43 GB**（companyfacts 压缩约 1.42 GB、解压约 19.33 GB）。SEC 每晚重建 companyfacts。
- **怎么拿到**：`./.venv/bin/python ingestion/sec_download.py --source daily`，落在 `gs://<GCS_BUCKET>/raw/daily/<UTC 日期>/`；本机用 launchd 每天 19:00 触发（CLO-36，装法见 [`docs/setup.md`](setup.md) 第 6 节，随 PR #28 合并）。
- **已知问题**：
  - **ticker 文件只有"现在"的对应关系**，没有历史。实测 11-12 和 11-13 两份 `company_tickers.json` 完全一致，但和 11-08 那份不同——**变化是不定期的**，所以历史没法事后重建，只能每天存。
  - 快照目录按 **UTC 日期**命名，和本地日期差一天，排查时别看错。
  - 这是本机定时任务，关机或网络不好就会漏（已发生过一次），长期要搬到 Cloud Run Job（CLO-38）。

## 5. 每日股价 · Snowflake Marketplace

- **来源**：Marketplace listing **"Snowflake Curated Data (Free)"**（listing `GZTSZ290BV255`，提供方 Snowflake）。旧名 "Snowflake Public Data (Free)" 已经搜不到。
- **大小**：`SNOWFLAKE_CURATED_DATA_FREE.PUBLIC_DATA_FREE.STOCK_PRICE_TIMESERIES`，长表，一行 = 一个 ticker × 一个交易日 × 一个变量，9 个变量。CLO-63 时是 **170,329,290 行**、23,436 个 ticker；这个共享表每天在长，12/5 查询是 **172,402,620 行**，2018-05-01 → 2026-09-04。收盘价这一个变量 12/1 查询是 23,608 个 ticker（[`price_eda.md`](eda/price/price_eda.md) 第 1 节）。
- **怎么拿到**：不走 GCS，直接共享进 Snowflake 账号（ACCOUNTADMIN 执行，CLO-63）：

  ```sql
  CALL SYSTEM$ACCEPT_LEGAL_TERMS('DATA_EXCHANGE_LISTING', 'GZTSZ290BV255');
  CREATE DATABASE IF NOT EXISTS SNOWFLAKE_CURATED_DATA_FREE FROM LISTING 'GZTSZ290BV255';
  GRANT IMPORTED PRIVILEGES ON DATABASE SNOWFLAKE_CURATED_DATA_FREE TO ROLE TRANSFORMER;
  ```

- **使用权**：第一条 SQL 就是**接受 Snowflake 的 Data Terms of Service**，这是免费 listing 的使用前提。我们的做法是只在 Snowflake 里查询、不把它导出到 GCS 或 repo；要对外再分发的话，必须先回去读 listing 的条款。
- **已知问题**（详见 CLO-63）：
  - **只到 2018-05-01**，所以回测窗口定为 2018Q1–2025Q3（31 个季度，CLO-24）。
  - **免费版延迟约 3 个月**（CLO-63 时最新是 2026-08-07，12/5 查询最新是 2026-09-04），所以 check-in 用的季度要往前挪。
  - **ticker 会被重复使用**：`META` 在 2021–2022 年间是一只 ETF，`FB`、`BBBY` 2025 年起属于别的证券。按 ticker 关联**必须限定日期**。仓库里的处理：`DIM_SECURITY` 的版本在 CUSIP 离开 id_map 以后的下一季结束（CLO-117，PR #80，规则见 [`docs/data_model.md`](data_model.md) 第 193 行），所以 ticker 以后归了别的证券，股价也不会接到旧 CUSIP 上。
  - **退市后的 OTC 价格没有**（SIVBQ、BBBYQ 查不到），退市收益要专门处理，否则结论偏乐观。
  - **复权价会被追溯修改**，不是当时的值；要可重现就存快照或用 `_PIT` 表。
  - 变量名有误导：`pre-market_open` / `post-market_close` 其实是常规时段的开盘和收盘价。
  - 成交量只有 `nasdaq_volume`，不是全市场成交量。
  - 这个 listing 里的公司 ↔ ticker 对照**只有当前一份**，不能用来做历史关联（CLO-107）。

## 6. CUSIP → ticker · OpenFIGI

- **来源**：[OpenFIGI API](https://www.openfigi.com/api) `/v3/mapping`。
- **速率**：无 API key 时 **25 次/分、每次 10 个**；配置免费 key（`OPENFIGI_API_KEY`）后 **25 次/6 秒、每次 100 个**。
- **怎么拿到**：`ingestion/id_map/`（CLO-48 / CLO-49），结果带缓存，只缓存查到的真实答案。
- **已知问题**：返回的是**现在的** ticker，不是申报当时的，所以历史关联仍要靠按季度的 `id_map`；校验位不对的 CUSIP 先排除（spec D9）。

## 访问规则

- **SEC fair access**：每个请求的 `User-Agent` 要带名字和邮箱（环境变量 `SEC_USER_AGENT`），每秒最多 10 个请求；超了全组的 IP 都可能被临时封。我们的下载器自限在 **5 次/秒**，并且两个下载任务不同时跑。
- **使用权总结**：SEC 的数据是美国政府作品、公共领域，可以自由使用和再分发，约束只在访问方式（上面的 fair access）。股价来自 Snowflake 免费 listing，受 Snowflake Data Terms of Service 约束，我们只在 Snowflake 内使用。OpenFIGI 是免费 API，我们只缓存映射结果。
- **密钥**：repo、zip、slides、录像里都不出现 key、密码、token 或连接串；配置只用变量名，见 `.env.example`。

## 跨源的难点

- **三个源标识股票的方式不一样**：Form 4 和财报用 CIK，13F 用 CUSIP，股价用 ticker，靠按季度的 ID 对照表连起来（P5，CLO-48 / CLO-49）。ticker 会被重复使用，所以关联一定要限定日期。
- **"什么时候知道"比"是什么"更重要**：Form 4 有申报延迟、13F 延后 45 天、财报数字会被修订、复权价会被追溯改写。所有这些都要求用 point-in-time 的口径，否则就是偷看未来。
- **例行卖出要排除**：大部分高管卖出是 10b5-1 预设计划、交税扣股或赠送，信号要先把这些剔掉（规则见 CLO-24、`docs/signal_spec.md`）。
