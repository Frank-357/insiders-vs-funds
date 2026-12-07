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

## 4. 从头跑一遍（CLO-91）

和 README 的 "How to run" 是同一套步骤，这里写给组里的人看，多写了每一步要什么权限、去哪看结果。命令都在 repo 根目录跑。每个文件完整的参数（全部历史用的 `-D` 值、用哪个角色）写在那个文件的开头。

### 4.1 本机，不连云

```bash
make install   # 建 .venv，装 requirements.txt 和 CI 用的 ruff==0.16.3
make test      # 和 CI 一样：ruff、pytest、cloudsql/setup_instance.sh 的离线测试
```

`make test` 不需要任何账号。过不了就先别往下走。

### 4.2 Snowflake 连接

- 账号在 AWS us-east-2（CLO-65），GCS 和 Cloud SQL 在 GCP，所以加载是跨云的。
- 每人一个用户，用 key pair 登录：生成 key、把公钥交给管理员设上、在 `~/.snowflake/connections.toml` 里写一个条目，步骤见 README 的 "Snowflake key pair"。账号标识、用户名、私钥路径只写在 `connections.toml` 里，不进 repo。
- 把这个条目的名字填进 `.env` 的 `SNOWFLAKE_DEFAULT_CONNECTION_NAME`（只是名字）。snow CLI、`mcp/server.py`、`scripts/run_snowflake.sh` 都读这个变量。
- 检查：`snow connection test -c <connection_name>`。
- 注意：`ingestion/sync/cloudsql_to_snowflake.py` 读的是 `--connection` 参数或 `SNOWFLAKE_CONNECTION_NAME`（少了 `DEFAULT_`），跑同步时用 `--connection` 传。

### 4.3 跑 Snowflake 的文件：`scripts/run_snowflake.sh`

```bash
scripts/run_snowflake.sh <文件> [-D "KEY=VALUE" ...]
scripts/run_snowflake.sh --dry-run snowflake/15_data_tests.sql   # 只打印要发什么，不连 Snowflake
```

- 连接名从 `SNOWFLAKE_DEFAULT_CONNECTION_NAME` 读；环境里没有，就只从 `.env` 读这一行，`.env` 里别的变量不读。
- **每次先执行 `USE SECONDARY ROLES NONE;`**。用户默认的 secondary roles 是 ALL，这时就算文件里写了 `USE ROLE TRANSFORMER`，权限检查也会把你的其他角色（比如 ACCOUNTADMIN）算进去：写错了不会被挡住，"只用 TRANSFORMER 就能从 repo 跑通"也验证不出来（12/5 预检发现的）。
- `.py` 文件（`snowflake/03_signal_config.py`）先在本机跑，输出的 SQL 再发过去；Python 中途出错就什么都不发。
- 需要管理员的文件（`00_setup.sql`、`14_agent_access.sql`），这一次换成管理员的连接：
  `SNOWFLAKE_DEFAULT_CONNECTION_NAME=<admin_connection_name> scripts/run_snowflake.sh snowflake/14_agent_access.sql -D "AGENT_USER=<NAME>"`

### 4.4 顺序

| # | 做什么 | 命令 | 谁能跑 |
|---|---|---|---|
| 1 | SEC 文件落进 GCS | `./.venv/bin/python ingestion/sec_download.py --source form345`（还有 `13f`、`fsn`、`daily`）；再 `./.venv/bin/python -m ingestion.sec_stage --source form345 --period <期>`（13F 同理）。说明见 `ingestion/README.md` | 有 bucket 写权限的人（第 2 节） |
| 2 | Cloud SQL | `bash cloudsql/setup_instance.sh`（第 3 节）；`cloudsql/sql/001_schema.sql` 经 Auth Proxy 在 `ops` 上执行一次（CLO-46 是手动建的，repo 里还没有脚本；`cloudsql/check_schema.py` 会删表重建，**只能对临时库用，不能对 `ops`**） | Owner / Editor |
| 3 | poller 和历史写入（Cloud Run） | `bash deploy/poller/deploy.sh`；历史用 `gcloud run jobs execute form4-load-dataset ...`，按 `deploy/poller/README.md` 的顺序先 1 个季度再加路数 | 给 job 加 `run.invoker` 要 Owner（Frank） |
| 4 | id_map | `python -m ingestion.id_map.fetch` / `build` 每个季度，再 `v2`，上传到 `staged/id_map/`（`ingestion/id_map/README.md`） | 有 bucket 写权限的人 |
| 5 | Snowflake 一次性设置 | `00_setup.sql`（管理员，跑两遍，见文件头）；Marketplace 股价（`docs/data_sources.md` 第 5 节）；`09_cloudsql_sync.sql` | 管理员；09 用 TRANSFORMER |
| 6 | 加载和建模 | `01_raw_copy.sql` → 同步（`python -m ingestion.sync.cloudsql_to_snowflake --connection <名字>`）→ `02_staging.sql -D "FORM345_SOURCE=cloudsql"` → `03_signal_config.py` → `04_price_snapshot.sql` → `05_mart.sql` → `06_signal_quarter.sql` → `13_signal_event_view.sql`，都用 `scripts/run_snowflake.sh` | TRANSFORMER |
| 7 | 13F 走 Databricks | 自己的 workspace 里跑 `spark/01`–`04`（`spark/README.md`），再 `scripts/run_snowflake.sh snowflake/10_gold_publish.sql -D "RUN_ID=<最后一格打印的>"` | 每人自己的 Free Edition；10 用 TRANSFORMER |
| 8 | 核对数字 | `make checks`：先 07 再 15。期数要和第 6 步 01 用的一样，不一样就在命令行覆盖：`make checks FORM345_PERIODS='...' FORM13F_PERIODS='...'` | TRANSFORMER |
| 9 | 展示 | 管理员跑一次 `14_agent_access.sql` 给你 AGENT；然后 `make app`（先配 `.streamlit/secrets.toml`，见 `app/README.md`），或者在 repo 根目录开 `claude` 用 MCP（`mcp/README.md`） | AGENT（只读） |

- 第 8 步的 07 **会写表**：每跑一次往 `OPS.RECON_CHECK` 追加一批 MATCH / DIFF，旧的批次留着对比。15 只写临时表，有坏行时以错误 -20006 结束，`make` 也会停下。
- 全量回测：第 6、7 步都跑完以后，`scripts/run_snowflake.sh snowflake/11_backtest.sql`，再 `scripts/run_snowflake.sh snowflake/12_backtest_report.sql`（TRANSFORMER；CLO-72，PR #56 已合并，见 README "The pipeline, in order" 第 7 步）。
- Cloud SQL → Snowflake 的同步 12/6 起也部署成了 Cloud Run Job `cloudsql-sync`（手动触发，没有开定时；CLO-47）。第 6 步的同步可以照上表在本机跑，也可以 `bash deploy/sync/deploy.sh` 部署后 `gcloud run jobs execute cloudsql-sync ...`（`deploy/sync/README.md`）。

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
