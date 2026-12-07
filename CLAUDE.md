# CLAUDE.md · Team 6 期末项目（ADSP 31011）

每次在这个 repo 里打开 Claude，都会自动读到这份文件。这里只放硬规则和"去哪找"。

**找东西先查地图 [`docs/CONTEXT.md`](docs/CONTEXT.md)，只读需要的那一处，不要通读整个 repo。**

## 每次对话先做：确认规则是最新的

规则只以 GitHub 上 `origin/main` 的版本为准。你本地这份可能是旧的，比如还在自己的 branch 上，或者很久没 pull。

- 每次打开 Claude，`.claude/hooks/check-rules.sh` 会自动运行，结果以 **"[规则检查]"** 开头出现在上下文里。按它说的做。
- 上下文里没有"[规则检查]"（比如用户没确认信任项目设置，hook 没跑）：先自己跑一次 `bash .claude/hooks/check-rules.sh`，再回答用户的问题。
- 规则有更新时：这次对话按 `git show origin/main:<文件>` 读到的新版本办事，告诉用户改了什么。pull 或 merge 之前先问用户。
- 为什么要这样做，见 `docs/WORKFLOW.md` 第 8 节。

## 项目一句话

高管在卖、基金在买的时候，谁对？用 SEC 的 Form 4（高管交易）、13F（基金持仓）、财报（FSN）和股价回测。回测窗口是 2018Q1–2025Q3 的 31 个季度（股价从 2018-05 才有，见 Linear CLO-24 的决定）；原始数据照样全量加载。

```
SEC 批量文件 + 实时 Form 4 feed
  → Cloud Storage（raw，原样保存）
  → Cloud SQL（业务库：Form 4、公司和内部人登记表、ID 对照表）
  → Databricks（13F、FSN 的清洗和 CIK–CUSIP–ticker 三方 join）
  → Snowflake（star schema、信号、对账）
  → Streamlit + Claude over MCP
```

## 任务以 Linear 为准

- Workspace "Cloud Native Final Project"，team key `CLO`，每周一个 cycle（周一到周日）。
- **读一个 issue = 描述 + 全部评论 + 它的 parent（区域）+ blocked by / related 那几条的完成评论。**
  - Linear MCP 的 `get_issue` 不带评论，评论一定要另外用 `list_comments` 读。大家的报告、反馈、结论都在评论里。
  - 要看 issue 之间的关系，就在 `get_issue` 里打开 `includeRelations`。评论里的截图用 `extract_images` 看。
- 动手前先读对应的 issue。用户只说"接着做"、没说是哪条时，先问清楚。
- **blocked by 的那条不是 Done 时，先读它的最新评论**，不要只看状态。评论里写明你要的东西已经能用了，就告诉用户，等用户确认后开工；没写的话，告诉用户卡在哪、该找谁。完整规则见 `docs/WORKFLOW.md` 的"依赖和完成标准"。
- **issue 挂着 PR 的，也要读 PR**：状态、review 结论和意见（`gh pr view <编号> --comments`）。review 要求修改时，PR 上的意见就是下一步要做的事。
- 常见问法怎么查，见 `docs/CONTEXT.md` 第 1 节。"这个 cycle 我还有什么没做完"要同时查 Linear 任务、我开的 PR、等我 review 的 PR、Linear 新消息四处。

## 开工和收工

完整步骤和评论模板见 [`docs/WORKFLOW.md`](docs/WORKFLOW.md)。最少要做到：

1. **开工**：`git pull` → 按上面的规则读 issue → 状态改 In Progress → 开 branch `clo-<编号>-<英文短描述>`（例：`clo-33-sec-downloader`）。
2. **收工**：跑测试 → commit（开头写 `CLO-<编号>:`）→ push → 开 PR（按模板，用 `--reviewer` 点名 reviewer；一般点名用这份产出的人，不要默认点 Frank，规则见 `docs/WORKFLOW.md` 第 5 节）→ 在 issue 下写完成评论（必须有"给下游"一节）→ 改状态 → @ 会用到结果的人。
3. 结论只写在 Linear 的完成评论里。PR 描述里放 issue 链接，不重复写结论。

## 可以直接做 / 要先问用户

| 可以直接做 | 要先问用户 |
|---|---|
| 读任何 issue、评论、代码、PR | 合并 PR |
| 改自己 issue 的状态，写评论，@ 相关的人 | 改别人的 issue（assignee、描述、状态） |
| 在自己的 branch 上 commit、push，开 PR | 改 `CLAUDE.md`、`docs/WORKFLOW.md`、`config/`、表结构（这几样由 Frank review） |
| | 直接推 main；删文件、删 branch |
| | 新建或升级会花钱的云资源（实例、规格、长期运行的服务） |

**改 Linear 状态和发评论**：repo 的 `.claude/settings.json` 已经允许 Linear 的 `save_issue` 和 `save_comment`，不会再被权限检查拦下。权限放开了，所以要按下面的规矩用：

- **只改自己的 issue，而且要有依据**：开了 PR 才改 In Review；PR 合并了才改 Done；没有代码的任务，完成评论写好了才改 Done。先写完成评论，再改状态。状态的含义见 `docs/WORKFLOW.md` 第 2 节。
- **改别人的 issue**（状态、assignee、描述）照旧要先问用户。例外：review 要求修改时，按 WORKFLOW 第 5 节把那条改回 In Progress。
- **被权限检查拦下时，不要去改任何 settings 给自己加权限**。告诉用户两条路：在 Linear 里自己点一下；或者先 `git pull`（在自己的 branch 上就 merge main）拿到最新的 `.claude/settings.json`，再开一个新对话。

## 约定

- **ID**：CIK 一律补零成 10 位字符串（`0000320193`）；CUSIP 9 位大写；ticker 大写。
- **时间**：统一存 UTC；日期写 `YYYY-MM-DD`。
- **单位**：写进列名，比如 `value_usd`、`shares`。
- **Snowflake**：schema 分 `RAW / STAGING / MART / OPS`；事实表叫 `fact_*`，维度表叫 `dim_*`。
- **GCS**：`raw/<source>/<period>/<原文件名>`，`raw/` 只增不改；转换后的文件放 `staged/`。
- **SEC 请求**：`User-Agent` 用环境变量 `SEC_USER_AGENT`（带名字和邮箱），每秒最多 10 个请求，超了全组的 IP 都可能被临时封。
- **信号门槛**：只从 [`config/signals.yaml`](config/signals.yaml) 读，不写死在代码里。规则和理由在 Linear CLO-24，完整的信号和回测 spec 在 [`docs/signal_spec.md`](docs/signal_spec.md)。
- **代码**：正式逻辑写在 `.py` / `.sql`；notebook 只用来探索，提交前清掉输出；测试放在各模块的 `tests/` 下（例：`ingestion/tests/`）。在云控制台手动点过的操作，也要写进脚本或 `docs/setup.md`，保证能从 repo 重跑。
- **数字要能核对**：给出查询结果时，写明行数和一行代表什么；Claude 算出来的数字也要和源数据对账。
- **语言**：Linear 评论和 `docs/` 用中文，关键术语保留英文；代码、commit message、README 用英文。

## 密钥

Canvas 原话：repo、zip、slides、录像里都不能出现 key、密码、token 或连接串。

- 不读 `.env`、`~/.snowflake/`、任何 key 文件。需要配置时只用变量名，变量名见 `.env.example`。
- 不在终端输出、评论、PR、commit 里写密码、token、连接串。
- project ID、bucket 名不是密钥，但也不写进代码：放各自的 `.env`，值在 Linear CLO-27 的评论里。
- 不创建 service account key（JSON 文件），每人用自己的 `gcloud auth application-default login`。

## 文件地图

| 想知道 | 看这里 |
|---|---|
| 什么问题去哪找（总地图） | `docs/CONTEXT.md` |
| 开工、收工、评论模板、Linear 和 GitHub 规则 | `docs/WORKFLOW.md` |
| 每张表的 grain、主键、谁产出、谁在用 | `docs/data_model.md` |
| 每个数据源的来源、大小、坑 | `docs/data_sources.md` |
| 怎么连 GCP、Cloud SQL、Snowflake | `docs/setup.md` |
| 课程要求和 rubric | Linear project 描述的"评分标准"一节（中文整理；Canvas 原文不放进 repo） |
| 信号门槛 | `config/signals.yaml` |
| 信号怎么算、收益怎么算、2×2 怎么比 | `docs/signal_spec.md` |
