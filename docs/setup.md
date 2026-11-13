# 环境设置

这里只写步骤和变量名，不写实际的值和密码。实际值在 Linear CLO-27 的评论里，各自填进 `.env`。

## 1. Repo

- clone 到不在 iCloud 同步的文件夹里（iCloud 会产生冲突副本），比如 `~/code/`。
- `cp .env.example .env`，然后按下面各节填。`.env` 已经在 `.gitignore` 里，不要 commit。
- 以后都在 repo 目录里开 Claude，这样它会自动读到 `CLAUDE.md`。

## 2. GCP（Frank 是 Owner，其他人是 Editor）

```bash
gcloud auth login                         # 用 uchicago 邮箱登录
gcloud auth application-default login     # 给 Python 程序用
gcloud auth application-default set-quota-project <GCP_PROJECT_ID>   # 必跑，原因见下
gcloud storage ls gs://<GCS_BUCKET> --project=<GCP_PROJECT_ID>        # 不报错就说明权限对了
```

- **第三条一定要跑**（Xinran 在 CLO-27 踩到的）。`application-default login` 会把 Python 程序用的 quota project 设成你 gcloud 的默认项目，一般是你自己的作业项目。那个项目如果没开 Cloud Storage API，Python 程序一调用 GCS 就报 403；`gcloud storage ls` 却照样能过，很难看出问题在哪。跑完第三条，quota 就记到团队的 project 上了。

- `.env` 里填 `GCP_PROJECT_ID`、`GCS_BUCKET`、`GCP_REGION`，值见 CLO-27。
- 用 gcloud 时加 `--project=<GCP_PROJECT_ID>`；或者 `gcloud config set project`，但这会改掉你作业用的默认项目。
- 不要创建 service account key（JSON 文件）。

## 3. Cloud SQL

实例在 CLO-45 里建好。规格按 CLO-23 定：MySQL 8.0，`db-custom-2-7680`（2 核 7.5 GB），20 GB，**一直开着**，因为实时 poller 要往里写。12/6 录完像以后再降规格或关掉。

| 项 | 值 |
| -- | -- |
| 实例 | `team6-ops`（区域 `<GCP_REGION>`） |
| 数据库 | `ops` |
| 程序用户 | `app`，密码在 Secret Manager 的 `cloudsql-app-pw` 里 |
| 连接名 | `<GCP_PROJECT_ID>:<GCP_REGION>:team6-ops`，填进 `.env` 的 `CLOUDSQL_INSTANCE` |

**重建或检查**：`bash cloudsql/setup_instance.sh`，需要先设好 `GCP_PROJECT_ID`。脚本可以重跑，已经存在的资源会跳过；`app` 的密码由脚本生成，直接存进 Secret Manager，不会显示出来。

**每个人连一次（完成标准：跑通 `SELECT 1`）**

1. 装 Cloud SQL Auth Proxy v2：<https://cloud.google.com/sql/docs/mysql/sql-proxy#install>
   - Windows 上用 `gcloud components install` 可能失败，可以直接从 GitHub release 下载 `cloud-sql-proxy.x64.exe`。
2. 在一个终端里开 proxy，用的是 `gcloud auth login` 的身份，不需要 key 文件：

   ```bash
   cloud-sql-proxy --gcloud-auth <GCP_PROJECT_ID>:<GCP_REGION>:team6-ops
   ```

3. 在另一个终端里，于 repo 根目录跑下面这条（要先 `pip install pymysql`）：

   ```bash
   python cloudsql/check_connection.py
   ```

   它会在程序内部从 Secret Manager 读 `app` 的密码，不会显示出来，前提是 `.env` 里有 `GCP_PROJECT_ID`。**`.env` 里的 `CLOUDSQL_PASSWORD` 留空**。看到 `SELECT 1 -> 1` 就说明连通了。
   - **不要手动读密码**：`gcloud secrets versions access` 会把密码显示在终端里；如果是 Claude 跑的，密码还会进对话记录。写进 `.env` 也不行。需要密码的程序都应该像 `check_connection.py` 这样自己去 Secret Manager 读。
   - **读密码要有 Secret Accessor 角色**：Editor 没有 `secretmanager.versions.access` 权限，会报 `IAM_PERMISSION_DENIED`。要由 Owner 给每个人加上，命令如下：
     `gcloud secrets add-iam-policy-binding cloudsql-app-pw --member=user:<邮箱> --role=roles/secretmanager.secretAccessor --project=<GCP_PROJECT_ID>`
   - 这个 project 的组织策略只允许建在指定区域的资源，所以 secret 要用 `--replication-policy=user-managed --locations=<GCP_REGION>` 建。默认的 automatic 会被当成 global，直接被拒。`setup_instance.sh` 已经这样处理了。
4. 尽量不要用 MySQL 命令行客户端（`mysql -p`）连。它会让你手动输入密码，你就得先把密码取出来。想直接跑 SQL 的话，用 Python 连，密码也从 Secret Manager 读，可以照着 `check_connection.py` 写。

**开关**（实例平时一直开着；要改先在 CLO-45 或 CLO-23 下面说一声，poller 依赖它）：

```bash
gcloud sql instances patch team6-ops --activation-policy=NEVER  --project=<GCP_PROJECT_ID>   # 停
gcloud sql instances patch team6-ops --activation-policy=ALWAYS --project=<GCP_PROJECT_ID>   # 开
gcloud sql instances list --project=<GCP_PROJECT_ID>                                          # 确认状态，别只看命令有没有报错
```

- 不要在 authorized networks 里加 `0.0.0.0/0`，一律走 Auth Proxy。
- Windows 的 PowerShell 如果提示"running scripts is disabled"，就用 `gcloud.cmd` 代替 `gcloud`。

## 4. Snowflake

等 P1-3（CLO-28）设置好以后补：账号所在的云和区域、每人的用户、`~/.snowflake/connections.toml` 怎么配（代码里只用 `connection_name`）。

## 5. Linear 和 GitHub

- Claude 要能读 Linear（连上 Linear 的 MCP）和 GitHub（`gh auth login`）。
- 第一次在这个 repo 里用 Claude，可以问它"CIK 怎么存？"。它答出"补零到 10 位的字符串"，就说明它读到了 `CLAUDE.md`。

## 6. 每日快照的定时任务（macOS，CLO-36）

`companyfacts.zip` 和 `company_tickers(_exchange).json` 要每天存一份，因为 ticker 文件只有当前的对应关系，不每天存就看不到变化（实测 `company_tickers.json` 四天里就变了）。

只有需要在自己机器上跑这个日常快照的人要装，目前是 Xinran。

```bash
ingestion/launchd/install_daily_snapshot.sh            # 装 / 重装
ingestion/launchd/install_daily_snapshot.sh --status   # 看状态、runs、last exit code
ingestion/launchd/install_daily_snapshot.sh --remove    # 停掉
```

脚本把 `ingestion/launchd/com.team6.sec-daily-snapshot.plist.template` 里的 `__REPO_ROOT__` 换成你这份 checkout 的路径，写到 `~/Library/LaunchAgents/`，再 `launchctl bootstrap` 加载。装完可以立刻冒烟测试一次（同一个 UTC 日期下三个文件都会 skip，不会重复下载）：

```bash
launchctl kickstart gui/$(id -u)/com.team6.sec-daily-snapshot && sleep 5 && tail -5 data/logs/daily_snapshot.log
```

- **每天 19:00 本地时间跑**，不是早上。快照目录按 **UTC 日期**命名（`raw/daily/<YYYY-MM-DD>/`），19:00 CST = 次日 01:00 UTC，所以一天正好一个新目录；定在白天的话，当天那次会和前一晚落进同一个 UTC 日期，被 manifest 整个 skip。
- **用 launchd 不用 cron**：笔记本休眠时错过的触发，launchd 会在唤醒后补跑一次，cron 不会。
- 日志在 `data/logs/daily_snapshot.log`（`data/` 在 `.gitignore` 里）。失败了看这里，`--status` 的 `last exit code` 也会显示。
- **局限**：这是单台笔记本上的定时任务，关机就不跑。真正的自动化是 CLO-38（Docker + Cloud Run Job），这条只是撑到那之前。
