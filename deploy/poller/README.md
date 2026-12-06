# deploy/poller · live Form 4 poller on Cloud Run (CLO-43)

| 什么 | 名字 | 多久一次 | 做什么 |
|---|---|---|---|
| Cloud Run Job | `form4-poll` | Cloud Scheduler `form4-poll-every-5min`，`*/5 * * * *` | 拉一次 Atom feed（`owner=only`），库里没有的 Form 4 / 4/A 下载、解析、写进 `ops` |
| Cloud Run Job | `form4-backfill` | `form4-backfill-daily`，每天 07:00 纽约时间 | 读前一天的 daily index，把 feed 漏掉的补上，再跑 `relink_all` |
| Cloud Run Job | `form4-load-dataset` | 手动 | 把 SEC 的 `<q>_form345.zip`（GCS `raw/form345/<q>/`）写进 `ops`，`source='dataset'`（CLO-47）。可以一次给一个 zip（`--zip`），也可以给一段季度、开几个任务并行写（`--quarters`，CLO-114，见下面"Form 4 历史"一节）。放在 Cloud Run 上跑，是因为离数据库近：本机经过 Auth Proxy，每条语句都要多走一趟网络 |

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

`form4-load-dataset` 还要读 `GCS_BUCKET`（放 `raw/form345/` 的 bucket；填了才给 service account 这个 bucket 的 objectViewer），另外有三个可选值：`LOAD_TASKS`（默认 1）、`LOAD_MEMORY`（默认 `2Gi`，小于 2Gi 时脚本直接报错停下，因为一个季度的 zip 是整个读进内存的）、`LOAD_TASK_TIMEOUT`（默认 `3h`，一个任务把分到的季度一个接一个写完，不是一个季度一个任务）。这三项也可以在每次 `execute` 时用 `--tasks` / `--task-timeout` 覆盖（内存不行，要改就重跑 `deploy.sh`）。

注意：`deploy.sh` 一次部署全部三个 job 和两个定时触发器。只是为了写历史跑它，`form4-poll` 每 5 分钟一次的定时也会建起来，并且马上跑第一次。

- **service account** `form4-poller`，没有 key 文件。权限：Cloud SQL Client；`cloudsql-app-pw` 这一个 secret 的 Secret Accessor；三个 job 各自的 Run Invoker（Cloud Scheduler 用它启动 job）；填了 `GCS_BUCKET` 时，再加这一个 bucket 的 Storage Object Viewer（`form4-load-dataset` 读 zip 用）。给 job 加 Run Invoker 要 `run.jobs.setIamPolicy`，Editor 没有，所以 `deploy.sh` 要由 project Owner 跑（12/1 Tianrun 用 Editor 跑到这一步被拒，Linear CLO-47）。
- **内存**：`form4-poll`、`form4-backfill` 用 512Mi（一次处理一份申报，不读 zip，不用 pandas）；只有 `form4-load-dataset` 用 `LOAD_MEMORY`（默认 2Gi）。
- **密码**由 Secret Manager 注入成 `CLOUDSQL_PASSWORD`，固定用最新的 ENABLED 版本，不用 `latest`（原因见 `cloudsql/setup_instance.sh`）。改了密码要重跑一次 `deploy.sh`。
- **连接**走 Cloud Run 自带的 Cloud SQL 连接（`/cloudsql/<connection name>` unix socket），不开公网 IP 白名单。

## Form 4 历史：2017Q1–2025Q3 按季度并行写入（CLO-114）

`--quarters 2017q1:2025q3` 让程序自己从 `gs://$GCS_BUCKET/raw/form345/<q>/<q>_form345.zip` 读数据。一次执行开 N 个任务，每个任务按 `CLOUD_RUN_TASK_INDEX` 领自己那份：从第 index 个季度开始，每隔 N 个取一个。比如 7 个任务分 35 个季度，每个任务正好 5 个，近几年的大季度也就均匀分到了各个任务上。不在 Cloud Run 里跑时（没有这两个变量），一个进程把整段都写完。

每写完一个季度，程序马上拿这个 zip 和 `ops` 对一次账：7 张 SEC 表的行数，加 NONDERIV / DERIV 两张交易表的 shares 合计，就是 Jonathan 11/16 对 2025Q3 做的那 9 项（`ingestion/recon/form4_three_way.py`）。然后打一行 JSON `quarter done`：

| 字段 | 是什么 |
|---|---|
| `quarter`、`task_index`、`task_count` | 哪个季度、第几个任务 |
| `status` | `ok`；`failed`（季度没写完，或者有申报重试 3 次后还在死锁）；`recon_diff`（写完了，但和 zip 对不上）；`recon_error`（对账本身出错） |
| `submissions` | zip 里的申报份数 |
| `inserted` / `skipped` | 新写入 / 库里已有；`skipped_race_1062` 是 `skipped` 里被别的任务抢先写入的（1062） |
| `refused` | `load_filing` 拒收的（比如申报人没有 CIK），`refused_examples` 列前 20 个 |
| `deadlock_retries` / `deadlock_failed` | 1213 / 1205 的重试次数；重试 3 次还失败的份数，列在 `deadlock_failed_examples` |
| `seconds` | 这个季度用了多少秒 |
| `recon` | 对账结果：`checks`（9）、`diff`，以及对不上的那几项 |

一个季度失败，任务会继续做后面的季度，同时打一行 `severity=ERROR` 的 `quarter failed`。任务最后打一行 `task done`，只要有一个季度不是 `ok`，就以 exit 1 结束。Cloud Run 会把这个任务重跑一次（`--max-retries=1`），已经写进去的申报会被跳过，所以重跑是安全的，只是慢一些。`relink_all` 不在每个季度后面跑：它扫的是整张表，而其他任务还在写。

**顺序**：每一步看完日志再走下一步。`deadlock_retries`、`refused` 和内存用量（Cloud Run 的 Metrics）是决定开几路的依据。

1. **先跑 1 个季度**，记下 `seconds` 和内存峰值：

   ```
   gcloud run jobs execute form4-load-dataset --region=$GCP_REGION --wait --tasks=1 \
     --args=-m,ingestion.form4.load_dataset,--quarters,2017q1
   ```

2. **再开 2–3 路**，比如 3 个任务、一个任务一个季度。如果 `deadlock_retries` 多，或者出现了 `deadlock_failed`，就先停在这一步，在 CLO-114 下找 Jonathan（他提过可以把重试加到 5 次，再加一点随机等待）：

   ```
   gcloud run jobs execute form4-load-dataset --region=$GCP_REGION --wait --tasks=3 \
     --args=-m,ingestion.form4.load_dataset,--quarters,2017q2:2017q4
   ```

3. **最后 7 路**，写剩下的季度。如果第 1 步一个季度要很久，就把 `--task-timeout` 调大：7 个任务分 31 个季度，一个任务最多 5 个季度。要临时升级 Cloud SQL 的话，升级前先在 CLO-114 下说一声，跑完降回原规格。

   ```
   gcloud run jobs execute form4-load-dataset --region=$GCP_REGION --wait --tasks=7 \
     --args=-m,ingestion.form4.load_dataset,--quarters,2018q1:2025q3
   ```

   把已经写过的季度再跑一遍也没问题，只会全部跳过。

4. **所有任务都跑完以后，跑一次 `relink_all`**。跑之前先确认每个季度都成功了。失败的任务 Cloud Run 会自动重跑一次（`--max-retries=1`）；重跑之后，如果某个季度的 `quarter done` 仍是 `status=failed`、`deadlock_failed` 不是 0，或者这个季度只有一行 `quarter failed`，就先单独重跑这几个季度（每个任务最后一行 `task done` 的 `not_ok` 会列出没成功的季度）。看到它们的 `deadlock_failed` 是 0、对账也对上了（`status=ok`）以后，再跑 `--relink-only`。`--quarters` 只接受一个季度或一段连续的季度（`2019q2`、`2019q2:2019q4`），不接受逗号分隔的列表，不连续的几个季度就分开跑，比如：

   ```
   gcloud run jobs execute form4-load-dataset --region=$GCP_REGION --wait --tasks=1 \
     --args=-m,ingestion.form4.load_dataset,--quarters,2019q2
   ```

   `relink_all` 跑完以后，把 `relink done` 那行的 `orphan_chains` / `forks` 贴到 CLO-114。`forks` 应该是 0，不是 0 时程序以 exit 1 结束。`orphan_chains` 不会是 0：原件在 2017Q1 之前的 4/A 会留在这里，2025Q3 单季就是 267，这是预期的。

   ```
   gcloud run jobs execute form4-load-dataset --region=$GCP_REGION --wait --tasks=1 \
     --args=-m,ingestion.form4.load_dataset,--relink-only
   ```

在 Logging 里看每个季度的那一行：`resource.type="cloud_run_job" AND resource.labels.job_name="form4-load-dataset" AND jsonPayload.message="quarter done"`。

没有实测过的：7 路并发下 3 次重试够不够；一个季度在 Cloud Run 上要多久、内存要多少；Cloud Run job 任务超时的上限。job 没设 `--parallelism`，按 Cloud Run 的默认，一次执行的 N 个任务会同时跑。

## 日志和提醒

- 每次运行最后打一行 JSON：`poll pass done`，带 `listed` / `already_loaded` / `inserted` / `failed` / `overflow` / `lag_seconds_newest`。位置是 Logging，`resource.type="cloud_run_job"`。
- 某一份申报出错时，记一行 `severity=ERROR` 的 `filing failed`（带 accession），其他申报照常写。这次运行最后会以 exit 1 结束，在 Cloud Run 里显示为 failed。
- `alert_policy.json` 设了两种提醒：任何一次执行失败；30 分钟内没有一次成功的 `form4-poll`。
- 出现 `overflow`，说明这一页 feed 里没有一份是库里已经有的，中间可能漏了。第二天早上的 backfill 会补上；急的话手动跑 `gcloud run jobs execute form4-backfill --region=$GCP_REGION --args=-m,ingestion.form4.poll,--backfill,YYYYMMDD`（镜像的 ENTRYPOINT 是 `python`，所以 `--args` 要从 `-m` 写起）。

## 本地验证（11/16，本地 MySQL 8 的临时库，不是 `ops`）

- feed 一次：44 份 Form 4 / 4/A 写入，0 失败，17.5 秒。马上再跑一次：0 写入，44 份已存在，0.0 秒。
- `--backfill 20261113`：daily index 列了 675 份，44 份已经由 feed 写入，631 份补进，0 失败，253 秒。`relink_all` 结果：`orphan_chains` 12（这些 4/A 的原件在 11/13 之前），`forks` 0。
