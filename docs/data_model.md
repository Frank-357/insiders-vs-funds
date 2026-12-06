# 数据模型（接口合同）

每张表一节，写清楚 grain、主键、谁产出、谁在用。这份文件就是大家之间的接口：

- 要改表结构：先在 Linear 评论里 @ "谁在用"里的人，再开 PR（Frank review）。
- 数据模型 v1 在 11/9 定稿（CLO-58），Snowflake 一节见文末。哪些数据放 Cloud SQL，以 P0-4（CLO-23）的决定为准。

## 每张表的模板

### `<SCHEMA>.<表名>`

- **在哪**：Cloud SQL / Snowflake / GCS 路径
- **grain**：一行代表什么
- **主键**：
- **主要列**：列名 · 类型 · 含义（单位写进列名）
- **谁产出**：issue 编号 · 负责人
- **谁在用**：issue 编号 · 负责人
- **怎么加载**：全量还是增量（增量的 watermark 用哪一列）；能不能重跑
- **怎么对账**：和什么对，对哪些数（行数、合计）

## Cloud SQL（业务库，OLTP）

实例 `team6-ops`，数据库 `ops`（见 `docs/setup.md` 第 3 节）。DDL 在 `cloudsql/sql/001_schema.sql`，ER 图和拆表理由在 `docs/er_cloudsql.md`。
来源有两路：历史数据来自 SEC 的 Form 3/4/5 数据集（2006 年起，`source='dataset'`），实时数据来自 poller 抓到的申报，经 `ingestion/form4/parser.py` 解析后写入（`source='live'`）。

### `ops.company`

- **在哪**：Cloud SQL
- **grain**：一行一家发行公司（issuer）
- **主键**：`cik`（CHAR(10)，补零到 10 位）
- **主要列**：`name` · `ticker`（便利副本：最近一次见到的 ticker，不是 source of truth，见下面"ticker 以哪份为准"）。第一次 / 最近一次申报日期不存，用视图 `company_filing_span`
- **谁产出**：P3-3（CLO-42，实时）、历史数据加载（P3-3 或 P2 的 loader）
- **谁在用**：P4-3（CLO-47）同步到 Snowflake。Snowflake 的 `dim_company` 是 SCD2，但这张表只存当前值，所以历史版本从 `filing` 上申报时写的名字和 ticker 排出来（见下面 Snowflake 一节的 `dim_company`）
- **怎么加载**：upsert，名字和 ticker 原地更新，历史变化在 Snowflake 里保留；可以重跑
- **怎么对账**：去重后的 issuer CIK 个数，和数据集 SUBMISSION 表的 `ISSUERCIK` 比

### `ops.reporting_owner`

- **在哪**：Cloud SQL
- **grain**：一行一个申报人（内部人或 10% 股东），按它自己的 CIK
- **主键**：`owner_cik`
- **主要列**：`name`
- **谁产出 / 谁在用 / 怎么加载**：同 `company`（Snowflake 那边做成 `dim_insider`）

### `ops.filing`

- **在哪**：Cloud SQL
- **grain**：一行一份申报（一个 accession number）。更正版（4/A）也单独占一行
- **主键**：`accession`
- **主要列**：`document_type` · `issuer_cik` → company · `period_of_report` · `filing_date` · `accepted_at_utc`（只有实时数据有） · `date_of_original_submission`（只有更正版有） · `amends_accession`（只有更正版有：它替换的上一个版本，第一份 4/A 指向原始申报，第二份 4/A 指向第一份 4/A；原始那行不改） · `aff10b5_one`（2023 年 4 月以前是 NULL） · `source` · `source_file` · `loaded_at_utc` · `updated_at_utc`。`filing_date` 和 `accepted_at_utc` 至少有一个（CHECK）
- **谁产出**：P3-3（CLO-42）
- **谁在用**：P4-3 / P7（`fact_insider_txn`）、P8-3 对账（CLO-68）
- **怎么加载**：按 `accession` 增量写入，已存在就跳过或 upsert，可以重跑。增量的 watermark 用 `updated_at_utc`（`DATETIME(6)`，UTC，每次 UPDATE 都会变；是语句时间不是提交时间，CLO-47 要往回多取几分钟，在 Snowflake 用 MERGE 去重）。**4/A**：loader（`ingestion/form4/load.py`）在更正版那一行写 `amends_accession`；原始申报的 `amends_accession` 永远是 NULL。"当前有效"用视图 `filing_current`。只在**同一族**内关联：同一发行人、报告期、表单，并且**申报人集合完全相同**（联合申报和单人申报是不同的族）。一族里的版本按公开时间排成一条链。4/A 写明的原始日期先和 `filing_date` 精确比；没有匹配时，再和 live 行的 `accepted_at_utc` 换成纽约时间后的日期比。晚到的版本（原始或前一份 4/A）入库时，会回头改后面那份 4/A 的 `amends_accession`，所以**被改的是 4/A 那一行，它的 `updated_at_utc` 会变**，CLO-47 能同步到。原始那一行不会因为 4/A 而变（只有补公开日期时会被 UPDATE），所以 Snowflake 里的 `is_current` 要按 `amends_accession` 重新算，不能只看增量进来的行。回填完用 `relink_all(conn)` 扫一遍，它返回的 `orphan_chains` / `orphans_left`（原始不在库里的 4/A）和 `forks`（应为 0）就是对账要看的数
- **怎么对账**：每个季度的申报份数，和数据集 SUBMISSION 表的行数比

### `ops.filing_owner`

- **在哪**：Cloud SQL
- **grain**：一行一个（申报，申报人）组合。联合申报会有多行
- **主键**：`(accession, owner_cik)`
- **主要列**：`is_director` · `is_officer` · `is_ten_percent_owner` · `is_other` · `officer_title`
- **谁产出 / 谁在用**：同 `filing`。信号里"高管或董事卖出"这一条就看这里
- **注意**：算"有几个不同的人在卖"时，按 `owner_cik` 去重；联合申报的同一笔交易不能按人重复计数（CLO-41）

### `ops.transaction_line`

- **在哪**：Cloud SQL
- **grain**：一行是一份申报里 Table I 或 Table II 的一行，交易行和持仓行都在这张表
- **主键**：`(accession, table_kind, is_holding, line_no)`。`line_no` 从 0 开始数，是这一行在同一个 `table_kind` 和 `is_holding` 下的序号，所以重跑得到的主键完全一样
- **主要列**：`transaction_code` · `transaction_date` · `shares` · `price_per_share_usd`（价格只写在脚注里时为 NULL） · `acquired_disposed` · `shares_owned_after` · `direct_indirect`。Table II 另有行权价、到期日、标的证券
- **谁产出**：P3-3
- **谁在用**：P7 的 `fact_insider_txn`、P9 的信号
- **怎么加载**：整份申报的所有行一起写，在一个事务里；同一个 accession 重跑时用 upsert / `INSERT IGNORE`，**不要先删后写**（更正版的外键还指着它）
- **怎么对账**：每个季度、每个 `transaction_code` 的行数和股数合计，和数据集的 NONDERIV_TRANS / DERIV_TRANS 比。数据集把股数四舍五入到 2 位小数（CLO-41）

### `ops.footnote` 和 `ops.transaction_line_footnote`

- **grain**：`footnote` 一行是一份申报的一条脚注（`accession, footnote_id`）；`transaction_line_footnote` 一行记录"某一行的某个字段引用了某条脚注"
- **用途**：价格只写在脚注里时去这里查；2023 年以前的申报没有勾选框，要在脚注里找 10b5-1 计划的线索（只能当线索用）

### `ops.security`

- **grain**：一行一只证券（一个 CUSIP），只放固定不变的属性
- **主键**：`cusip`
- **主要列**：`cusip6`（发行人代码） · `category` · `name_13f` · `title_of_class` · `composite_figi`
- **谁产出**：`ingestion/id_map`（CLO-49 / CLO-50）

### `ops.id_map`

- **grain**：一行是一只证券在一个季度里的对应关系（`cusip, quarter`）
- **主键**：`(cusip, quarter)`
- **主要列**：`cik` → company（对不上时为 NULL，这些行也保留，用来算覆盖率） · `ticker`（查股价的 key） · `method` · `needs_review`
- **谁产出**：CLO-49（v1，2026Q2）、CLO-50（v2，全部历史，带有效期）
- **谁在用**：Databricks 里 13F 和 CIK、ticker 的三方 join（P6-4），Snowflake 的 `dim_security`
- **怎么对账**：覆盖率见 `coverage_<季度>.md`；每个季度的行数等于这个季度被至少 2 家机构持有的 CUSIP 个数

### ticker 以哪份为准

ticker 在三个地方出现，用途不同：

| 列 | 是什么 | 什么时候用 |
| -- | -- | -- |
| `filing.issuer_ticker_as_filed` | 这份申报上原样写的 ticker | 对账，看申报当时的写法（source of truth） |
| `id_map.ticker` | 这个季度这只 CUSIP 对应的 ticker | 13F 这一侧、查股价（source of truth，按季度） |
| `company.ticker` | 最近一次见到的 ticker | 只是方便查看，**不要拿它做按时间点的 join** |

### 视图

- `filing_current`：没有被任何 4/A 指向的申报。信号和计数用它。
- `company_filing_span`：每家公司第一次 / 最近一次申报日期和份数（从 `filing` 推出来，不另存）。

## Snowflake（star schema，OLAP）

数据模型 v1（CLO-58，11/9 定稿）。信号和收益**怎么算**以 [`docs/signal_spec.md`](signal_spec.md) 为准，门槛的值在 `config/signals.yaml`；这一节只管**表**：每张表一行代表什么、主键、谁产出、谁在用。逐条决定（Q1–Q14）和理由在 Linear CLO-58 的评论里。

### 这个模型怎么回答问题

高管这边：Form 4 进 `fact_insider_txn`（一行 = 一笔交易），申报人和当时的身份放桥表 `bridge_filing_owner`。基金这边：13F 汇总成 `fact_fund_holding`（一家机构 × 一只证券 × 一个季度）。两边通过 `dim_security`（CUSIP → 发行公司 CIK → 当时的 ticker）接到同一家公司。`signal_company_quarter`（公司 × 季度，check-in 只有 2025Q3）存两个信号和 2×2 分组；全部历史（2018Q1–2025Q3）的回测是 `backtest_event`（公司 × 信号季度，基金一侧读 Databricks Gold），再按 CUSIP 当时的 ticker 去 `fact_daily_price` 取价、和 SPY 比，得到 `event_return`（事件 × 收益窗口）。M2 再加 `fact_fundamental_pit`（FSN，按时间点），做账面健康筛选。

```mermaid
erDiagram
  dim_company ||--o{ fact_insider_txn : "issuer_cik (当时的版本)"
  dim_date ||--o{ fact_insider_txn : "transaction_date"
  fact_insider_txn }o--|{ bridge_filing_owner : "accession"
  dim_insider ||--o{ bridge_filing_owner : "owner_cik (当时的版本)"
  dim_fund ||--o{ fact_fund_holding : "fund_cik"
  dim_security ||--o{ fact_fund_holding : "cusip (当时的版本)"
  dim_date ||--o{ fact_fund_holding : "period_end_date"
  dim_company |o--o{ dim_security : "issuer_cik（没交过 Form 3/4/5 的发行人没有）"
  dim_security }o..o{ fact_daily_price : "ticker, 限定在有效期内"
  dim_date ||--o{ fact_daily_price : "date"
  dim_company ||--o{ fact_fundamental_pit : "cik"
  dim_company |o--o{ signal_company_quarter : "issuer_cik（universe 内的行必须有）"
  dim_company |o--o{ backtest_event : "issuer_cik"
  backtest_event ||--o{ event_return : "issuer_cik, quarter（只有 universe 内、有入场价的事件）"
```

### 各层放什么

| schema | 放什么 | 谁写 |
| -- | -- | -- |
| `RAW` | SEC 文件原样 COPY 进来（CLO-59），股价快照（CLO-60），Cloud SQL `ops` 的镜像 `RAW.CLOUDSQL_*`（CLO-47 同步，表结构在 `snowflake/09_cloudsql_sync.sql`） | LOADER；`RAW.CLOUDSQL_*` 和股价快照是 TRANSFORMER |
| `STAGING` | 类型、格式统一过的明细：Form 3/4/5（Cloud SQL 的表名和列名：FILING、FILING_OWNER、TRANSACTION_LINE、FOOTNOTE）、13F（SUBMISSION、COVERPAGE、INFOTABLE、SUMMARYPAGE，含迟交和更正版，不删）、id_map。Form 3/4/5 从哪来由 `02_staging.sql` 的 `FORM345_SOURCE` 定：`cloudsql` 读 `RAW.CLOUDSQL_*`（M2，每份申报的所有版本都要，不只是 `CLOUDSQL_FILING_CURRENT`），`dataset` 读 SEC 数据集的 `RAW.FORM345_*`（check-in，以及同步没进来之前）。两种来源建出来的表一样，MART 不用改（CLO-61） | TRANSFORMER |
| `MART` | 下面的维度表、事实表、桥表和三张派生表；`recon_check_v`：`OPS.recon_check` 原样的只读 view（列和行都一样），给只能读 MART 的 AGENT 用（数据检查页面；`snowflake/17_recon_check_view.sql`，CLO-84）。app 和 MCP 只读这一层（AGENT 角色只能读 MART） | TRANSFORMER |
| `OPS` | `signal_config`（`signals.yaml` 读进来，带 `version`，信号 SQL 从这里取门槛）、`recon_*`（对账，CLO-66/67/68。`recon_check` 是 check 表：每跑一次 `snowflake/07_recon_checks.sql`，每项检查追加一行，列是 `check_name`、`source_value`、`warehouse_value`、`result`（MATCH / DIFF）、`checked_at_utc`，主键 `(check_name, checked_at_utc)`；`recon_13f_summarypage` 是第 7 层的明细视图，一行 = 一份 13F 申报：SUMMARYPAGE 自报的条数、金额，这份申报在 `STAGING.FORM13F_INFOTABLE` 的行数、`SUM(VALUE)`，MATCH / DIFF，DIFF 的归类 `diff_kind`，CLO-67；`recon_mart_totals` 是第 8 层的明细视图，一行 = 一项 STAGING → MART 合计检查：Form 4 每个季度 × `transaction_code` 的股数，13F 每个季度的行数、股数、金额）、`load_log` | TRANSFORMER |

### 通用规则

- **ID 和单位**照 `CLAUDE.md`：CIK `CHAR(10)` 补零，CUSIP 9 位大写，季度写成 `'2025Q3'`；时间存 UTC；单位写进列名（`value_usd`、`shares`）。
- **键**【Q1】：维度表用确定性的代理键 `*_sk = MD5(自然键 || valid_from)`，重跑得到一样的值，不用 sequence。事实表同时存**自然键**（查"现在"）和**按时间点对上的 `*_sk`**（查"当时"）。`dim_date` 直接用 DATE 当键。
- **SCD2 的列**：`valid_from DATE`、`valid_to DATE`（不含当天；当前版本是 `9999-12-31`）、`is_current`、`hash_diff`（被跟踪的列规范化后的 MD5）。
- **可以重跑**：check-in 的一个季度用 `CREATE OR REPLACE ... AS` 整表重建；M2 全部历史按自然键 MERGE（CLO-61）。做法是 STAGING（`02_staging.sql`）和 MART（`05_mart.sql`）的每张表先整张算进临时表 `<表名>_NEW`，再在一个事务里：按主键 MERGE（新的键插入，值变了的行更新，没变的行不动），再删掉 `_NEW` 里已经没有的键。结果和整表重建一样，但同样的输入重跑一次，插入、更新、删除都是 0 行；中间哪一句失败，整个事务不生效。维度表的 MERGE 键是代理键（一个版本一个），事实表和桥表用上面写的主键。表是 `CREATE IF NOT EXISTS`，改列要先 DROP 再跑。
- **门槛不写死**：信号 SQL 只从 `OPS.signal_config` 取值。

### 维度表

#### `MART.dim_date`

- **grain**：一个日历日，2006-01-01 → 2027-12-31
- **主键**：`date`
- **主要列**：`year`、`quarter`（`'2025Q3'`）、`quarter_end_date`、`is_trading_day`、`trading_day_seq`（第几个交易日，"N 个交易日后"直接加 N）、`nyse_holiday`（工作日休市的原因，比如 `Good Friday`、国葬休市；其余为空）
- **谁产出**：CLO-60 · Tianrun。`is_trading_day` 按 **NYSE 交易日历**生成（股价只到 2026-08 前后，后面的日子也要有），再和 SPY 有价的日期核对：两边对不上的日子列在 `OPS.RECON_TRADING_CALENDAR`。数收益窗口也用这个日历（spec 第 4 节，11/12 定）
- **谁在用**：季度划分、事件日顺延、收益窗口
- **怎么加载**：整表生成，交易日历更新时重建

#### `MART.dim_company`（SCD2）

- **grain**：一家发行公司（issuer CIK）的一个版本
- **主键**：`company_sk`；自然键 `cik`
- **主要列**：`name`、`ticker`（都是申报上写的）
- **跟踪的列**：`name`、`ticker`。名字和 ticker 会变（FB → META），按时间点 join 要用当时的版本
- **历史从哪来**【Q7】：Cloud SQL 的 `company` 只存当前值，所以历史从每份申报上写的 `issuer_name_as_filed`、`issuer_ticker_as_filed` 按公开日排出来（有 `filing_date` 用它；live 申报还没有时，用受理时间 `accepted_at_utc` 的纽约日期，和 `load.py` 一样，CLO-47）。名字先规范化（大写、去标点），免得只是写法不同就多出一个版本
- **ticker 先清理**（CLO-62）：去掉两边的括号和引号（`(SIRI)`），去掉前后的交易所标记（`NYSE: KRC`、`NTIP-NYSE`），`NONE`、`N/A` 这类占位写法变成空。其余照申报原样，多个股票类别写在一起的（`LEN, LEN.B`）也不拆。STAGING 里的 `issuer_ticker_as_filed` 不动
- **例子**：Meta（CIK `0001326801`）在 2017–2025 的数据集里是 `Facebook Inc / FB` → 2021-10-28 起 `Meta Platforms, Inc. / FB`（改名）→ 2022-06-09 起 `Meta Platforms, Inc. / META`（换 ticker）
- **谁产出**：CLO-60（check-in）· CLO-62（真正的 SCD2 历史，M2）· Tianrun
- **谁在用**：所有信号、app、MCP

#### `MART.dim_insider`（SCD2）

- **grain**：一个申报人（owner CIK）的一个版本
- **主键**：`insider_sk`；自然键 `owner_cik`
- **跟踪的列**：只有 `name`
- **职位不放这里**【Q6】：职位跟着每份申报存在桥表里。同一个人可能同时在两家公司任职，职位是"人 × 公司 × 申报"的属性，Cloud SQL 的 `filing_owner` 也是这么建的。所以"从 VP 升成 CEO"看 `bridge_filing_owner.officer_title` 按申报日排，两段都在
- **谁产出**：CLO-60 / CLO-62 · Tianrun
- **谁在用**：桥表、公司时间线页面（CLO-82）、MCP

#### `MART.dim_security`（SCD2）

- **grain**：一只证券（CUSIP）的一个版本
- **主键**：`security_sk`；自然键 `cusip`
- **主要列**：`cusip6`、`category`（`common` / `adr` / `etf_fund` / `debt` / `unknown` / …，来自 id_map 输出文件；Cloud SQL 里这一列在 `security` 表上）、`name_13f`、`title_13f`（13F 的 `TITLEOFCLASS`，spec 第 2 节判断 `unknown` 类证券要用）、`issuer_cik`、`ticker`（id_map 原样）、`price_ticker`（价格表的写法：id_map 写 `BF-B`，价格表写 `BF.B`；只转换普通股里"字母-单个字母"这种。**取股价用这一列**）、`composite_figi`、`id_map_method`、`needs_review`、`check_digit_ok`（模 10 校验位，由 id_map 产出，CLO-49 的 follow-up PR #17）、`id_map_quarter`（这个版本来自哪个季度的 id_map）
- **跟踪的列**【Q5】：`ticker`、`issuer_cik`、`name_13f`。ticker 变的时候 CUSIP 往往不变（FB → META），取股价要用当时的 ticker
- **历史从哪来**：id_map 每个季度一份，所以 `valid_from` 只精确到季度。check-in 只有 2025Q3 一份；M2 用 id_map v2（带有效期，CLO-50）。季度中间换 ticker 的，在算收益时接起来（spec 5.3）
- **版本什么时候结束**（CLO-117）：CUSIP 不在下一季的 id_map 里（持有的机构少于 2 家，或者证券没了），版本照样有效到那一季结束，结束日是再下一季的第一天。"下一季"指 `STAGING.ID_MAP` 里下一个加载了的季度。这样 ticker 以后归了别的证券，股价不会接到旧 CUSIP 上（spec 5.4，BBBY）；信号之后那一季离开 13F 的公司，入场日也还有价格。只缺一季、回来时跟踪的列没变，算同一个版本；缺两季以上，版本结束，回来时开新版本。只有在最新一季 id_map 里的 CUSIP 有当前版本
- **谁产出**：CLO-60 · Tianrun，数据来自 CLO-49 / CLO-50 · Jonathan（`staged/id_map/<季度>/`）
- **谁在用**：13F → 公司、按日期限定的股价关联（spec 5.4）

#### `MART.dim_fund`（SCD1）

- **grain**：一家 13F 申报机构（filer CIK）
- **主键**：`fund_sk`；自然键 `fund_cik`
- **主要列**：`name`（COVERPAGE 上的机构名）。改名直接覆盖，我们的问题用不到它的历史
- **谁产出**：CLO-60 · Tianrun（check-in）；M2 来自 Databricks（CLO-56 · Xinran）
- **谁在用**：13F 汇总、MCP（"某家机构这季度买了什么"）

### 事实表和桥表

#### `MART.fact_insider_txn`

- **grain**：Form 4 / 5（含 4/A）里 Table I 或 Table II 的**一行交易**。持仓行（`is_holding`）不进，留在 STAGING
- **主键**：`(accession, table_kind, is_holding, line_no)`，和 Cloud SQL 的 `transaction_line` 完全一样，方便对账；另有 `txn_sk`
- **主要列**：`issuer_cik`、`company_sk`、`quarter`（按 `transaction_date` 划）、`transaction_date`、`filing_date`（公开日，规则同 `dim_company`：SEC 给了申报日就用申报日；live 申报还没有 `filing_date` 时，用受理时间 `accepted_at_utc` 的纽约日期。STAGING 的原值在 `STAGING.FILING.filing_date`）、`accepted_at_utc`、`document_type`、`table_kind`、`transaction_code`、`acquired_disposed`、`shares`、`price_per_share_usd`、`value_usd`（= 股数 × 价格；价格为空时为空）、`shares_owned_after`、`direct_indirect`、`is_10b5_1`、`tenb5_1_source`（`checkbox` / `footnote` / `none`，2023-04 前后的规则见 spec 3.1）、`n_owners`、`amends_accession`、`root_accession`、`root_filing_date`（原始申报的公开日，规则同 `dim_company`；spec 3.1 判断申报截止用它，之后交的 4/A 不能把信号成立的时间往前挪）、`is_current_version`、`superseded_filing_date`（被下一版更正替换的那天，是下一版的公开日；没被替换就是空）、`source`
- **4/A**【Q2】：所有版本都进，不覆盖。`root_accession` 顺着 `amends_accession` 找到最早的原始申报；同一条链上最晚的那份 `is_current_version = true`，其余是 false（和 Cloud SQL 的 `filing_current` 一样）。对账用全部版本，和 SEC 的行数比
  - **算信号要用"事件日当时"的版本，不能用 `is_current_version`**：`is_current_version` 是到现在为止最新的，会用到事件日以后才交的 4/A（spec 3.1）。条件是 `filing_date <= event_date AND (superseded_filing_date IS NULL OR superseded_filing_date > event_date)`。app 展示"现在知道的情况"时才用 `is_current_version`
  - **check-in 先用简化版的 4/A 处理**：check-in 的 Form 4 直接来自 SEC 数据集，不经过 Cloud SQL。高管信号数的是"不同的人"，原始申报和它的 4/A 是同一个人，不会多算人头。但 4/A 可能改了交易代码或补上 10b5-1，所以：同一发行公司 + 同一申报人 + 同一个原始申报日（SEC 数据集里的原始申报日字段）有一份**事件日之前**交的 4/A 时，用 4/A 的交易行，丢掉原始那份的；其余的 `root_accession = accession`。报告这样处理影响了多少个卖出者。M2 改从 Cloud SQL 同步（CLO-47）时用完整的链条。CLO-61 换了来源，链条的规则没换：`05_mart.sql` 还是按上面的族规则连，`STAGING.FILING.amends_accession`（Cloud SQL 的链）有值了但还没用
- **交易日期照申报原样**：`transaction_date` 不纠正。不在 `dim_date` 范围里的行（12/2：201 行、110 份申报，例如交易日写成 `0025-07-25` 的），`quarter` 也落在 `dim_date` 的季度之外；06 和 11 都按 `dim_date` 的季度取行，不算它们。`15_data_tests.sql` 的报告行会打印这个数（Frank，12/2，PR #74）
- **谁产出**：CLO-60 · Tianrun。来源 check-in 是 GCS 上的 SEC 数据集（CLO-37 / CLO-59）；M2 是 Cloud SQL 同步（CLO-47 · Jonathan），全部历史 MERGE（CLO-61）。Cloud SQL 里有 2017Q1–2025Q4 的 36 个数据集（CLO-114）
- **谁在用**：高管信号（CLO-71 / 72）、公司时间线（CLO-82）、实时名单（CLO-81）、MCP（CLO-85）
- **怎么对账**：每个季度、每个 `transaction_code` 的行数和股数，和 SEC 数据集的 NONDERIV_TRANS / DERIV_TRANS 比（CLO-68）
  - STAGING → MART：行数在 `07_recon_checks.sql` 第 3 层；股数合计在第 8 层（每个季度 × `transaction_code` 的 `SUM(shares)`，和 `STAGING.TRANSACTION_LINE` 的交易行比，季度按 `transaction_date` 和 05 同样算），明细视图 `OPS.recon_mart_totals`

#### `MART.bridge_filing_owner`

- **grain**：一份申报 × 一个申报人，对应 Cloud SQL 的 `filing_owner`
- **主键**：`(accession, owner_cik)`
- **主要列**：`insider_sk`（按公开日对上当时的版本）、`is_director`、`is_officer`、`is_ten_percent_owner`、`is_other`、`officer_title`、`owner_name_as_filed`、`n_owners`
- **身份是申报当时写的**，天然就是按时间点的。"officer 或 director"在这里判断：只是 10% 股东的不算，同时是 director 的照样算（spec 3.1）
- **联合申报**【Q3】：事实表一行就是一笔交易，申报人放这张表。**数人头走这张表，但一份联合申报最多算 1 个人**（spec 3.1）：取符合身份条件的申报人里 `owner_cik` 最小的那个代表这份申报。股数和金额只从事实表加，不经过这张表
- **谁产出 / 谁在用**：同 `fact_insider_txn`

#### `MART.fact_fund_holding`

- **grain**：**一家机构 × 一只证券 × 一个季度末**，由 INFOTABLE 的多行汇总；**按事件日（季度末 + 45 天，周末或假日顺延）那天能看到的申报算**
- **主键**：`(fund_cik, cusip, quarter)`
- **主要列**：`fund_sk`、`security_sk`、`quarter`、`period_end_date`、`shares`、`value_usd`、`n_infotable_rows`、`source_accession`、`filing_date`、`is_amendment`
- **按 spec 3.2 建**：
  - 只用 `13F-HR`（含 combination report），不用 `13F-NT`；只算 `SSHPRNAMTTYPE = 'SH'`、`PUTCALL` 为空的行
  - 只算申报日 ≤ 事件日（顺延后）的申报；SEC 的截止日也是这样顺延的。截止日前交的更正版：`RESTATEMENT` 替换原来那份，`NEW HOLDINGS` 和原来那份合起来；比最晚那份 RESTATEMENT 早交的 `NEW HOLDINGS` 不算，同一天交的按 accession number 分先后；只有 `NEW HOLDINGS`、没有原件和 RESTATEMENT 时，最早那份当 base；`13F-HR/A` 或 `ISAMENDMENT = Y` 都算更正版（spec 3.2）
  - 迟交的和截止日以后的更正版**不进这张表**，留在 STAGING（EDA 可以看）。所以"持有机构数" = 这张表先按 `cusip` join `dim_security`（取那个季度有效的版本）拿 `issuer_cik`，再按公司数 `DISTINCT fund_cik`（这张表自己没有 `issuer_cik`）：这家公司所有合格普通股的 CUSIP 合起来，按 `fund_cik` 去重（spec 第 2 节 D10 v4 规则 A）
  - `value_usd` 统一成美元：**按申报日**分，2023-01-03 起交的按美元报，之前交的是千美元（不是按期末年份分：2022Q4 的报告大多已经是美元）。M2 由 CLO-53 统一。**已知问题**：有的申报没照规定的单位填，按申报日换算以后仍差 1000 倍（两个方向都有），所以 `value_usd` 不能当准确金额用，见 [`docs/data_sources.md`](data_sources.md) 第 2 节的已知问题（CLO-118）
  - 这张表是"持有机构数"的**唯一来源**。id_map 文件里的 `holders` 列数的是申报份数、含 PRN、没有截止日，不能拿来算信号
- **谁产出**：check-in 是 CLO-60 · Tianrun（GCS 上 2025-06-30、2025-09-30 两期，`01jun2025-31aug2025`、`01sep2025-30nov2025` 两个文件）；M2 来自 Databricks Gold（CLO-54 / CLO-56 · Xinran）
- **谁在用**：基金信号（CLO-71 / 72）、13F 对账（CLO-67）、EDA（CLO-76）
- **怎么对账**：每份申报 SUMMARYPAGE 自报的条数（`TABLEENTRYTOTAL`）和金额（`TABLEVALUETOTAL`），和这份申报在 `STAGING.FORM13F_INFOTABLE` 的全部行比（含期权和 PRN，更正版按它自己那份算；两边都是申报原样的单位）。比的是进这张表之前的明细，结果在 `07_recon_checks.sql` 第 7 层和 `OPS.recon_13f_summarypage`（CLO-67）
  - STAGING → MART 的合计：`07_recon_checks.sql` 第 8 层，按这张表有的每个季度，比行数（`SUM(n_infotable_rows)`）、`SUM(shares)`、`SUM(value_usd)`，和 05 选中的那些 INFOTABLE 明细行比（选行的 SQL 照抄 05 第 5 节，`snowflake/tests/test_recon_totals.py` 检查两边一样）。0 股的行两边都算（CLO-119）；金额按 05 的单位规则换算，所以 MATCH 只说明加载没丢没重，不说明金额对（CLO-118）。明细视图 `OPS.recon_mart_totals`

#### `MART.fact_daily_price`

- **grain**：**一个 ticker × 一个交易日**
- **主键**：`(ticker, date)`
- **主要列**：`close_adj_usd`（`post-market_close_adjusted`，收益用它）、`close_raw_usd`、`snapshot_date`
- **存快照**【Q13】：复权价会被追溯修改，所以加载时从 Marketplace 存一份进 RAW，带 `snapshot_date`，结果才能重现。取 universe 里的公司在那段时间**用过的所有 ticker**（包括改名以后的新 ticker，来自 id_map 和 Form 4 上的 `issuer_ticker_as_filed`）和 SPY。只取当时那一个 ticker 的话，改名会被误判成退市（spec 5.3）
- **范围**：check-in 是 2025-07-01 → 2026-08-07；M2 是 2018-05-01 起全部
- **谁产出**：CLO-60 · Tianrun（表名、列名见 CLO-63）
- **谁在用**：`event_return`、股价覆盖 EDA（CLO-78）
- **怎么对账**：SPY 有价的日期和 NYSE 日历逐日比（`OPS.RECON_TRADING_CALENDAR`）。CLO-63 那时查到 SPY 比 NYSE 日历少 1 天，CLO-60 查清楚了是 **2025-04-14**：那天 Curated Data 整张表都没有数据，是数据源缺了一天，不是休市。处理办法见 spec 第 4 节

#### `MART.fact_fundamental_pit`（M2）

- **grain**：**公司 × XBRL 标签 × 期间 × 申报（adsh）**，每个版本一行
- **主键**：`(cik, tag, ddate, qtrs, adsh)`
- **主要列**：`value_usd`、`ddate`（期末）、`qtrs`（0 = 时点值，4 = 年度）、`filed_date`（`sub.filed`，哪天公开）、`form`、`fy`、`fp`
- **只放 spec 第 7 节要用的标签**：`NetIncomeLoss`、`ProfitLoss`、`StockholdersEquity`、`StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest`、`NetCashProvidedByUsedInOperatingActivities`、`NetCashProvidedByUsedInOperatingActivitiesContinuingOperations`
- **不需要 SCD**：`ddate` 是"数属于哪一期"，`filed_date` 是"哪天知道"，每个版本本来就是一行（CLO-21）
- **谁产出**：FSN `sub` + `num` → GCS（CLO-35）→ Databricks（CLO-55）→ Snowflake（CLO-56）· Xinran
- **谁在用**：账面健康筛选（spec 第 7 节，P9-3）、财报 EDA（CLO-77）
- **怎么对账**：Apple 2009 财年总负债的两个版本，260.2 亿（2009-10-27 申报）和 158.6 亿（2010-10-27 申报）（CLO-55）

### 派生表（可以从上面的表 + `OPS.signal_config` 整张重建）

#### `MART.signal_company_quarter`

- **grain**：**一家公司 × 一个季度**。所有候选的公司季度都在，不只是被标记的，2×2 四个组才比得了
- **主键**：`(issuer_cik, quarter)`
- **主要列**：
  - 股票范围：`primary_cusip`（回测取价用的那只：上季度合格普通股里能对上 ticker、上季持有机构最多的那只，规则 B，spec 第 2 节 D10 v4；持有数不按它数）、`ticker`、`in_universe`、`exclude_reason`（不在范围里的原因，比如 `adr`、`not_common`、`no_form345_4q`、`prev_holders_lt_10`、`bad_check_digit`（D9 v4：校验位不对只排除那只 CUSIP，公司本身不排除；只有上季度去掉这些 CUSIP 后没有合格普通股剩下，公司才带这个原因）、`no_entry_price`）
  - 高管：`n_insider_sellers`、`insider_signal_date`（凑满第 3 个人的那份申报日，只作参考）、`is_insider_selling`
  - 基金：`n_holders`、`n_holders_prev`（都从 `fact_fund_holding` 数：这家公司所有合格普通股合起来，按 `fund_cik` 去重，D10 v4 规则 A；每个季度用那个季度有效的 id_map 归到发行公司 CIK，再按 CIK 配对；06 还没做到这一条，改写前的对账口径见 spec 第 2 节 D10 那行的过渡说明）、`holder_growth_pct`（小数，0.15 = +15%）、`holder_growth_pctile`、`is_fund_buying`（增长率严格大于本季度 universe 的 `PERCENTILE_CONT(0.80)`）
  - `event_date`（= 季度末 + 45 天，非交易日顺延，所有股票一样）、`cell`（`sell_buy` / `sell_nobuy` / `nosell_buy` / `nosell_nobuy`）、`config_version`、`passes_health_screen`（M2，可以为空）
- **规则**：全部按 spec 第 2–4 节，门槛从 `OPS.signal_config` 取
- **谁产出**：CLO-60 · Tianrun（"一个季度的信号查询能跑出来"）
- **谁在用**：CLO-71（check-in 的 2025Q3）；app、MCP 经 `signal_event_v` 读它，直到 view 换成读 `backtest_event`。全部历史的回测（CLO-72 / 73）不读这张表，读 `backtest_event`

#### `MART.backtest_event`

- **在哪**：Snowflake `INSIDERS.MART.BACKTEST_EVENT`（`snowflake/11_backtest.sql` 第 5 节建）
- **grain**：**一家候选公司 × 一个信号季度**，2018Q1–2025Q3（`backtest.first_quarter` → `last_quarter`）。候选公司 = 这个季度或上一季在 Gold 里有持有记录的发行公司 CIK；上季有人持有、这季没人持有的公司也在，持有数记 0（不然基金卖光的股票会从"基金不买"里消失，spec 第 2 节）。universe 外的公司也在，带 `exclude_reason`
- **主键**：`(issuer_cik, quarter)`（Snowflake 不强制；不重复靠 Gold 的粒度，`10_gold_publish.sql` 第 4 节查）
- **列**（26 列，和 `11_backtest.sql` 的 `CREATE TABLE BACKTEST_EVENT` 一致，顺序也一样）：

| 列 | 类型 | 意思 |
| -- | -- | -- |
| `issuer_cik` | VARCHAR(10) | 发行公司 CIK |
| `quarter` | VARCHAR(6) | 信号季度 |
| `prev_quarter` | VARCHAR(6) | 上一季（持有数增长、取价候选都看它） |
| `in_universe` | BOOLEAN | `exclude_reason` 为空 |
| `exclude_reason` | VARCHAR(32) | 第一条不满足的规则，顺序同 06：`adr`、`not_common`、`no_form345_4q`、`prev_holders_lt_10`（名字沿用 06，门槛是 `min_holders`）、`bad_check_digit`（D9）、`no_price_security`（上季没有能对上 ticker 的合格普通股 CUSIP，11 新加）、`no_entry_price` |
| `n_insider_sellers` | NUMBER(10,0) | 事件日前能看到的、合格的高管卖出人数（spec 3.1，同 06 第 3 节） |
| `insider_signal_date` | DATE | 凑满第 `min_distinct_people` 个人的那份申报日，只作参考 |
| `is_insider_selling` | BOOLEAN | `n_insider_sellers >= min_distinct_people` |
| `n_holders` | NUMBER(10,0) | Gold 的 `holders`：这家公司所有合格普通股合起来、按 `fund_cik` 去重（D10 v4 规则 A）；v5 起只数合计 `shares > 0` 的机构（CLO-119） |
| `n_holders_prev` | NUMBER(10,0) | 上一季，同一口径（Gold 的 `holders_prev`，没有就用上季 Gold 的 `holders`，都没有记 0。第一个回测季度（2018Q1）本季不在 Gold 的公司例外：`GOLD_13F_FUND_BUYING` 没有 2017Q4，改用上季 `GOLD_13F_HOLDERS_BY_CUSIP` 里持有数最多的那只合格 CUSIP 的数，只有一只时相同，多只时是下限；11 第 7b 节数这些行） |
| `holder_growth_pct` | FLOAT | `n_holders / n_holders_prev - 1`，小数，0.15 = +15%；`n_holders_prev = 0` 时为空 |
| `holder_growth_pctile` | FLOAT | 这季 universe 内的 `PERCENT_RANK`，只作参考（universe 外为空） |
| `growth_cutoff` | FLOAT | 这季 universe 的 `PERCENTILE_CONT(growth_percentile)`（universe 外为空） |
| `is_fund_buying` | BOOLEAN | `holder_growth_pct` 严格大于 `growth_cutoff`（universe 外为空） |
| `cell` | VARCHAR(12) | `sell_buy` / `sell_nobuy` / `nosell_buy` / `nosell_nobuy`（universe 外为空） |
| `event_date` | DATE | 季度末 + `disclosure_lag_days`，非交易日顺延（所有公司一样） |
| `entry_date` | DATE | `event_date` 之后的第一个交易日（第 0 天） |
| `price_cusip` | VARCHAR(9) | 取价用的证券（D10 规则 B：上季合格普通股里能对上 ticker 的，按上季持有机构数 → 上季 `value_usd` → CUSIP 排，入场日有价的第一只）。持有数不按它数 |
| `price_category` | VARCHAR(16) | 这只的类别（在 `universe.security_categories` 里的，或映射到 CIK、名称不像非普通股的 `unknown`） |
| `price_ticker` | VARCHAR(20) | 入场日有收盘价的那个价格表 ticker（只用来显示；按日取价用 `dim_security.price_ticker`） |
| `price_candidate_rank` | NUMBER(5,0) | 1 = 上季持有最多的那只；> 1 = 排在前面的入场日没价 |
| `n_price_candidates` | NUMBER(5,0) | 规则 B 的候选只数（> 1 = 多类股公司） |
| `entry_price_usd` | FLOAT | 入场日复权收盘价 |
| `gold_holder_growth` | FLOAT | Gold 自己算的 `holder_growth`，留着对账（11 第 7b 节） |
| `config_version` | NUMBER(10,0) | 用的 `OPS.signal_config` 版本 |
| `built_at_utc` | TIMESTAMP_NTZ | 这次建表的时间 |

- **规则**：按 spec 第 2–4 节和 D10 v4，门槛全部从 `OPS.signal_config` 最新版本取。基金一侧读 Gold（`STAGING.GOLD_13F_FUND_BUYING` 的持有数、`STAGING.GOLD_13F_HOLDERS_BY_CUSIP` 挑取价证券），universe 规则按 config 重判，再加 Form 3/4/5 回看和入场价两条
- **谁产出**：CLO-72 · Frank（`snowflake/11_backtest.sql`）
- **谁在用**：`12_backtest_report.sql`、`analysis/backtest_check.py`、CLO-73（显著性、敏感性）；`signal_event_v` 换来源以后，app（CLO-83）和 MCP（CLO-85）经 view 读
- **怎么加载**：每次整张 `CREATE OR REPLACE`（全量），可以重跑。建表前 11 先停在不满足的输入上：config 缺值或规则不同（-20101 / -20102），Gold 缺列、缺季度（`GOLD_13F_FUND_BUYING` 要有每个回测季度，`GOLD_13F_HOLDERS_BY_CUSIP` 还要有第一个回测季度的上一季）、规则列和 config 不一致、两张表不是同一次运行（-20103 – -20108），id_map / `dim_security` / 股价没覆盖全部季度（-20109 / -20110）
- **怎么对账**：11 第 7a 节（每季候选数、各 `exclude_reason`、四个 cell），第 7b 节（和 Gold 的 `holders_prev`、`holder_growth` 对，应为 0）；`analysis/backtest_check.py` 从导出的 CSV 重算每季 cutoff、`is_fund_buying`、`cell`

#### `MART.event_return`

- **在哪**：Snowflake `INSIDERS.MART.EVENT_RETURN`（`snowflake/11_backtest.sql` 第 6 节建）
- **grain**：**一个事件 × 一个收益窗口**（`returns.windows_trading_days`：30 / 90 / 180 个交易日）。只有 `backtest_event` 里 universe 内、有入场价的事件才有行
- **主键**：`(issuer_cik, quarter, window_trading_days)`（Snowflake 不强制）
- **怎么接**：和 `backtest_event` 按 `(issuer_cik, quarter)` 连。`cell`、`price_cusip` 已经抄进来了，算 2×2 不用连
- **列**（21 列，和 `11_backtest.sql` 的 `CREATE TABLE EVENT_RETURN` 一致，顺序也一样）：

| 列 | 类型 | 意思 |
| -- | -- | -- |
| `issuer_cik` | VARCHAR(10) | 发行公司 CIK |
| `quarter` | VARCHAR(6) | 信号季度 |
| `window_trading_days` | NUMBER(5,0) | 窗口长度（交易日） |
| `cell` | VARCHAR(12) | 同 `backtest_event.cell` |
| `price_cusip` | VARCHAR(9) | 同 `backtest_event.price_cusip`，股价按这只 CUSIP 拼 |
| `entry_date` | DATE | 第 0 天 |
| `exit_date` | DATE | 计划出场日：`trading_day_seq(entry_date) + N` 那天 |
| `eff_exit_date` | DATE | 实际用的收盘价那天（往前找或截断以后） |
| `return_status` | VARCHAR(24) | `ok`（出场日或往前 `exit_price_lookback_days` 个交易日内有价）/ `truncated`（之后没价，截在入场后最后一个有价日，SPY 算到同一天）/ `no_price_after_entry`（入场后一个价都没有，收益为空）/ `window_not_available`（股价数据止于计划出场日之前，窗口还没走完） |
| `is_truncated` | BOOLEAN | `truncated` 或 `no_price_after_entry`（退市敏感性用，CLO-73） |
| `truncated_at_date` | DATE | `truncated`：入场后最后一个有价日；`no_price_after_entry`：`entry_date`；其他为空 |
| `entry_price_usd` | FLOAT | 入场日复权收盘价 |
| `exit_price_usd` | FLOAT | `eff_exit_date` 的复权收盘价（`exit_ticker` 的；换过 ticker 时和 `entry_price_usd` 不在同一个复权基准上，不能直接相除） |
| `exit_ticker` | VARCHAR(20) | 出场价来自哪个价格表 ticker（改名后可能和入场的不同） |
| `bench_entry_usd` | FLOAT | `benchmark.ticker`（SPY）入场日收盘价 |
| `bench_exit_usd` | FLOAT | SPY 在 `eff_exit_date` 或之前最近一天的收盘价 |
| `bench_exit_date` | DATE | 上面那天 |
| `stock_return` | FLOAT | 从入场到 `eff_exit_date` 的收益，按天连乘：同一个 ticker 内是当天收盘 / 前一个收盘，换 ticker 的那一步记 0。没换过 ticker 时等于 `exit_price_usd / entry_price_usd - 1` |
| `spy_return` | FLOAT | SPY 同一段日子的收益 |
| `excess_return` | FLOAT | `stock_return - spy_return`；只有 `ok`、`truncated` 有值 |
| `config_version` | NUMBER(10,0) | 用的 `OPS.signal_config` 版本 |
| `built_at_utc` | TIMESTAMP_NTZ | 这次建表的时间 |

- **规则**：按 spec 第 5 节。股价按 CUSIP 取：入场价用信号季度季末 `dim_security` 给这只 CUSIP 的 ticker（没有价再用入场日有效的、再用其他版本的）；入场以后一直用这个 ticker，它在窗口里最后一个收盘价之后才换到同一 CUSIP 的其他 ticker，所以改名（FB → META）是一条序列（5.3、5.4）。不按天跟着 `dim_security` 换：id_map 有的季度给错 ticker（42330P107 Helix 在 HLX、HOS 之间来回），按天换会把两家公司的价格拼在一起。换 ticker 时收益按天连乘、换的那一步记 0：两个 ticker 的复权价各自只按自己后来的拆股调整，直接相除会差几个数量级（12/6 试跑：MURF → CDT 读成 +1.96 亿倍）。收盘价为 0 当作没有价；一段超过 `security_gap_trading_days`（20）个交易日没有收盘价的空档当作这只证券停止交易，序列截在空档前（空档后同一个 ticker 往往是破产重组后的新股，比如 GPOR 2020-11-25 停、2021-05-17 新股接着用 GPOR，试跑里读成 +402 倍，spec 5.4）。v6 以前用的是 `exit_price_lookback_days`（5）；12/6 看过试跑结果后改成单独的 20，理由是数据质量：7–20 个交易日的空档前后价格中位数只差 0.6%，是同一只股票的数据缺口（`signals.yaml` v6 文件头）。短空档接上以后，出场日仍然要在往前 `exit_price_lookback_days` 个交易日内有价，出场日落在空档中间的照样算 `truncated`；退市截断，股票和 SPY 都只算到最后一个有价的交易日（5.2）
- **主结果包括截断的事件**：`12_backtest_report.sql` 只去掉 `window_not_available`；`no_price_after_entry` 算进 n，但没有收益。把截断的也丢掉，就是把后来退市的公司排除在外，等于重新引入幸存者偏差
- **谁产出**：CLO-72 · Frank（`snowflake/11_backtest.sql`，全部历史）。check-in 的一个季度（CLO-71）是 `08_checkin_result.sql` 直接出图，没有建这张表
- **谁在用**：CLO-73（显著性、敏感性）、`12_backtest_report.sql`、`analysis/backtest_check.py`、app 的回测页面（CLO-83）、MCP
- **怎么加载**：同 `backtest_event`，每次整张重建，和它在同一次运行里建
- **怎么对账**：11 第 7c 节（每个窗口各 `return_status` 的行数；同一季度同一窗口的 `exit_date` 必须一样）；`analysis/backtest_check.py` 重算 12 第 3 节的总表

#### `MART.signal_event_v`（视图）

- **为什么有这层**：app 和 MCP 只从这个 view 读信号事件，换数据来源时读的人不用改（Frank 11/28 在 CLO-65 定的，第 7 条）
- **grain**：同来源表，**一家公司 × 一个信号季度**；`(issuer_cik, quarter)` 唯一（来源表的主键，view 本身不约束）
- **列**（16 列，顺序固定）：`issuer_cik`、`quarter`、`ticker`、`in_universe`、`exclude_reason`、`n_insider_sellers`、`insider_signal_date`、`is_insider_selling`、`n_holders`、`n_holders_prev`、`holder_growth_pct`、`holder_growth_pctile`、`is_fund_buying`、`cell`、`event_date`、`config_version`。含义同 `signal_company_quarter`
- **来源**：
  - 现在：`signal_company_quarter`（06，只有 2025Q3，`signals.yaml` v3）。16 列它都有，没有补 NULL 或算出来的列
  - CLO-72 的 `11_backtest.sql` 真跑以后：改成读 `backtest_event`（2018Q1–2025Q3，v4），列名和顺序不变。改法写在 `13_signal_event_view.sql` 第 3 节
  - `ticker` 两边不是同一个东西：06 是 id_map 给主 CUSIP 的 ticker；`backtest_event` 是 `price_ticker`（入场日有收盘价的那个价格表 ticker）。只用来显示，按时间取价照旧用 `dim_security.price_ticker`
  - 换来源后值会变的列：`quarter`（从 1 个季度变成 31 个）、`exclude_reason`（多一个 `no_price_security`）、`n_holders` / `n_holders_prev`（v3 数主 CUSIP 的 13F 申报人，v4 按公司所有合格普通股数不同的基金，D10 规则 A）、`config_version`
- **收益**：不在这个 view 里，读 `event_return`，按 `(issuer_cik, quarter)` join
- **谁产出**：CLO-85 · Tianrun（`snowflake/13_signal_event_view.sql`）；换来源：CLO-72 · Frank
- **谁在用**：app、MCP（CLO-85）
- **怎么对账**：view 行数 = 来源表行数（`13_signal_event_view.sql` 第 2 节）

### 查询示例（门槛实际从 `OPS.signal_config` 取）

2×2 的超额收益：

```sql
SELECT r.cell, r.window_trading_days, COUNT(*) AS n, COUNT(r.excess_return) AS n_with_return,
       AVG(r.excess_return) AS avg_excess, MEDIAN(r.excess_return) AS med_excess,
       AVG(IFF(r.is_truncated, 1, 0)) AS truncated_share
FROM mart.event_return r                         -- 只有 universe 内、有入场价的事件
WHERE r.return_status <> 'window_not_available'  -- 截断的照样算进主结果
GROUP BY 1, 2 ORDER BY 1, 2;
```

某家公司 2025Q3 谁卖了（公司名用当时的版本）：

```sql
SELECT c.name, i.name AS insider, b.officer_title, t.transaction_date, t.shares, t.value_usd
FROM mart.fact_insider_txn t
JOIN mart.bridge_filing_owner b USING (accession)
JOIN mart.dim_insider i ON i.insider_sk = b.insider_sk
JOIN mart.dim_company c ON c.company_sk = t.company_sk
WHERE t.issuer_cik = '0000320193' AND t.quarter = '2025Q3'
  AND t.transaction_code = 'S' AND t.is_current_version;
```

### check-in 和 M2 各做到哪

| 表 | check-in（11/14 前，只有 2025Q3） | M2（全部历史） |
| -- | -- | -- |
| `dim_date`、`dim_fund` | ✅ | 不变 |
| `dim_company`、`dim_insider`、`dim_security` | ✅ 有 SCD2 的列，但只有一个季度，基本每个只有一个版本 | 真正的历史版本（CLO-62：每次从全部历史重算版本，按代理键 MERGE，信息变了就多一行、上一行收尾；FB → META 能看到两个版本）；`dim_security` 换成 id_map v2（CLO-50） |
| `fact_insider_txn` + 桥表 | ✅ 交易日在 2025Q3，来自 GCS 上的 SEC 数据集；4/A 用简化版处理（见上） | 2018Q1 → 2025Q3 全部，来源换成 Cloud SQL 同步（CLO-47），MERGE（CLO-61） |
| `fact_fund_holding` | ✅ 2025-06-30、2025-09-30 两期，GCS 直接进 Snowflake | 2017Q4 起全部（2018Q1 要和上季度比），来自 Databricks Gold |
| `fact_daily_price` | ✅ universe 里的 ticker + SPY，2025-07-01 → 2026-08-07 | 2018-05-01 起全部 |
| `signal_company_quarter` | ✅ 2025Q3（06；CLO-71 出图） | 全部历史由 `backtest_event` 做（CLO-72） |
| `backtest_event`、`event_return` | ❌（check-in 的收益由 `08_checkin_result.sql` 直接算） | 2018Q1–2025Q3 共 31 个季度（`11_backtest.sql`，CLO-72）；稳健性和敏感性（CLO-73） |
| `fact_fundamental_pit` | ❌ | ✅（CLO-55 / 56） |
| `OPS.recon_*` | 行数对账（CLO-59 对 CLO-37 的行数） | 完整对账（CLO-66 / 67 / 68） |

**check-in 要多加载的一点数据**："事件日前 4 个季度内交过 Form 3/4/5"这一条（spec 第 2 节）要用到 2024Q4 到 2025Q3 的申报记录，所以 check-in 除了 2025q3、2025q4 两个季度，还要把 `2024q4`、`2025q1`、`2025q2` 的 **SUBMISSION 表**加载进 STAGING（只要这一张，很小；文件都已经在 GCS 上了）。

**check-in 的 Form 4 不经过 Cloud SQL**【Q14】：CLO-47 挪到了 M2，所以 check-in 时 Form 4 从 SEC 数据集直接进 Snowflake。STAGING 的 Form 4 表按 Cloud SQL 的结构建，M2 只换来源，MART 不用改。slide 上如实写："目标架构是 Cloud SQL → Snowflake，check-in 时这一段还没接上。"
