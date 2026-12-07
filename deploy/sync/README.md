# deploy/sync · Cloud SQL → Snowflake 同步上 Cloud Run（CLO-47）

| 什么 | 名字 | 多久一次 | 做什么 |
|---|---|---|---|
| Cloud Run Job | `cloudsql-sync` | 默认手动；设了 `SYNC_SCHEDULE` 才建 Cloud Scheduler `cloudsql-sync-schedule` | 跑一次 `python -m ingestion.sync.cloudsql_to_snowflake`：从上次成功的 watermark 往回 5 分钟读 `ops`，MERGE 进 `RAW.CLOUDSQL_*`，写一行 `OPS.CLOUDSQL_SYNC_RUN` |

同步程序本身怎么做（watermark、一个事务、失败也写 run 行、上传重试）见 `ingestion/sync/cloudsql_to_snowflake.py` 的 docstring 和 `snowflake/09_cloudsql_sync.sql`。本地照旧用 `--connection <connections.toml 里的名字>` 跑，不受这里影响。

## 连接方式

- **Cloud SQL**：和 poller 一样，走 Cloud Run 自带的 unix socket（`/cloudsql/<connection name>`），密码从 Secret Manager 的 `cloudsql-app-pw` 注入成 `CLOUDSQL_PASSWORD`。
- **Snowflake**：key-pair 登录一个只给同步用的 service user（`SVC_CLOUDSQL_SYNC`，角色 `CLOUDSQL_SYNC`，见 `snowflake_service_user.sql`）。
  - 私钥放 Secret Manager 的 `snowflake-sync-key`，挂成 job 里的只读文件 `/secrets/snowflake/rsa_key.p8`；
  - account、user、role、warehouse 是普通环境变量（`SNOWFLAKE_ACCOUNT` 等）；
  - 镜像里没有 `connections.toml`，也没有任何密钥（`.dockerignore` 挡住 `*.p8`、`*.pem`、`*.key`、`connections.toml`）。不挂 `connections.toml` 的原因：connector 会检查这个文件的权限，挂成 secret 文件可能报警告或报错（#48 review 第 7 节）。

## 第一次部署（按顺序）

前三步只做一次。下面的命令都在 repo 根目录跑。

1. **做一对 key**（本机，放在 repo 外面，不提交）：

   ```
   mkdir -p ~/.snowflake/keys && chmod 700 ~/.snowflake/keys
   openssl genrsa 2048 | openssl pkcs8 -topk8 -inform PEM -nocrypt -out ~/.snowflake/keys/svc_cloudsql_sync.p8
   chmod 600 ~/.snowflake/keys/svc_cloudsql_sync.p8
   openssl rsa -in ~/.snowflake/keys/svc_cloudsql_sync.p8 -pubout -out ~/.snowflake/keys/svc_cloudsql_sync.pub
   # 给第 2 步用的一行公钥；再打印指纹，第 2 步的检查要和它一样
   SYNC_PUB=$(grep -v -- '-----' ~/.snowflake/keys/svc_cloudsql_sync.pub | tr -d '\n')
   openssl rsa -pubin -in ~/.snowflake/keys/svc_cloudsql_sync.pub -outform DER | openssl dgst -sha256 -binary | openssl enc -base64
   ```

2. **Snowflake 上建 service user 和角色**（要 SECURITYADMIN，账号在 Frank 名下）：

   ```
   snow sql -c <admin_connection_name> -f deploy/sync/snowflake_service_user.sql -D "PUBLIC_KEY=$SYNC_PUB"
   ```

   最后两段检查：`RSA_PUBLIC_KEY_FP` 是 `SHA256:` 加上第 1 步打印的那串；角色权限检查返回 0 行。

3. **私钥放进 Secret Manager**（从本机文件读入，命令里不出现私钥内容）：

   ```
   gcloud secrets create snowflake-sync-key --replication-policy=user-managed --locations=us-central1 \
     --data-file="$HOME/.snowflake/keys/svc_cloudsql_sync.p8" --project=$GCP_PROJECT_ID
   ```

   不用 `--replication-policy=automatic`：这个 project 的组织策略（`constraints/gcp.resourceLocations`）把 automatic 当成 global，直接拒（12/6 部署时遇到）。和已有的 `cloudsql-app-pw` 一样放 `us-central1`（见 `docs/setup.md`、`cloudsql/setup_instance.sh`）。

   以后换 key：`gcloud secrets versions add snowflake-sync-key --data-file=...`，再重跑 `deploy.sh`（它固定用最新的 ENABLED 版本）。

4. **部署**（要 project Owner；Editor 加不了 job 上的 Run Invoker）：

   ```
   bash deploy/sync/deploy.sh
   ```

   需要 `GCP_PROJECT_ID`、`CLOUDSQL_INSTANCE`、`SNOWFLAKE_ACCOUNT`（`.env` 或环境变量）。可选：`GCP_REGION`（默认 `us-central1`）、`SYNC_SNOWFLAKE_USER` / `SYNC_SNOWFLAKE_ROLE`（默认 `SVC_CLOUDSQL_SYNC` / `CLOUDSQL_SYNC`）、`SYNC_SCHEDULE`（默认不建定时）、`SYNC_MEMORY`（默认 1Gi）、`SYNC_TASK_TIMEOUT`（默认 30m）。

5. **跑一次，查结果**：

   ```
   gcloud run jobs execute cloudsql-sync --region=$GCP_REGION --wait
   ```

   然后在 Snowflake 查最新一行：

   ```
   SELECT run_id, status, started_at_utc, seconds, watermark_from, watermark_to, rows_by_table, error
   FROM INSIDERS.OPS.CLOUDSQL_SYNC_RUN ORDER BY started_at_utc DESC LIMIT 3;
   ```

## 要不要定时

`deploy.sh` 默认**不建**定时，按需手动跑。每跑一次都会唤醒 `TEAM6_WH`（X-Small，`auto_suspend` 60 秒），一次至少算约 1–2 分钟的 credit。粗算（没实测）：每小时一次约 0.5–0.8 credit/天，每 15 分钟一次约 2–3 credit/天。要定时的话，例如每小时整点：

```
SYNC_SCHEDULE="0 * * * *" bash deploy/sync/deploy.sh
```

暂停：`gcloud scheduler jobs pause cloudsql-sync-schedule --location=$GCP_REGION`。

## 日志

- 每次运行最后打一行 JSON `sync done`（`run_id`、`watermark_from` / `watermark_to`、`rows_by_table`、`seconds`、有 live 申报时的 `live_latency`）。在 Logging 里：`resource.type="cloud_run_job" AND resource.labels.job_name="cloudsql-sync"`。
- 上传失败重试时打 `severity=WARNING` 的 `upload failed, trying again`（等 5 / 10 / 20 / 40 / 60 秒，最多 6 次，只针对 "Failed to upload files"）。
- 失败的运行在 `OPS.CLOUDSQL_SYNC_RUN` 里留一行 `status='failed'`，`error` 是异常文本（最多 2000 字，不含连接信息）。连 Snowflake 本身失败、这一行也写不进去时，日志里有 `could not write the failed run row`。job 以 exit 1 结束，Cloud Run 里显示为 failed，再自动重跑一次（`--max-retries=1`；同步可以重跑）。

## 没有实测过的

- （12/6 起已实测）镜像由 Cloud Build 构建，job `cloudsql-sync` 已部署，手动触发跑过一次：23.4 秒，`status = ok`（`OPS.CLOUDSQL_SYNC_RUN`，[`docs/results/pipeline_runs.md`](../../docs/results/pipeline_runs.md) 第 2 节），所以服务用户的 key-pair 登录在 Cloud Run 上能用。没有开定时。本机仍没有用 Docker build 过镜像。
- `CLOUDSQL_SYNC` 角色的权限是按代码里每一步推出来的，没有用这个角色真跑过。缺权限时的退路写在 `snowflake_service_user.sql` 文件头。
- 1Gi 内存是估的：一页 5,000 份申报连同子表一次读进内存再上传，没量过峰值。
