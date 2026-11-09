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

等 P4-1（CLO-45）建好以后补：实例名、怎么用 Cloud SQL Auth Proxy 连、怎么开关。

## 4. Snowflake

等 P1-3（CLO-28）设置好以后补：账号所在的云和区域、每人的用户、`~/.snowflake/connections.toml` 怎么配（代码里只用 `connection_name`）。

## 5. Linear 和 GitHub

- Claude 要能读 Linear（连上 Linear 的 MCP）和 GitHub（`gh auth login`）。
- 第一次在这个 repo 里用 Claude，可以问它"CIK 怎么存？"。它答出"补零到 10 位的字符串"，就说明它读到了 `CLAUDE.md`。
