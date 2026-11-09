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
    filing |o--o| filing : "superseded_by_accession"
    transaction_line ||--o{ transaction_line_footnote : "line key"
    footnote ||--o{ transaction_line_footnote : "accession, footnote_id"
    security ||--o{ id_map : "cusip"

    company {
        CHAR10 cik PK
        VARCHAR name
        VARCHAR ticker
        DATE first_filing_date
        DATE last_filing_date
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
        CHAR20 superseded_by_accession FK
        BOOLEAN aff10b5_one
        VARCHAR source "dataset or live"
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
- **更正版（4/A）**：自己占一行 `filing`。`superseded_by_accession` 指向替换它的那份，由 P3-3 填。原始那份保留不删，方便以后对账。
