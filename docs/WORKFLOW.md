# 工作流程

这份文件说明 Linear 和 GitHub 怎么配合用。改这份文件要 Frank review。

## 0. 团队

| 人 | Linear（@ 用这个） | GitHub |
|---|---|---|
| Frank Guo（PM；GCP、Snowflake、repo 的管理员） | `frankzguo` | `Frank-357` |
| Jonathan Weng | `zhenyuaw` | `zhenyuaw-mix` |
| Xinran Liu | `xinran6` | `xinranliu1010-ship-it` |
| Tianrun Liao | `liaotianrun` | `tianrunliao` |

要开权限、建会花钱的资源，找 Frank。

## 1. 一周的节奏

- 一个 cycle 是一周（周一到周日）。没做完的 issue，cycle 结束时会自动挪进下一个 cycle。
- 周日：同步会之前出一份进度总结（第 6 节）。会上回顾这周，把下周要做的拉进新 cycle。
- 平时：异步沟通，写在 Linear 评论里。群里定下的事，当天贴回对应的 issue。

## 2. 状态是什么意思

| 状态 | 意思 |
|---|---|
| Backlog | 还没排进哪一周 |
| Todo | 排进了本周的 cycle；没有 assignee 就表示还没人认领 |
| In Progress | 有人在做 |
| In Review | PR 开着，等人 review。review 要求修改时改回 In Progress |
| Done | 下游可以用了。有代码的任务 = PR 已合并 + 完成评论写好；没代码的任务（决定、spike、文档）= 完成评论写好 |
| Canceled | 不做了，评论里写清楚为什么 |

## 3. 一个任务从开始到结束

### 开工

1. `git pull`，拿到最新的代码和规则。
2. 读 issue：描述 + 全部评论 + parent（区域）+ blocked by / related 那几条的完成评论。`get_issue` 不带评论，要另外用 `list_comments` 读。issue 挂着 PR 的，也读 PR 的 review（`gh pr view <编号> --comments`）。
3. 前置任务还没做完（blocked by 的那条不是 Done）：先读那条的最新评论。
   - 评论里已经写明你要的东西能用了（比如"可以开工了"并 @ 了你）：告诉用户，用户确认后开工；再在那条 issue 下提醒上游关掉它，或者去掉这层关系。
   - 没有这样的评论：告诉用户卡在哪、该找谁，不要猜着往下做。
4. 状态改成 In Progress，assignee 设成自己。
5. 开 branch：`clo-<编号>-<英文短描述>`。不用 Linear 自动生成的名字（带中文和全角括号，在终端里不好用）。只要名字里有 `clo-<编号>`，Linear 就能关联上。

### 做的过程中

- 要用别人的结果：在自己的 issue 上加 blocked by 那条 issue。
- 卡住超过一天：加 blocked by，在评论里 @ 那条的 assignee，写清楚卡在哪。
- 发现新任务：新建一条 issue（放在同一个区域下当 sub-issue），不要塞进当前这条。
- 要改大家共用的东西（表结构、ID 格式、门槛）：先在 Linear 评论里 @ 受影响的人，再开 PR。

### 依赖和完成标准

CLO-27 踩过的坑：它的完成标准里有"四个人都能登录"，于是挂在三个上手任务后面关不掉；而 Cloud SQL（CLO-45）又被它挡着。结果 Jonathan 要等自己的上手任务做完，才能开始建 Cloud SQL，可他要的 project 和权限早就有了。

1. **完成标准只写自己能交付的东西。** "大家都能登录""下游跑通了"这类要等别人确认的事，放进各自的上手任务或下游任务。下游能用了，上游就关；剩下的小尾巴另开一条 issue。
2. **blocked by 只连你真正要用的那个产出。** 上游不要反过来被下游的验证任务挡住，不然会出现循环。
3. **交付了就通知。** 上游一交付，就改 Done，并 @ 被它挡着的人。暂时关不掉的，先在评论里写明哪部分已经能用了，并 @ 下游。

### 收工

1. 跑测试。给数字的话，写明行数、一行代表什么、和源数据对上没有。
2. commit：message 开头写 `CLO-<编号>:`，用英文。
3. push branch，开 PR：标题 `CLO-<编号> · <做了什么>`，按 PR 模板填。用 `gh pr create --reviewer <GitHub 用户名>` 点名 reviewer，按第 5 节的规则选人。不点名的话，对方的 Claude 查"等我 review 的 PR"时看不到它。
4. 在 issue 下写完成评论（第 4 节的模板）。
5. 改状态：开了 PR 就改 In Review；PR 合并以后改 Done（Frank 合并的 PR 由他顺手改，见第 5 节"谁来合并"）。
6. @ 会用到结果的人。

## 4. 完成评论模板

下游的人和他们的 Claude 读的就是这条。写清楚比写得长重要。

```
**结果**：一两句话。Spike 就回答 issue 里的问题；Build 就说做了什么、完成标准满足了没有。
**怎么跑**：命令或脚本路径。
**验证**：测试结果、行数、和源数据对账的数字（写明一行代表什么）。
**给下游**：产出在哪（表名 / 文件路径 / GCS 路径）、格式、坑、怎么用。@ 会用到的人。
**PR**：链接（没有代码就写"无"）。
**遗留**：还没解决的问题，或者新开的 issue 编号。
```

CLO-48 的完成评论是个好例子："决定""覆盖率""踩过的坑""已知缺口"都写得很清楚；"P5-2 要沿用的 5 条映射规则"就是"给下游"。

## 5. PR 和 review

- 一个任务一个 PR，尽量小。不直接推 main。
- review 由点名的 reviewer 在自己电脑上做（见下面"本地 review"）。什么时候可以合并（squash）：
  - 第 1 类（共用接口）：Frank approve。
  - 第 2 类（有下游在用）：点名的下游 review 后 approve。他就是用这份产出的人，approve 就等于确认"可以，这就是我要的"。
  - 第 3 类（spike、自己那条链内部、CI）：点名的 reviewer review 后 approve。
- **reviewer 怎么选**：按顺序看，用第一条符合的。
  1. 改了 `CLAUDE.md`、`docs/WORKFLOW.md`、`config/` 或表结构（DDL、`docs/data_model.md`）：点名 `Frank-357`。这些是大家共用的接口。
  2. 产出有别人要用（issue 有 blocks 关系，或者在下表的交接线上）：点名用它的人。他最清楚自己要什么，review 的时候顺便就把交接验证了。
  3. 其他（spike、自己那条链内部的改动、CI）：点名下表里的默认 reviewer。

  | 作者 | 默认 reviewer | 为什么 |
  |---|---|---|
  | Jonathan（`zhenyuaw-mix`） | Tianrun（`tianrunliao`）；`id_map` 相关的找 Xinran（`xinranliu1010-ship-it`） | Form 4 进 Tianrun 的 Snowflake；Xinran 的 Gold join 要用 `id_map` |
  | Xinran（`xinranliu1010-ship-it`） | Tianrun（`tianrunliao`） | 13F、Gold 表、FSN 都进 Tianrun 的 Snowflake |
  | Tianrun（`tianrunliao`） | 数据来自哪条链就找谁：Form 4 找 Jonathan（`zhenyuaw-mix`），13F、FSN 找 Xinran（`xinranliu1010-ship-it`） | 上游确认自己的数据在仓库里没建错 |
  | Frank（`Frank-357`） | Tianrun（`tianrunliao`） | 分析和页面读的是 Tianrun 的 MART 表 |

  【区域】的描述里写着"owner review 这一段的 PR"，那是分工之前写的，以这里为准。
- **为什么这样分**（11/8 定）：大家用 AI 干活，代码写得快，卡在 review 上。之前大部分 PR 都点名 Frank，PR #3、#5、#6、#7 等了 1–3 天才合并，下游也跟着等。现在 Frank 只看共用接口的改动，其他的由用这份产出的人看。
- **本地 review**（11/9 定）：reviewer 用自己的 Claude，在自己电脑上 review。
  - **怎么做**：在 repo 里打开 Claude，输入 `/review-pr <编号>`（`.claude/commands/review-pr.md`）。它先逐条核对上一轮 review 要改的地方，在临时目录里跑 `python -m pytest`，按本节最后一条的检查项看，分出"必须改"和"建议"，写到 `文件:行号`。结果先给你看，你同意了，它才用你的 GitHub 账号发到 PR 上。
  - **你自己要确认的**：交接对不对，也就是表名、列名、格式、行数是不是你要的。这一条只有用这份产出的人说得准。
  - **结论怎么发**：没有"必须改"就 approve；有就 request changes，再按下面"review 要求修改时"做。第 1 类 PR 只有 Frank 能 approve，别人看了只发 comment。作者不能 approve 自己的 PR，只能发 comment；所以 Frank 自己开的第 1 类 PR，他本地 review 完发一条 comment 记结论，再合并。
  - **云端的结果**：要连 GCP、Snowflake、Cloud SQL 才能验证的，作者在 PR 描述的"怎么验证"里写清楚自己怎么验的；reviewer 有权限的话可以自己再查一次。
  - **额度**：用的是 reviewer 自己的 Claude 额度。
- **GitHub 上的 Claude 自动 review（暂停）**：`.github/workflows/claude-review.yml` 还在，11/9 改成了"PR 加上 `claude-review` label 才跑"，但这个 workflow 现在是关着的，加 label 也不会跑。它用的是 Frank 的额度（repo secret `CLAUDE_CODE_OAUTH_TOKEN`），要不要重新打开由 Frank 定：先建 `claude-review` label，再 `gh workflow enable claude-review.yml`。
  - **同步到 Linear**（重新打开以后才会跑）：bot 的 review 发出后，单独的 `sync-linear` job 会把整段 review 贴到 PR 对应的 Linear issue（从 PR 标题或 branch 名里找 `CLO-<编号>`，所以这两处至少要有一处带编号）；request changes 时把 issue 改回 In Progress。评论开头写明"由 GitHub Actions 自动同步"。要先建 repo secret `LINEAR_API_KEY`（Frank 的 Linear 个人 API key，所以评论显示成 Frank 发的）；没有这个 secret，这一步自动跳过。
- **谁来合并**（11/9 Frank 定）：
  - **Frank approve 的 PR**：由 Frank 直接 squash 合并、删 branch，再到对应的 Linear issue 下 @ 作者说一声。完成评论已经写好的，Frank 顺手标 Done；还没写的，作者补上完成评论再标 Done。
  - **别人 approve 的 PR**：作者自己 squash 合并、删 branch，再标 Done。
  - **approve 以后不要再往这个 branch 推**。还想改的，包括 review 里不挡合并的建议，等合并后另开一个小 PR。Frank 合并前会核对 PR 的 head 还是不是他 approve 的那个 commit；不是的话，他先看完新改动再合。
  - 合并以后，自己本地的 branch 直接删掉（`git branch -D <branch>`）。
  - 为什么：approve 到合并之间常常隔好几个小时，Linear 上挂着一堆 In Review，下游也看不清哪些能用了。Frank 是 repo 管理员，review 完直接合并最快。
- **review 要求修改时**：reviewer 在 PR 上写清楚要改什么（写到 `文件:行号`），再在 Linear 对应的 issue 下留一句话 + 链接，@ 作者；issue 改回 In Progress。这样作者的 Claude 下次查"还有什么要做"，在 Linear 和 PR 两边都能看到。作者改完以后，用 `gh pr edit <编号> --add-reviewer <reviewer>` 重新请 review（review 交过一次以后，请求就消失了，不重新请，对方查不到），并在 Linear issue 下说一声。
- review 时看：完成标准满足了吗；测试过了吗；有没有密钥和数据文件；约定（ID 格式、命名、单位）对不对；数字核对了没有。

## 6. 周日总结

由 Frank 的 Claude 在周日同步会前生成，发成 Linear project 的 status update。大家的 Claude 开工时先读最新这一份，就知道全局。

生成方法：

1. 读当前 cycle 的全部 issue（状态、assignee、评论）、这周新增的评论，以及 project 的 milestones。
2. 按下面的格式写：

```
**本周（Cycle N，MM/DD–MM/DD）**：完成 X / Y 个。
**每个人**：做完了什么 / 在做什么 / 卡在哪（附 issue 编号）
**卡住的**：哪条 issue、在等谁、建议怎么解
**下周建议拉进 cycle 的**：issue 列表
**离下一个 🚩 截止**：日期、还差什么
**要定的事**：需要开会决定的问题
```

## 7. 什么放哪里

| 东西 | 放哪 |
|---|---|
| 代码、SQL、配置、文档 | GitHub（这个 repo） |
| 任务、进度、结论、决定、卡点 | Linear |
| 数据 | GCS（不进 GitHub） |
| 密码、key、连接串 | 只放在自己电脑的 `.env` 或系统钥匙串 |
| 群里定的事 | 当天贴回对应的 Linear issue |

## 8. 规则改了，大家怎么拿到

**问题**：规则（`CLAUDE.md`、`docs/`、`config/`）由 Frank 改，推到 main。可是：

- 大家大部分时间在自己的 branch 上，`git pull` 拉的是那个 branch，main 上的新规则过不来；
- Claude 在对话一开始就读了 `CLAUDE.md`，中途就算拉到了新版本，这次对话也不会自动重读。

结果是 Frank 改了规则，每个人的 Claude 还在按旧规则办事，只能靠群里一个个通知"去 pull 一下"。

**做法**：repo 里的 `.claude/settings.json` 配了一个 SessionStart hook。每次打开 Claude，它会自动跑 `.claude/hooks/check-rules.sh`：

1. `git fetch` 一下 main，只看，不改你的文件；
2. 比较 main 上的规则文件和你本地的版本；
3. 有变化，就把改了哪些文件、对应的 commit message 告诉 Claude，让它这次对话按新版本办事，再问你要不要 merge 或 pull。

**你要做的**：

- 第一次在 repo 里打开 Claude 时，它会问你要不要信任这个项目的设置（里面有这个 hook），选信任。
- 看到 Claude 说"规则有更新"，按它的提示 merge main（在自己 branch 上）或 pull（在 main 上）。

**改规则的人要做的**：commit message 写清楚改了什么、为什么。hook 会把它原样转给每个人的 Claude，这就是通知。
