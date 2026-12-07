# 上下文地图

遇到问题，先在这里查"去哪找"，只读需要的那一处。

两条原则：

1. 一样东西只有一个家，别的地方只放链接。
2. Linear 里的东西尽量按"怎么查"去找，不靠写死的编号。issue 会越来越多，写死的编号很快就会过时。只有少数固定的位置写编号，比如环境值在 CLO-27。

规则以 `CLAUDE.md` 和 `docs/WORKFLOW.md` 为准。Linear project 描述里的"合作约定"如果和它们不一致，以 repo 里的为准。

## 1. 常见问法 → 去哪找

### 开工

| 问法 | 怎么查 |
|---|---|
| 这个 cycle 我还有什么没做完？ | 四处都要查，最后汇总成一张表：<br>① **Linear 任务**：`list_cycles(teamId="CLO", type="current")` 拿到当前 cycle，再 `list_issues(team="CLO", assignee="me", cycle=<当前 cycle 编号>)`，去掉 Done 和 Canceled；按 priority 和 due date 排，标出过期的和被卡住的（看 `get_issue` 的 relations）。<br>② **我开的 PR**：`gh pr list --author "@me" --state open --json number,title,reviewDecision,url`。`CHANGES_REQUESTED` 的要先改，用 `gh pr view <编号> --comments` 读意见。<br>③ **等我 review 的 PR**：`gh pr list --search "review-requested:@me" --state open`。<br>④ **新消息**：Linear 的 `get_notifications`，看有没有人 @ 我、我的 issue 下有没有新评论。 |
| 接着做 CLO-xx | 按 `CLAUDE.md` 的规则读这条 issue：描述 + 全部评论 + parent + blocked by / related 的完成评论。挂着 PR 的，再用 `gh pr view <编号> --comments` 读 review 意见。然后看 issue 里提到的代码和文档。 |
| 我在等谁？ | `get_issue(id, includeRelations=true)` 里的 blocked by，看那几条的状态和 assignee。 |
| 谁在等我？ | 同上，看 blocks。 |
| 整个项目到哪了？ | Linear project 最新一份 status update（每周日的总结，用 `get_status_updates` 读）；时间节点用 `get_project(includeMilestones=true)`。 |

### 干活中

| 问法 | 去哪找 |
|---|---|
| 某人的结果做完了吗？我怎么用？ | 那条 issue 完成评论里的"给下游"一节；表结构看 `docs/data_model.md`。不知道是哪条 issue 时，用 `list_issues(team="CLO", query="关键词")` 搜。 |
| 这张表的 grain、主键、列是什么？谁在用？ | `docs/data_model.md` |
| Databricks 上 13F 是怎么洗的（VALUE 单位、更正版、CUSIP、SH/PRN）？ | `docs/silver_13f_rules.md`；代码在 `spark/jobs/silver_13f.py` |
| 持有基金数、增长率、80 分位是怎么算的？事件日怎么定？ | `docs/gold_13f_fund_buying.md`；代码在 `spark/jobs/gold_13f.py`。口径依据是 `docs/signal_spec.md` 第 2、3.2、4 节 |
| Databricks 的 Gold 表怎么进 Snowflake？ | `docs/gold_13f_fund_buying.md` 第 8.5 节；`spark/04_publish_gold.py` → `snowflake/10_gold_publish.sql` |
| 某个规则、门槛为什么这么定？ | 决定都写在 label 为 `Decision` 的 issue 的评论里：`list_issues(team="CLO", label="Decision")`，再读评论。门槛的值在 `config/signals.yaml`，信号和回测的完整 spec 在 `docs/signal_spec.md`。 |
| 某个 spike 查出了什么？ | label 为 `Spike` 的 issue 的完成评论。 |
| 文件放哪？表和列怎么命名？ | `CLAUDE.md` 的"约定"；目录见下面第 3 节。 |
| 怎么连 GCP、Cloud SQL、Snowflake？ | `docs/setup.md`；环境值在 Linear CLO-27 的评论里，各自填进 `.env`。 |
| 数据从哪来、多大、有什么坑？ | `docs/data_sources.md` |
| 数字对过没有？对账、数据测试、每一步跑了多久 | `docs/results/reconciliation.md`（冻结后统一重核，CLO-124）；`docs/results/pipeline_runs.md`（每一步的运行记录） |
| 回测结论、显著性、结果图在哪？ | README 的 Findings；每个数和稳健性在 `docs/results/backtest_significance.md`（CLO-73，`analysis/significance.py` 生成）；四组 × 三个窗口的图 `docs/results/backtest_findings.png`，用 `analysis/backtest_chart.py` 从 `backtest_significance_main.csv` 重出，不用连 Snowflake（CLO-74） |
| 架构图在哪？图上每条线流的是什么？ | `docs/architecture/README.md`（v3.2 图上编号 1–15 对应它的线表，颜色对应组件表的状态） |
| 课程对某一项是怎么要求的？ | Linear project 描述的"评分标准"一节（中文整理；Canvas 原文不放进 repo） |

### 收工

| 问法 | 去哪找 |
|---|---|
| 做完了，帮我收尾 | `docs/WORKFLOW.md` 第 3 节：测试 → commit → PR → 完成评论 → 改状态 → @ 下游 |
| 我改了表结构或接口，要通知谁？ | `docs/data_model.md` 里这张表的"谁在用"，在 Linear 评论里 @ 他们 |
| 帮我 review 队友的 PR | 用 `/review-pr <编号>`（`.claude/commands/review-pr.md`）。它会读 PR 本身、对应 issue 的完成标准、`CLAUDE.md` 的约定、PR 模板里的检查项 |

### 周末和展示

| 问法 | 去哪找 |
|---|---|
| 这周进度怎么样？下周拉哪些任务？ | 每周日的 status update；生成方法见 `docs/WORKFLOW.md` 第 6 节 |
| check-in 或录像里我那段讲什么？ | 自己负责的那几条 issue 的完成评论（数字、截图、遇到的坑）+ Linear project 描述里的评分标准 |

## 2. Linear 地图

| 东西 | 在哪 |
|---|---|
| 项目背景、评分标准的中文整理 | Linear project "Insiders Sell, Funds Buy（ADSP 31011 期末项目）" 的描述 |
| 时间节点（M0–M4，带 🚩 的是官方截止） | project 的 milestones |
| pipeline 的每一段（区域） | 标题以【区域】开头的 parent issue（P0–P14）；具体任务是它们的 sub-issue |
| 决定和理由 | label 为 `Decision` 的 issue 的评论 |
| 探路结论 | label 为 `Spike` 的 issue 的完成评论 |
| 环境值（project ID、bucket 名、区域） | CLO-27 的评论 |
| 每周进度总结 | project 的 status update（每周日） |
| 本周要做的事 | 当前 cycle |

## 3. Repo 地图

| 目录 | 放什么 |
|---|---|
| `ingestion/` | 下载 SEC 文件到 GCS；实时 Form 4 poller 和解析器；`ingestion/spikes/` 放探路脚本 |
| `cloudsql/` | 业务库的表结构和加载脚本 |
| `spark/` | Databricks（PySpark）的 notebook 和作业 |
| `snowflake/` | star schema、转换、信号、对账的 SQL（`00_setup.sql` 是账号设置） |
| `app/` | Streamlit app |
| `mcp/` | 给 Claude 用的 MCP server |
| `config/` | 共用配置，比如 `signals.yaml` |
| `docs/` | 这份地图、工作流程、数据模型、数据源、环境设置 |
| `.github/` | PR 模板；`workflows/claude-review.yml` 是 GitHub 上的 Claude 自动 review（现在暂停，见 `docs/WORKFLOW.md` 第 5 节），`scripts/linear_sync_review.py` 把它的结果同步到 Linear |
| `.claude/` | 大家共用的 Claude 设置：`settings.json`（允许改 Linear 状态、发评论，规矩见 `CLAUDE.md`；还挂着规则检查的 hook）、`commands/review-pr.md`（本地 review 用的 `/review-pr`）和 `hooks/check-rules.sh`（打开 Claude 时检查规则有没有更新，见 `docs/WORKFLOW.md` 第 8 节）。个人设置放 `settings.local.json`，不 commit |
| 各模块下的 `tests/` | 测试（例：`ingestion/tests/`） |

## 4. GCS 地图（bucket 名见 CLO-27）

| 前缀 | 放什么 |
|---|---|
| `raw/<source>/<period>/` | SEC 原始文件，原样保存，只增不改（例：`raw/form345/2025q3/2025q3_form345.zip`） |
| `manifests/` | 下载清单：文件名、大小、校验码、下载时间 |
| `staged/` | 转换后的文件（Parquet 等） |
| `_test/` | 测试用的小文件 |
