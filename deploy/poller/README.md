# deploy/poller · live Form 4 poller on Cloud Run (CLO-43)

| 什么 | 名字 | 多久一次 | 做什么 |
|---|---|---|---|
| Cloud Run Job | `form4-poll` | Cloud Scheduler `form4-poll-every-5min`，`*/5 * * * *` | 拉一次 Atom feed（`owner=only`），库里没有的 Form 4 / 4/A 下载、解析、写进 `ops` |
| Cloud Run Job | `form4-backfill` | `form4-backfill-daily`，每天 07:00 纽约时间 | 读前一天的 daily index，把 feed 漏掉的补上，再跑 `relink_all` |
| Cloud Run Job | `form4-load-dataset` | 手动，一个季度跑一次 | 把 SEC 的 `<q>_form345.zip`（GCS `raw/form345/`）写进 `ops`，`source='dataset'`（CLO-47）。放在 Cloud Run 上跑，是因为离数据库近：本机经过 Auth Proxy，每条语句都要多走一趟网络 |

手动跑一个季度：

```
gcloud run jobs execute form4-load-dataset --region=$GCP_REGION --wait \
  --args=-m,ingestion.form4.load_dataset,--zip,gs://$GCS_BUCKET/raw/form345/2025q3/2025q3_form345.zip
```

代码在 `ingestion/form4/poll.py`，本地可以直接跑：`python -m ingestion.form4.poll`、`python -m ingestion.form4.poll --backfill 20261113`。

## 部署

```
bash deploy/poller/deploy.sh
```

在 repo 根目录跑，可以重跑。需要的值从 `.env` 或环境变量读，不写进代码：`GCP_PROJECT_ID`、`GCP_REGION`、`CLOUDSQL_INSTANCE`、`SEC_USER_AGENT`。`ALERT_EMAIL` 可选，填了才建邮件提醒。

- **service account** `form4-poller`，没有 key 文件。权限只有三项：Cloud SQL Client、`cloudsql-app-pw` 这一个 secret 的 Secret Accessor、两个 job 的 Run Invoker（Cloud Scheduler 用它启动 job）。
- **密码**由 Secret Manager 注入成 `CLOUDSQL_PASSWORD`，固定用最新的 ENABLED 版本，不用 `latest`（原因见 `cloudsql/setup_instance.sh`）。改了密码要重跑一次 `deploy.sh`。
- **连接**走 Cloud Run 自带的 Cloud SQL 连接（`/cloudsql/<connection name>` unix socket），不开公网 IP 白名单。

## 日志和提醒

- 每次运行最后打一行 JSON：`poll pass done`，带 `listed` / `already_loaded` / `inserted` / `failed` / `overflow` / `lag_seconds_newest`。位置是 Logging，`resource.type="cloud_run_job"`。
- 某一份申报出错时，记一行 `severity=ERROR` 的 `filing failed`（带 accession），其他申报照常写。这次运行最后会以 exit 1 结束，在 Cloud Run 里显示为 failed。
- `alert_policy.json` 设了两种提醒：任何一次执行失败；30 分钟内没有一次成功的 `form4-poll`。
- 出现 `overflow`，说明这一页 feed 里没有一份是库里已经有的，中间可能漏了。第二天早上的 backfill 会补上；急的话手动跑 `gcloud run jobs execute form4-backfill --args=--backfill,YYYYMMDD`。

## 本地验证（11/16，本地 MySQL 8 的临时库，不是 `ops`）

- feed 一次：44 份 Form 4 / 4/A 写入，0 失败，17.5 秒。马上再跑一次：0 写入，44 份已存在，0.0 秒。
- `--backfill 20261113`：daily index 列了 675 份，44 份已经由 feed 写入，631 份补进，0 失败，253 秒。`relink_all` 结果：`orphan_chains` 12（这些 4/A 的原件在 11/13 之前），`forks` 0。
