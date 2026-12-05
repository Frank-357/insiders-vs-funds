# 数据源

每个数据源写清楚：**多大或多快、怎么拿到、我们有什么权利用它、难在哪**（课程评分项 2）。大小是 GCS 上实测的，不是提案时的估计；取数方法见每一节的命令。新发现先写进对应 issue 的评论，再把结论更新到这里。

## 一览（slides 直接用）

| 数据 | 大小或速率 | 怎么拿到 | 使用权 |
|---|---|---|---|
| **Form 3/4/5**（高管交易）2006Q1–2026Q3 | 压缩 **0.93 GB** / 解压约 5.67 GB，83 个季度文件；Table I 约 **720 万行**；每个工作日新增申报中位数 **474 份** | `sec_download.py --source form345` → GCS | 美国政府作品，公共领域 |
| **13F**（基金持仓）2013Q2 起 | 压缩 **3.05 GB** / 解压约 12.62 GB，54 个文件；持仓 **124,012,468 行** | `sec_download.py --source 13f` → GCS | 同上 |
| **FSN**（财报正文和附注）2009Q1–2026M10 | 压缩 **27.80 GB** / 解压约 **178.61 GB**，80 个文件 | `sec_download.py --source fsn` → GCS | 同上 |
| **companyfacts + ticker 对照**（每日快照） | 每天约 **1.43 GB**（companyfacts 解压约 19.33 GB） | `sec_download.py --source daily`，每天一次 | 同上 |
| **每日股价**（含 SPY、复权价） | **170,329,290 行**，23,436 个 ticker，2018-05-01 → 2026-08-07，**延迟 3 个月** | Snowflake Marketplace listing `GZTSZ290BV255` 共享进账号 | Snowflake Data Terms of Service（免费 listing，只在 Snowflake 内查询） |
| **CUSIP → ticker** | 按需查询；无 key **25 次/分 × 10 个** / 免费 key **25 次/6 秒 × 100 个** | OpenFIGI `/v3/mapping` | OpenFIGI 免费 API 条款，只缓存映射结果 |

**GCS 上原始数据合计 34,634,432,286 字节（34.63 GB，压缩态）**，解压后约 **216 GB**；另有 Snowflake 里 1.7 亿行股价。（压缩态含每日快照的 3 份累计；解压估计是 5.67 + 12.62 + 178.61 + 19.33 GB，其中 FSN 和 companyfacts 的解压值来自 SEC 页面和 10/26 实测，没有重新解压验证。）

## 满足"大数据"要求

课程要求数据"大于一台电脑"。三条都成立：

1. **放不进一台笔记本**：光 FSN 解压就 **178.61 GB**，四个 SEC 源解压合计约 **216 GB**，远超常见笔记本的内存，也吃掉大半块盘。所以原始数据只落 GCS，不在本地留副本。
2. **单表行数到亿级**：13F 持仓 **1.24 亿行**（实测），Snowflake 股价表 **1.70 亿行**。单机 pandas 读不动，13F 的聚合是按季度分区、一个季度一个季度算的（见 `ingestion/eda/thirteenf_eda.py`）。
3. **有持续流入**：Form 4 每个工作日新增中位数 **474 份**申报，13F 每季度一批，companyfacts 每晚重建——所以需要每日快照和可重跑的加载，而不是一次性下载。

## 1. Form 3/4/5 · 高管交易

- **来源**：[SEC Insider Transactions Data Sets](https://www.sec.gov/data-research/sec-markets-data/insider-transactions-data-sets)（季度批量）+ 实时 EDGAR daily index（CLO-40）。
- **大小 / 速率**：压缩 0.93 GB、83 个季度文件（2006Q1–2026Q3，另有 1 个字段文档）；Table I（非衍生品交易行）约 **720 万行**（由 CLO-75 报的 S 行 2,657,384 占 36.8% 反推，不是直接数的）；2026Q3 每个工作日申报中位数 **474 份**（只算 Form 4 是 464 份）。
- **怎么拿到**：`./.venv/bin/python ingestion/sec_download.py --source form345 --with-docs`，落在 `gs://<GCS_BUCKET>/raw/form345/<period>/`。
- **已知问题**（详见 [`docs/eda/form4/form4_eda.md`](eda/form4/form4_eda.md)，CLO-75）：
  - **申报有延迟**：S（公开市场卖出）行只有 92% 在法定的 2 个工作日内申报。季度仍按**交易日**划（spec 3.1），但只算**申报日 ≤ 事件日**的 Form 4（事件日 = 季度末 + 45 天，遇周末或假日顺延，见 [`docs/signal_spec.md`](signal_spec.md) D4）。不设这个截止，就会把事件日那天还没公开的卖出算进来（look-ahead）。
  - **只有 S 和 P 行的价格可用**：A（授予）64% 的价格是 0，M（行权）13% 没有价格。
  - **10b5-1 勾选框 2023Q2 才有**，更早只能靠脚注文字判断。
  - **数据里有 typo**：820 行单行金额超过 20 亿美元（例如价格写成 $525,600,000/股），加载时要有单行上限检查。
  - **联合申报在批量数据里只出现一次**，而我们的 parser 是每个申报人一行，和 Cloud SQL 对账时要按申报人数去重。
  - 日期格式是 `DD-MON-YYYY`（例 `31-JUL-2025`），不是 ISO，COPY 进 Snowflake 要带 `DATE_FORMAT`（CLO-37）。
- **口径更正**：这份文档原来写"69% 在交易后 2 天内申报"（10/26 的提案估计）。CLO-75 用同样口径（日历日 ≤ 2、2026Q3、全部交易代码）实际算出来是 **67.1%**；按**工作日**算、只看 S 行则是 **92.2%**。两个数差这么多是因为周四交易、下周一申报合规但日历日是 4 天，所以这里改用工作日口径。

## 2. 13F · 基金持仓

- **来源**：[SEC Form 13F Data Sets](https://www.sec.gov/data-research/sec-markets-data/form-13f-data-sets)。
- **大小**：压缩 3.05 GB、54 个数据文件（2013Q2 起，另有 1 个字段文档）；持仓 **124,012,468 行**（实测，CLO-76）。单期 INFOTABLE 最大 330 万行、解压约 400 MB。
- **怎么拿到**：`./.venv/bin/python ingestion/sec_download.py --source 13f --with-docs`，落在 `gs://<GCS_BUCKET>/raw/13f/<period>/`。
- **已知问题**（详见 `docs/eda/13f/thirteenf_eda.md`，CLO-76，随 PR #29 合并）：
  - **一个季度的申报会跨多个文件**：53 个季度里有 52 个如此（迟交和更正随后面的申报窗口发货），按文件分别数会把同一家机构数两次。必须按 `PERIODOFREPORT` 分组、并对（季度, CUSIP, 申报人 CIK）全局去重。
  - **`VALUE` 的单位在 2023-01-03 换过**：之前是千美元、之后是美元，而且**按申报日切**，同一个季度末会同时存在两种单位。
  - **按申报日换算以后，仍有申报差 1000 倍**（CLO-118，定为已知数据问题，不修）：有的机构没照规定的单位填。分三种：第 1 种按汇总页判断，第 2、3 种按每份申报的隐含股价（`VALUE ÷ SSHPRNAMT`）对季末收盘价判断明细实际用的单位（报告期 2018Q2 起才有股价）。
    1. 2023-01-03 以后交的、汇总页看得出来（自报合计 `TABLEVALUETOTAL` = 明细合计 × 1000）：**338 份、127 家、138,138 行**。
    2. 2023-01-03 以后交的、按市价判断明细仍按千美元填的：约 **9,278 份、1,561 家、402 万行**，在 `MART.FACT_FUND_HOLDING` 截至 2026-12-04 已有的 2025Q2、2025Q3 里占 7.3% 的行。其中汇总页看得出来的只有 329 份（第 1 种里对市价确认的那些）；其余约 8,949 份汇总页看不出来（典型情况是两页都按千美元填、汇总页对得上）。和第 1 种有重叠，份数不能相加。其中可能有一部分其实是金额对、股数大了 1000 倍，所以不能一律乘 1000。
    3. 2023-01-03 以前交的、明细已经按美元填、`snowflake/05_mart.sql` 又乘了 1000：约 **1,397 份、325 家、93 万行**（只数了报告期 2018Q2–2022Q3），会占这些季度 13F 金额合计的 86%–94%。截至 2026-12-04 MART 只有 2025 年，05 全量重跑以后才会碰到。
    - **怎么用**：信号和 2×2 只数持有机构，不用金额，不受影响。`value_usd` 不能当准确金额用：展示 13F 持仓金额的地方要么不放，要么注明这条；按规模加权的稳健性检验用股数，不用金额（CLO-73）。
  - **截止日遇到周末或假日要顺延**：2025Q4 的 45 天截止日是周六，不顺延会把 3,092 份按时申报误判成超期。
  - **期权和 PRN 行占 6.2%**，算持有机构数和金额前要去掉。
  - **`FIGI` 列只有 3.8% 的行有值**，三方 join 仍要靠 `id_map`（CLO-49）。CUSIP 校验位正确率 99.82%，可以当连接键。
  - zip 内部结构不一致：有的把 TSV 放在根目录，有的套一层以期命名的文件夹。

## 3. FSN · 财报正文和附注

- **来源**：[SEC Financial Statement and Notes Data Sets](https://www.sec.gov/data-research/sec-markets-data/financial-statement-notes-data-sets)。
- **大小**：压缩 **27,799,444,474 字节（27.80 GB）**、**80 个文件**，2009Q1–2026M10；解压约 **178.61 GB**（SEC 页面的数字，我们没有实际解压验证）。单文件最大 `2021q1_notes.zip` 849,812,918 字节。
- **怎么拿到**：`./.venv/bin/python ingestion/sec_download.py --source fsn`，落在 `gs://<GCS_BUCKET>/raw/fsn/<period>/`。期的粒度两种：2020 年及以前按季度（`2009q1`），2021 年起 SEC 改成按月（`2026m10`）；个别季度被拆成 `_0` / `_1` 两个文件。
- **已知问题**：
  - **这是"大于一台电脑"论证的主力**，但也因此转格式和加载都要按 178 GB 的量级规划，不能照搬 13F 的做法。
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
- **大小**：`SNOWFLAKE_CURATED_DATA_FREE.PUBLIC_DATA_FREE.STOCK_PRICE_TIMESERIES`，**170,329,290 行**（长表，一行 = 一个 ticker × 一个交易日 × 一个变量），23,436 个 ticker，9 个变量。
- **怎么拿到**：不走 GCS，直接共享进 Snowflake 账号（ACCOUNTADMIN 执行，CLO-63）：

  ```sql
  CALL SYSTEM$ACCEPT_LEGAL_TERMS('DATA_EXCHANGE_LISTING', 'GZTSZ290BV255');
  CREATE DATABASE IF NOT EXISTS SNOWFLAKE_CURATED_DATA_FREE FROM LISTING 'GZTSZ290BV255';
  GRANT IMPORTED PRIVILEGES ON DATABASE SNOWFLAKE_CURATED_DATA_FREE TO ROLE TRANSFORMER;
  ```

- **使用权**：第一条 SQL 就是**接受 Snowflake 的 Data Terms of Service**，这是免费 listing 的使用前提。我们的做法是只在 Snowflake 里查询、不把它导出到 GCS 或 repo；要对外再分发的话，必须先回去读 listing 的条款。
- **已知问题**（详见 CLO-63）：
  - **只到 2018-05-01**，所以回测窗口定为 2018Q1–2025Q3（31 个季度，CLO-24）。
  - **免费版延迟约 3 个月**（最新 2026-08-07），所以 check-in 用的季度要往前挪。
  - **ticker 会被重复使用**：`META` 在 2021–2022 年间是一只 ETF，`FB`、`BBBY` 2025 年起属于别的证券。按 ticker 关联**必须限定日期**。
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
