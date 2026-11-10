# 数据模型（接口合同）

每张表一节，写清楚 grain、主键、谁产出、谁在用。这份文件就是大家之间的接口：

- 要改表结构：先在 Linear 评论里 @ "谁在用"里的人，再开 PR（Frank review）。
- 数据模型 v1 的目标日期是 11/10（见 Linear project 计划）。哪些数据放 Cloud SQL，以 P0-4（CLO-23）的决定为准。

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
- **谁在用**：P4-3（CLO-47）同步到 Snowflake，P7-5（CLO-62）在那边做成 SCD2 的 `dim_company`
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

待 P7 填。
