# Cloud SQL ER 图（P4-2 · CLO-46）

DDL 在 [`cloudsql/sql/001_schema.sql`](../cloudsql/sql/001_schema.sql)。每张表的 grain、主键、谁产出、谁在用，见 [`data_model.md`](data_model.md) 的 Cloud SQL 一节。GitHub 会直接把下面的图画出来。

```mermaid
erDiagram
    company ||--o{ filing : "issuer_cik"
    company ||--o{ id_map : "cik (nullable)"
    reporting_owner ||--o{ filing_owner : "owner_cik"
    filing ||--|{ filing_owner : "accession"
    filing ||--o{ transaction_line : "accession"
    filing ||--o{ footnote : "accession"
    filing |o--o{ filing : "amends_accession (on the 4/A)"
    transaction_line ||--o{ transaction_line_footnote : "line key"
    footnote ||--o{ transaction_line_footnote : "accession, footnote_id"
    security ||--o{ id_map : "cusip"

    company {
        CHAR10 cik PK
        VARCHAR name
        VARCHAR ticker "convenience copy"
    }
    reporting_owner {
        CHAR10 owner_cik PK
        VARCHAR name
    }
    filing {
        CHAR20 accession PK
        VARCHAR document_type "3 3A 4 4A 5 5A"
        CHAR10 issuer_cik FK
        DATE period_of_report
        DATE filing_date
        DATETIME accepted_at_utc
        DATE date_of_original_submission
        CHAR20 amends_accession FK "only on a 4/A"
        BOOLEAN aff10b5_one
        VARCHAR source "dataset or live"
        DATETIME6 updated_at_utc "sync watermark"
    }
    filing_owner {
        CHAR20 accession PK, FK
        CHAR10 owner_cik PK, FK
        BOOLEAN is_director
        BOOLEAN is_officer
        BOOLEAN is_ten_percent_owner
        VARCHAR officer_title
    }
    transaction_line {
        CHAR20 accession PK, FK
        CHAR1 table_kind PK "N or D"
        BOOLEAN is_holding PK
        SMALLINT line_no PK
        CHAR1 transaction_code
        DATE transaction_date
        DECIMAL shares
        DECIMAL price_per_share_usd
        CHAR1 acquired_disposed
        DECIMAL shares_owned_after
    }
    footnote {
        CHAR20 accession PK, FK
        VARCHAR footnote_id PK
        TEXT footnote_text
    }
    transaction_line_footnote {
        CHAR20 accession PK, FK
        CHAR1 table_kind PK, FK
        BOOLEAN is_holding PK, FK
        SMALLINT line_no PK, FK
        VARCHAR footnote_id PK, FK
        VARCHAR field PK
    }
    security {
        CHAR9 cusip PK
        CHAR6 cusip6
        VARCHAR category
        VARCHAR name_13f
        CHAR12 composite_figi
    }
    id_map {
        CHAR9 cusip PK, FK
        CHAR6 quarter PK "2026Q2"
        CHAR10 cik FK
        VARCHAR ticker
        VARCHAR method
        BOOLEAN needs_review
    }
```

## 为什么这样拆（3NF）

- **公司和申报人各一张登记表**：名字、ticker 只取决于 CIK，不在每份申报里重复存。申报上原样写的名字另存在 `*_as_filed` 列里，P8 对账时可以对照原文。
- **`filing_owner` 是桥表**：一份 Form 4 可以有多个申报人（联合申报，见过 7 人的）。董事、高管、10% 股东这些身份取决于"这个人在这份申报上"，不只取决于人本身，所以放在桥表里，不放进 `reporting_owner`。
- **`transaction_line` 用自然主键**：`(accession, table_kind, is_holding, line_no)`。同一份申报重复加载，主键也完全相同，所以重跑不会多出行，正好满足 P3-3 的完成标准（重跑新增 0 行）。
- **脚注拆成两张表**：`footnote` 存脚注原文，`transaction_line_footnote` 记"哪一行的哪个字段引用了哪条脚注"。这样不用把 `F1,F2` 这种逗号列表存进一列，表结构保持在 1NF。
- **`security` 和 `id_map` 分开**：CUSIP 的固定属性（发行人代码、类别、FIGI）放在 `security`，"某个季度这个 CUSIP 对应哪家公司、哪个 ticker"放在 `id_map`，按季度一行。这样 ticker 换手或公司换 CIK（XOM、BNY）时不会改坏历史；P5-3 再加有效期。
- **更正版（4/A）**：自己占一行 `filing`，在**更正版**这一行存 `amends_accession`（指向它替换的上一个版本：第一份 4/A 指向原始，第二份 4/A 指向第一份）。loader 加载时写好；版本晚到时（比如原始比 4/A 晚入库）会回头改 4/A 这一行。原始那行保留、不改，所以 `filing` 基本只增不改：
  - 重跑不会出错：loader 先按 `accession` 查一下，已经入库的那份直接跳过（只补还缺的公开日期），所以不会撞主键，也不用先删后写（先删原始申报会撞外键）。loader 不用 `INSERT IGNORE`，因为它会把外键和 CHECK 的错误一起吞掉。parser 的输出里没有 `amends_accession` 这个字段，所以重跑也不会把链接写回 NULL。
  - 同步不会漏：原始那行不会因为 4/A 到了而变化，CLO-47 不需要靠"原始那行被改了"才能发现它已经失效。
  - "当前有效的版本"用查询推出来，已经建成视图 `filing_current`（没有被任何 4/A 指向的申报）。信号和计数用它，不要直接用 `filing`。
  - **同一族才会互相关联**：同一发行人、同一报告期、同一表单，并且**申报人集合完全相同**。所以 A 的 4/A 不会连到 A+B 的联合申报，也不会连到 B 的申报（CLO-42 review）。
  - 4/A 写明了原始申报日期：先找 `filing_date` 正好是这一天的原始申报；没有的话，再找没有 `filing_date`、`accepted_at_utc` 换成纽约时间后是这一天的 live 原始申报。不会因为"最新"就选中别的那份。
  - **加载顺序不限**：4/A 先到时，`amends_accession` 先留 NULL，原始申报入库时由 `relink_family` 补上。原始申报比数据集覆盖范围还早、一直找不到的，就是孤立的 4/A，彼此只在"写明的原始日期相同"时才串成链。`relink_all` 返回的 `chain_health`（`orphan_chains`、`orphans_left`、`forks`）就是 P8-3 对账要看的数。
  - "原始那行不改"指的是它的 `amends_accession` 永远是 NULL，不会因为 4/A 到了而变。只有补公开日期时（live 先到、数据集后到，补上 `filing_date`），这一行会被 UPDATE、`updated_at_utc` 会变。
- **ID 列用 `ascii_bin`**：CIK、CUSIP、accession、quarter 这些列是 `CHARACTER SET ascii COLLATE ascii_bin`，外键两边一致。库默认的 collation 不区分大小写，会让 CHECK 里的 `REGEXP` 放过小写 CUSIP，到 Snowflake 里做区分大小写的 join 就对不上。
- **公开日期不能为空**：`filing_date` 和 `accepted_at_utc` 至少有一个（CHECK）。回测按"公开时间"算事件日，两个都空的行会被丢掉或者造成 look-ahead。
- **同步 watermark**：`filing.updated_at_utc`（`DATETIME(6)`，UTC，每次 UPDATE 都会变）。它是语句执行时间，不是提交时间，所以 CLO-47 每次往回多取几分钟的重叠窗口，在 Snowflake 用 MERGE 去重。每个 loader 连上后先 `SET time_zone = '+00:00'`。
