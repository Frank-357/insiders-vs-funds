# spark/

Databricks（PySpark）的 notebook 和作业。notebook 用 Databricks 的 `.py` 源码格式存（第一行 `# Databricks notebook source`），diff 里只有代码，没有输出。

## 怎么在自己的 workspace 里用（Free Edition 不能共用，每人一个）

1. 注册 Databricks Free Edition（<https://www.databricks.com/learn/free-edition>）。
2. 左边 **Workspace** → 创建 **Git folder**，URL 填 `https://github.com/Frank-357/insiders-vs-funds`。第一次要在 Databricks 里关联自己的 GitHub 账号。
3. 打开 `spark/00_smoke_test.py`，计算资源选 **Serverless**，运行。输出 `id` 一列，值 0 到 9，就算通了。

改 notebook 时在自己的 branch 上改，通过 Git folder 里的 Git 菜单 commit / push，开 PR 的规则和别的代码一样（见 `docs/WORKFLOW.md`）。提交前不要带输出。

> 第 2 步的界面是按 Databricks 文档写的，还没有另外三人实际走过一遍。谁走通或卡住了，请在 CLO-29 下说一声，这里再改。

## notebook 列表

| 文件 | 做什么 | issue |
|---|---|---|
| `00_smoke_test.py` | 确认 Serverless 能跑 | CLO-29 |
| `10_fsn_pit.py` | FSN `sub` + `num` → Bronze / Silver / Gold，`gold_fundamental_pit` 每个版本一行；SQL 在 `fsn_pit_sql.py`，本地用 sqlite 测（`ingestion/tests/test_fsn_pit_sql.py`） | CLO-55 |

`10_fsn_pit.py` 需要自己 workspace 里的 secret scope `team6` / `gcs-sa-key`（CLO-51），`bucket` 填在 widget 里，不写进代码。
