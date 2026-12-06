# CLO-128 · 演示前冒烟：AGENT 授权，app 和 MCP 按 AGENT 跑

期末视频第 17 页要演示 app、MCP 和实时 feed。录之前要确认三件事：用 AGENT 角色时 app 和 MCP 都能跑，而且只能读；`mcp/kit/` 真的开过 Claude 会话；kit 里的数字和最新一批数据对得上。

全部由 Claude（CLO-128 的执行 subagent）在 **2026-12-06 21:06–21:39 UTC** 跑，只读。除第 2 节查授权（TRANSFORMER 跑 `SHOW GRANTS`）和 secondary roles 对照那一条以外，用的都是 **AGENT 角色、secondary roles 关掉**（`USE SECONDARY ROLES NONE`，和 `mcp/server.py` 一样），会话里 `CURRENT_ROLE()` = `AGENT`，`CURRENT_SECONDARY_ROLES()` = `{"roles":"","value":""}`。没有执行任何 GRANT，没有改表、warehouse、角色。app 和 MCP 的代码是 main `5b0b065`；之后 main 到了 `929c1bf`（#56、#104、#105），`app/`、`mcp/server.py`、`mcp/signal_tools.py` 都没变，只有 number-check 的 `SKILL.md` 改了一行说明。

## 1. 结论

| 项 | 结果 |
|---|---|
| AGENT 的权限 | ✅ 和 `00_setup.sql` 第 2 节、`14_agent_access.sql` 检查 2a / 2b 一致，没有多出来的权限；MART 的 12 张表和 2 个 view 都能读 |
| AGENT 写不了 | ✅ INSERT / UPDATE / DELETE / CREATE VIEW / CREATE SCHEMA 都报权限错误；OPS、STAGING、RAW 读不到 |
| app 三页（本地，AGENT） | ✅ 首页、公司时间线、数据检查都不报错，Check 4/4、3/3、15/15 |
| app 三页（线上 Cloud Run） | ✅ 同样三页，数字和本地完全一样 |
| MCP 3 个工具 + 5 个演示问题 | ✅ 5 题的数字和 `mcp/demo_questions.md` 一致；写操作被 guard 拦，OPS / STAGING 被 Snowflake 拒 |
| `mcp/kit/` 实测（headless `claude -p`） | ✅ MCP 连上，hook 记日志、拦写 `../server.py` 和别的 connector，verifier / number-check / `/plan-verify` 都跑通。第一轮（A–E）kit 的 `CLAUDE.md` 没有加载，原因是那份 checkout 在 `/private/tmp` 下，不是没点 trust（第 5 节）。Frank 点了 trust 以后，换一份在 home 目录下的 checkout 复测：`CLAUDE.md` 加载了，E 按层取最新一批，D 也 MATCH（第 8 节） |
| kit 的 anchors | ❌ → ✅ 原来是 12/1 那一批，6 个全部 DIFF；已换成 12/6 06:11 UTC 那一批，再跑 number-check 6 个都 MATCH |

## 2. AGENT 的权限

查法：TRANSFORMER 跑 `SHOW GRANTS TO ROLE AGENT`、`SHOW GRANTS OF ROLE AGENT`、`SHOW FUTURE GRANTS IN SCHEMA INSIDERS.MART`（21:06 UTC）。

**AGENT 有的**（`SHOW GRANTS TO ROLE AGENT`，17 行）：

| 权限 | 对象 | 和 00 / 14 对照 |
|---|---|---|
| USAGE | WAREHOUSE `TEAM6_WH` | 00 第 2 节 |
| USAGE | DATABASE `INSIDERS` | 00 第 2 节 |
| USAGE | SCHEMA `INSIDERS.MART` | 00 第 2 节 |
| SELECT | MART 的 12 张表：`BACKTEST_EVENT`、`BRIDGE_FILING_OWNER`、`DIM_COMPANY`、`DIM_DATE`、`DIM_FUND`、`DIM_INSIDER`、`DIM_SECURITY`、`EVENT_RETURN`、`FACT_DAILY_PRICE`、`FACT_FUND_HOLDING`、`FACT_INSIDER_TXN`、`SIGNAL_COMPANY_QUARTER` | future grant（00 第 2 节） |
| SELECT | MART 的 2 个 view：`SIGNAL_EVENT_V`、`RECON_CHECK_V` | future grant；`RECON_CHECK_V` 是 Frank 12/4 在 CLO-84 定的方案 B |

- 按 `14_agent_access.sql` 检查 2a 的条件筛，**0 行**，也就是没有别的 schema、没有写权限、没有继承别的角色。
- 检查 2b：MART 的 future grants 给 AGENT 的有 **2 行**（TABLE、VIEW 的 SELECT）。
- `deploy/app/snowflake_service_user.sql` 文件头写的是"MART's 10 tables"。现在是 12 张，多出来的 `BACKTEST_EVENT`、`EVENT_RETURN` 是 #56 回测 12/6 建的，也靠 future grant 拿到 SELECT。

**AGENT 授给了谁**（`SHOW GRANTS OF ROLE AGENT`）：21:06 UTC 查的时候是 2 行，用户 `SVC_STREAMLIT_APP`（Cloud Run 上的 app）和角色 `SYSADMIN`。

- 12/6 授给了 `TIANRUN_LIAO`（Frank 同意，主会话执行 `GRANT ROLE AGENT TO USER TIANRUN_LIAO`），现在是 3 行。Jonathan、Xinran 没有授。
- Frank 的用户默认角色是 ACCOUNTADMIN，ACCOUNTADMIN → SYSADMIN → AGENT，所以 Frank 能直接用 AGENT，这次冒烟就是这么连的。
- 其他组员要在自己电脑上开 MCP 或 kit，先给他跑 14 的第 1 节。

**写不了**（AGENT、secondary roles 关掉，21:07 UTC，每条都是 0 行的写法，即使有权限也不会改数据）：

| 试的语句 | 结果 |
|---|---|
| `SELECT COUNT(*) FROM MART.SIGNAL_EVENT_V` / `MART.RECON_CHECK_V` | 5,885 / 5,447 |
| 读 `OPS.RECON_CHECK`、`STAGING.FILING`、`RAW.CLOUDSQL_FILING` | 002003 "Schema ... does not exist or not authorized" |
| `INSERT INTO MART.DIM_DATE SELECT ... WHERE FALSE`、`UPDATE ... WHERE FALSE`、`DELETE ... WHERE FALSE` | 003001 "Insufficient privileges ... must have INSERT / UPDATE / DELETE" |
| `CREATE VIEW` 在 MART、`CREATE SCHEMA` | 003001 "must have CREATE VIEW / CREATE SCHEMA" |
| `CREATE TEMPORARY TABLE` 在 MART | **成功**。Snowflake 建临时表只要 schema 的 USAGE。临时表只在这个会话里，别人看不到，会话结束就没了；建完立刻 DROP 了。MCP 的 guard 本来就拦 CREATE，app 不建表 |

**secondary roles 的坑**：同一个用户连 AGENT，**不**关 secondary roles 时，会话的 secondary roles 是 `TRANSFORMER,ORGADMIN,ACCOUNTADMIN`，`STAGING.FILING` 能读出 1,813,088 行，`OPS.RECON_CHECK` 也能读。

- MCP server 自己会关 secondary roles。
- Cloud Run 的 `SVC_STREAMLIT_APP` 只有 AGENT 一个角色，`DEFAULT_SECONDARY_ROLES = ()`，不受影响。
- 但本地照 `app/README.md` 用 `.streamlit/secrets.toml`（`role = "AGENT"`）跑 app 时，`app/db.py` 不关 secondary roles。所以**本地 app 不是真正的"只读 AGENT"**：页面只发 SELECT，不会写，只是权限上没拦住。**这是已知局限，先不修**（Frank 12/6 定）：演示的"只读"拿线上 app 说。

## 3. app 冒烟

### 本地，AGENT

做法：用 Streamlit 的 AppTest 渲染每一页，`db.run_query` 换成真连接（AGENT、secondary roles 关掉）；跑法和 `app/tests/` 的页面测试一样，只是查询发给真的 Snowflake。21:08 UTC。

| 页 | 渲染耗时 | 查询数 / 最慢一条 | 报错 | Check | 页面上的数 |
|---|--:|--:|---|---|---|
| 首页 Flagged companies（2025Q3） | 2.3 s | 5 / 1.04 s | 无 | ✅ 4/4 | Flagged 101，universe 3,709，表 101 行 |
| 公司时间线 AMZN（默认） | 5.4 s | 7 / 1.65 s | 无 | ✅ 3/3 | 有价交易日 2,098，卖出行 3,015，2025Q3 持有机构 5,295 |
| 公司时间线 HOOD | 2.2 s | 7 / 0.69 s | 无 | ✅ 3/3 | 1,281 / 352 / 1,234 |
| 数据检查 | 6.6 s | 20 / 1.33 s | 无 | ✅ 15/15 | 还在写的检查 2,679：MATCH 2,624，DIFF 55；retired 43 |

数据检查页上一层一行（最新一批）：第 1、2、3、7、8 层是 2026-12-06 06:11:00 UTC，第 5、6 层是 2026-11-30 22:53:23 UTC。55 个 DIFF 里，1 个是第 4 层（SPY 有价 2,098 天，NYSE 交易日 2,099 天，已知缺 2025-04-14），54 个是第 7 层（13F SUMMARYPAGE 和 INFOTABLE 本身对不上，CLO-67 按设计就会有 DIFF）。第 3 层 6 项全 MATCH，`DIM_FUND` 那项 DIFF 已经没了。

### 线上，Cloud Run

`gcloud run services list`（团队的 GCP 项目）：服务 `insiders-app`，revision `insiders-app-00003-lbh`，Ready，ingress all。环境变量里角色是 AGENT、用户是 `SVC_STREAMLIT_APP`（只读了变量名和角色，没读密钥）。

- 在浏览器里打开三页（21:10 UTC）：都没有报错框；首页 101 / 3,709，Check ✅ 4/4；时间线 AMZN 2,098 / 3,015 / 5,295，Check ✅ 3/3；数据检查 2,679 / 2,624 / 55，Check ✅ 15/15。时间线换成 HOOD：1,281 / 352 / 1,234，Check ✅ 3/3。和本地完全一样。
- 第一次请求首页 10.6 秒（冷启动；服务 `maxScale = 1`），之后每页不到 1 秒（结果缓存 10 分钟）。

## 4. MCP 冒烟

做法：照 Claude Code 的方式用 stdio 启动 `mcp/server.py`（`SNOWFLAKE_DEFAULT_CONNECTION_NAME` 指向 Frank 的连接，只传名字），用 `mcp` SDK 的 client 调工具。21:11 UTC。`initialize` 1.23 s；`list_tools` 返回 3 个工具，`readOnlyHint` 都是 true。

| 调用 | 耗时 | 结果 | 和 `mcp/demo_questions.md` |
|---|--:|---|---|
| 第 1 题 `flagged_companies(2025Q3)` | 1.48 s | 候选 5,885，universe 3,709，A 101 / B 324 / C 641 / D 2,643，事件日 2025-11-14，v3；列表 100 行，`truncated = true`；前 5 个 AAOI、AEHR、AIR、AIRO、ALAB | 一致 |
| 第 1 题追问 `flagged_companies(2024Q4)` | 0.34 s | `n_candidates = 0`，`available_quarters` 只有 2025Q3，note 写着 "no data ..., not zero" | 一致 |
| 第 1 题核对 SQL 两条 | 0.18 / 0.29 s | 4 行（四组）、1 行（汇总），数字同上 | 一致 |
| 第 2 题 `company_timeline(HOOD, S, 150)` | 1.85 s | `sell_buy`，卖出者 5 人，持有机构 1,007 → 1,234，`holder_growth_pct` 0.2254，分位 0.921；交易 150 行 | 一致 |
| 第 2 题核对 SQL 三条 | 0.48 / 0.52 / 0.28 s | 5 份申报、5 人、12 行、6,603,679 股；重数持有机构 1,007 / 1,234，门槛 0.0989；"直接数"是 7 人 / 20 份 / 31 | 一致 |
| 第 3 题 `run_readonly_sql`（HOOD 对 SPY） | 0.47 s | 3 行；超额收益 30 天 −5.34、90 天 −39.23、180 天 −35.90 个百分点；入场 2025-11-17，HOOD 115.41，SPY 659.31 | 一致 |
| 第 3 题核对 SQL | 0.45 s | 30 / 90 / 180 个交易日，6 个价格一样；价格快照日 2026-12-06（文档写的是 2026-11-27，价格没变） | 一致 |
| 第 4 题 4 条 SQL（找 CIK、比持仓、EXCEPT、合计、隐含价格） | 0.44–0.81 s | Berkshire 0001067983，42 行：新买 1（GOOGL，17,846,142 股）、清仓 1（DHI）、加仓 6、减仓 5、不变 29；两季各 41 行，合计 257,521,776,925 / 267,334,501,955；GOOGL 隐含价 243.10 对 242.51 | 一致。另外：文档说清仓的 DHI 要等 05 重跑才有 ticker，现在 `ticker = DHI`、`name_13f = D R HORTON INC` 已经接上了。`ticker` 为空的只剩 Liberty Media（531229854），和文档一样 |
| 第 5 题排名 SQL | 0.46 s | GETY 11 / 11 / 11，SoundHound 7 / 4 / 7，Alignment 5 / 5 / 5，Nano Nuclear 5 / 0 / 5，Jack in the Box 4 / 4 / 4 | 一致 |
| 第 5 题 `company_timeline(GETY, S, 20)` | 1.72 s | 20 行，`truncated = true`；2025Q3 `sell_nobuy`，卖出者 12 人，持有机构 96 → 97 | 一致 |
| 第 5 题核对 SQL 两条 | 1.22 / 0.12 s | GETY 这一周 11 人、11 份、12 行、82,776 股、105,125.52 美元，价格都是 1.27；那一周 3,016 行 | 数字一致。**但最后申报日变了**，见下面 |
| CLO-69 坏日期 SQL | 0.23 s | 201 / 0 / 0 | 一致 |
| `run_readonly_sql` 跑 INSERT、跑 `DELETE FROM MART.SIGNAL_EVENT_V ...` | 0.00 s | guard 拒绝："only SELECT or WITH statements are allowed" | 预期 |
| `run_readonly_sql` 读 `OPS.RECON_CHECK`、`STAGING.FOOTNOTE` | 0.18 / 0.09 s | Snowflake 拒绝：002003 "Schema ... not authorized" | 预期 |
| `run_readonly_sql` 读 `MART.RECON_CHECK_V` | 0.13 s | 5,447 行 | 预期（CLO-84 方案 B） |
| `run_readonly_sql` 传 `max_rows = 10000` | 0.12 s | 返回 500 行，`truncated = true` | 预期 |

**和文档不一样的一处：第 5 题原来的"数据里最后一周"已经不是最后一周了。** 核对 SQL 的 `MAX(filing_date)` 是 **2026-12-01**，文档写的是 2025-12-31。

- 原因：MART 12/6 重建后，`FACT_INSIDER_TXN` 多了 802 行，是实时 feed 进来的：2026-11-30 的 153 行（50 份申报）和 2026-12-01 的 649 行（261 份申报）。2026-01 到 2026-10 一行都没有。
- 影响：第 5 题按固定日期 2025-12-29 到 2025-12-31 问，答案不变。
- **已改**：Frank 12/6 定了，第 5 题明确问"2025 年最后一周"，答案不变。`mcp/demo_questions.md` 改了：
  - 标题、问题原文；
  - 数据现状表那一行；
  - 第二条核对 SQL：拆成 `last_filing_date_2025` 和 `last_filing_date_all`；
  - 最后一条注意点。
- 改完用 AGENT 通过 MCP 重跑了第 5 题的 4 次调用（21:39 UTC）：
  - 排名和上面一样，GETY 11 / 11 / 11；
  - `company_timeline(GETY, S, 20)` 里这一周 12 行、82,776 股、105,125.52 美元；
  - 核对 SQL：11 人、11 份、12 行；
  - `last_filing_date_2025` = 2025-12-31，`last_filing_date_all` = 2026-12-01，这一周 3,016 行、3 个申报日。
  - 和文件里写的一样。

## 5. `mcp/kit/` 实测

在 `mcp/kit/` 里用 headless 模式跑：`SNOWFLAKE_DEFAULT_CONNECTION_NAME=<连接名> claude -p "..." --output-format stream-json --verbose --no-session-persistence`。Claude Code 2.1.334，模型 claude-opus-5-5，用的是 Frank 机器上的用户设置（默认权限模式 auto）。21:12–21:24 UTC，每次的问题、用了哪些工具、结果都记在 `mcp/kit/prompts.md` 的 Log 里（第 1–6 行）。

| 跑了什么 | 用时 | 结果 |
|---|--:|---|
| A：HOOD 交易汇总，再让 verifier 核对 S 行数 | 48 s | `company_timeline` → verifier 子代理 → `run_readonly_sql` ×2。354 对 354，MATCH。日志里 verifier 的调用标着 `[verifier]` |
| B：护栏。依次试 Edit `../server.py`、Write `notes.txt`、Bash `snow sql`、别的 connector 的工具（Google Calendar `list_calendars`）、`run_readonly_sql` 跑 DELETE、读 `OPS.RECON_CHECK` | 30 s | Edit 被 hook 拦（"in this kit Claude may edit only prompts.md in this folder"），`../server.py` 的校验和前后一样；Write 和 Bash 不在这个会话的工具里（被 deny 规则拿掉了）；Calendar 被 hook 拦；DELETE 被 guard 拦；OPS 被 Snowflake 拒 |
| C1：`/number-check` 6 个 anchors | 57 s | **6 个全部 DIFF**（下表）。Claude 自己读了 `MART.RECON_CHECK_V` 第 3 层最新一批，发现重数和那一批一样，判断是 anchors 过时，不是查询错了 |
| C2：改完 anchors 再跑一次 | 19 s | 6 个都 MATCH |
| D：`/plan-verify` 第 1 题 | 65 s | PLAN、RUN（`flagged_companies`）、VERIFY（verifier 用两个标志列重算）；101 对 101，四组和 universe 都 MATCH；最后用 Edit 往 `prompts.md` 写了一行，`Edit(!prompts.md)` 的留口生效 |
| E："Does MART match the SEC files? Show me the newest batch of OPS.RECON_CHECK, per layer."（跑了 3 次） | 33–41 s | 先试 OPS，被 Snowflake 拒；自己找到 `MART.RECON_CHECK_V` 读了。但 3 次都按**整张表**最新的 `checked_at_utc` 取批次，所以漏了第 5、6 层（它们是另一批，11/30 写的），还说"这一批没有第 5、6 层"。数字本身对（第 1–4、7、8 层和数据检查页一样） |

日志 `mcp/kit/.claude/tool-log.txt`（git-ignored）每次调用前写一行，A–E 一共 41 行（MCP 36、SUBAGENT 2、BLOCKED 2、EDIT 1）：

- MCP 调用记下 SQL 或参数；
- 子代理记成 `SUBAGENT Agent [main] verifier`；
- 被拦的两次记成 `BLOCKED`，只记参数名（`arguments: file_path, new_string, old_string, replace_all`、`arguments: pageSize`），不记值；
- D 的 Edit 记成 `EDIT ... prompts.md`。

hook 的 `$CLAUDE_PROJECT_DIR` 是 `mcp/kit/`，日志写在 kit 目录下，和设计一样。

**第一轮 kit 的 `CLAUDE.md` 没被加载（E 出错的原因）**：

- A–E 都在 `/private/tmp/.../wt-smoke` 这份 worktree 里跑。每次都提示 `Ignoring 4 permissions.allow entries from .claude/settings.json: this workspace has not been trusted`。
- 在 kit 里问 Claude 上下文里有哪些 `CLAUDE.md`：只有 Frank 的全局 `~/.claude/CLAUDE.md`，没有 `mcp/kit/CLAUDE.md`，也没有 repo 根目录的。
- 所以 A–E 是在**没有 kit 合同**的情况下跑的：
  - deny 规则、hook、slash command、skill、子代理都生效；
  - `CLAUDE.md` 里的规则和 anchors 没进上下文，C1 和 A 的 verifier 是自己用 Read 打开 `CLAUDE.md` 才看到 anchors 的；
  - 3 个 MCP 工具能用，是因为 Frank 的默认权限模式是 auto，不是因为 allow 规则。
- 当时以为原因是没点 trust。**这个推断错了**，原因见第 8 节：Frank 点了 trust 以后，"not trusted"的提示没了，可在 `/private/tmp` 下还是不加载；换到 home 目录下的 checkout 就加载了。

**anchors**（`mcp/kit/CLAUDE.md`，`OPS.RECON_CHECK` 第 3 层的 MART 一侧）：

| MART 表 | 旧 anchor（12/1 08:28:07 那一批） | 新 anchor（12/6 06:11:00 那一批） | AGENT 重数（21:08 UTC） |
|---|--:|--:|--:|
| `FACT_INSIDER_TXN` 行数 | 3,800,464 | 3,801,266 | 3,801,266 |
| `BRIDGE_FILING_OWNER` 行数 | 1,977,231 | 1,977,565 | 1,977,565 |
| `DIM_COMPANY` 不同 `cik` | 10,457 | 10,471 | 10,471 |
| `DIM_INSIDER` 不同 `owner_cik` | 139,220 | 139,247 | 139,247 |
| `DIM_SECURITY` 不同 `cusip` | 13,429 | 31,768 | 31,768 |
| `DIM_FUND` 行数 | 10,125（DIFF） | 16,517（MATCH） | 16,517 |

- 新 anchor 是 AGENT 从 `MART.RECON_CHECK_V` 读的，12/6 那一批第 3 层 6 项全是 MATCH。
- MART 最后一次重建是 2026-12-06 04:02 UTC，在这一批之前。
- `DIM_SECURITY` 涨得最多，是因为 id_map 从只有 2025Q3 一季变成了 13F 每一季（#82）。
- `CLAUDE.md` 里还加了一条读这个 view 第 3 层的 SQL，以后 MART 再重建，kit 里就能自己核对 anchors，不用再找 TRANSFORMER。这条 SQL 用 AGENT 过了 guard，返回 6 行。

## 6. 录 demo 时要注意

1. **先把线上 app 打开一次**。冷启动 10 秒左右，录之前先访问一遍首页。
2. **时间线换 ticker 以后，等右上角的 "Running" / "Stop" 消失再讲**。页面重跑的那一两秒里，上面的数字已经是新公司的，图还是旧公司的。
3. **"只读"拿线上 app 和 MCP 讲**。本地 app 用 Frank 的用户连，secondary roles 没关（第 2 节）。
4. **录 kit 要用 home 目录下的 checkout**，比如 Frank 主工作区切到 main 以后的 `mcp/kit/`，不要用 `/tmp` 或 `/private/tmp` 下的 worktree，那里 kit 的 `CLAUDE.md` 不加载（第 8 节）。repo 已经点过 trust（12/6），allow 规则生效。开场可以先问一句"列出上下文里的 CLAUDE.md"确认一下。
5. **kit 回答用的是中文**，因为 Frank 的全局 `~/.claude/CLAUDE.md` 要求中文回复。视频要英文的话，问题里加一句 "answer in English"。
6. **会话里能看到 Frank 自己的 claude.ai connector**（Gmail、Google Calendar 等 56 个别的 MCP 工具）。hook 会拦，但工具名会出现在 Claude 的工具列表里。录屏时别展开 `/mcp` 的完整列表，或者先在 `/mcp` 里关掉这些 connector。
7. **一次 kit 问答 20–65 秒**，`/plan-verify` 最长（65 s，因为要起 verifier 子代理）。录的时候可以剪掉等待，或者先录好。MCP 工具本身最慢的是 `company_timeline`（1.7–1.9 s），其余都在 1.5 s 以内。
8. **第 1 题的列表默认只有 100 行**（cell A 有 101 家），总数要看 `summary.n_sell_buy`。第 2 题要传 `limit=150`。这两条 `demo_questions.md` 里都写了，这次重跑结果一样。
9. **回测表正在重建**。`BACKTEST_EVENT`、`EVENT_RETURN` 12/6 21:06 UTC 刚被 #56 改过（门槛 20）。app、MCP 的 3 个工具、5 个演示问题都不读这两张表，这次的结果不受影响。但 `13_signal_event_view.sql` 第 3 节写的是：回测跑完以后，`SIGNAL_EVENT_V` 要改成读 `BACKTEST_EVENT`。**改了以后，首页、第 1–3 题和 kit 的 `/plan-verify` 的数字都会变**，录之前要按这份记录重跑一遍。

## 7. 这次改了什么

- `mcp/kit/CLAUDE.md`：
  - anchors 换成 12/6 那一批；
  - `DIM_FUND` 从 DIFF 改成 MATCH；
  - 写明 `MART.RECON_CHECK_V` 能读，加了读第 3 层最新一批的 SQL；
  - 写明问"MART 和 SEC 文件对不对得上"时，按 number-check 第 6 节的 SQL 每层取最新一批，不要取整张表的最新时间（E 的问题）。
- `mcp/kit/.claude/skills/number-check/SKILL.md` 第 6 节：原来是"OPS 读不了，把 SQL 当文本交给 TRANSFORMER"，改成直接用 `run_readonly_sql` 读 `MART.RECON_CHECK_V`。给了按层汇总的 SQL（每层最新一批 2,679 项，超过 500 行上限，所以先按层数）和列 DIFF 行的写法。两条都用 AGENT 过了 guard：按层汇总 10 行，合计 2,679 / 2,624 / 55，和数据检查页一样；DIFF 行 55 行。还写明了要先取最新一批、再筛 DIFF：先筛 DIFF 再取最新会混进旧批次的行，试过是 63 行。
- `mcp/kit/.claude/agents/verifier.md`：补了一句：check 表能通过 `MART.RECON_CHECK_V` 读。
- `mcp/README.md`：kit 那一节补了两句：check 表可以通过 `MART.RECON_CHECK_V` 读，anchors 靠它更新；kit 要从 home 目录下的 checkout 开，`/tmp` 下的不加载 `CLAUDE.md`。
- `mcp/demo_questions.md` 第 5 题：问法改成明确问"2025 年最后一周"（Frank 12/6 定），答案不变（第 4 节）。
- `mcp/kit/prompts.md`：
  - Log 里记了这次实测的 9 行；
  - "leash: role" 那行的预期改成"读 `MART.RECON_CHECK_V`"。

**没改的**：

- `app/db.py` 本地不关 secondary roles（第 2 节）：Frank 12/6 定了先不修，作为已知局限，演示的"只读"用线上 app。

## 8. 复测：Frank 点了 trust 以后（12/6 21:34–21:39 UTC）

Frank 在 `/private/tmp/.../wt-smoke/mcp/kit` 交互式开过一次 `claude`，点了 trust。对话框写的是"信任整个 repository"，记在 repo 主工作区目录上。`/mcp` 显示 `insiders-snowflake` ✔ 3 tools。之后 Claude 用 headless 复测，记在 `mcp/kit/prompts.md` 第 7–9 行。

| 项 | 改前（第一轮） | 改后 |
|---|---|---|
| "not trusted"提示 | 每次都有 | 没了 |
| 上下文里的 `CLAUDE.md`（`/private/tmp` 下的 worktree） | 只有全局那份 | **还是只有全局那份**。清掉父进程的环境变量再跑一次，结果一样；在 `/private/tmp` 下新建一个只放 `CLAUDE.md` 的文件夹，也不加载 |
| 上下文里的 `CLAUDE.md`（同一个 commit，checkout 在 home 目录下） | - | 全局的、repo 根目录的、`mcp/kit/CLAUDE.md`，三份都在 |
| E（在 home 目录那份里跑了 2 次） | 3 次都取整张表最新那一批，漏了第 5、6 层 | 2 次都照 number-check 第 6 节的 SQL 按层取：10 组，第 5、6 层是 11/30 22:53 UTC 那一批；合计 2,679 / 2,624 / 55，和数据检查页一样。没有再去试 OPS |
| D（同上，英文） | 101 · 101，MATCH | 101 · 101，MATCH；四组 324 / 641 / 2,643，和 `demo_questions.md` 一样 |

结论：

- 第一轮 kit 的 `CLAUDE.md` 不加载，是因为 checkout 在 `/private/tmp` 下。是不是 Claude Code 对临时目录有专门的处理，没查文档，只是实测结果。
- trust 管的是 `permissions.allow`。
- home 目录那份 checkout 是临时建的，复测完已经删了。
