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

待 P4-2 填。

## Snowflake（star schema，OLAP）

待 P7 填。
