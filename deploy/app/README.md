# deploy/app · Streamlit app 上 Cloud Run（CLO-80）

| 什么 | 名字 | 怎么开 |
|---|---|---|
| Cloud Run service | `insiders-app` | 一个 URL；默认谁有链接都能打开（`APP_PUBLIC=1`），不需要 Snowflake 账号 |

按 Frank 11/14 在 Linear CLO-80 定的：final 用 Cloud Run；scale to zero（`min-instances=0`）、`max-instances=1`；Snowflake 的 key 放 Secret Manager；用只读的 AGENT 角色。

## 镜像里有什么

- 只有 app 要用的文件：`app/*.py`、`app/pages/*.py`（以后加的页面自动带上）、`config/signals.yaml`（`app/queries.py` 从这里读信号规则，AGENT 读不了 `OPS.SIGNAL_CONFIG`）。不带 `app/tests/`、`.streamlit/`。
- Data checks 页（`app/pages/2_Data_checks.py`，#76）读 `MART.RECON_CHECK_V`（`snowflake/17_recon_check_view.sql` 建的、`OPS.RECON_CHECK` 上的视图），AGENT 通过 MART 视图的 future grant 能读，不用另建 app 角色（Frank 在 #90 定的）。12/6 只读核对过：AGENT 角色、关掉 secondary roles 能查这个视图。
- 没有 `.env`、`.streamlit/secrets.toml`、私钥：Dockerfile 只 COPY 点名的文件，`.dockerignore` 也挡住这些。`deploy/tests/test_deploy_files.py` 核对 COPY 的文件覆盖了 app 的全部 import。

## 连接方式

- `app/db.py`：环境变量里有 `SNOWFLAKE_PRIVATE_KEY_FILE`（只有 Cloud Run 上有）时，用 key-pair 登录只读的 service user `SVC_STREAMLIT_APP`，角色 `AGENT`；没有时照旧 `st.connection("snowflake")`，本地跑和以前一样。
- 私钥放 Secret Manager 的 `snowflake-app-key`，挂成容器里的只读文件 `/secrets/snowflake/rsa_key.p8`；account、user、role、warehouse 是普通环境变量。
- service account `streamlit-app`，没有 key 文件，只有 `snowflake-app-key` 这一个 secret 的 Secret Accessor。不连 Cloud SQL。

## 第一次部署（按顺序）

前三步只做一次。命令都在 repo 根目录跑。

1. **做一对 key**（本机，放在 repo 外面，不提交）：

   ```
   mkdir -p ~/.snowflake/keys && chmod 700 ~/.snowflake/keys
   openssl genrsa 2048 | openssl pkcs8 -topk8 -inform PEM -nocrypt -out ~/.snowflake/keys/svc_streamlit_app.p8
   chmod 600 ~/.snowflake/keys/svc_streamlit_app.p8
   openssl rsa -in ~/.snowflake/keys/svc_streamlit_app.p8 -pubout -out ~/.snowflake/keys/svc_streamlit_app.pub
   APP_PUB=$(grep -v -- '-----' ~/.snowflake/keys/svc_streamlit_app.pub | tr -d '\n')
   openssl rsa -pubin -in ~/.snowflake/keys/svc_streamlit_app.pub -outform DER | openssl dgst -sha256 -binary | openssl enc -base64
   ```

2. **Snowflake 上建只读 service user**（要 SECURITYADMIN）：

   ```
   snow sql -c <admin_connection_name> -f deploy/app/snowflake_service_user.sql -D "PUBLIC_KEY=$APP_PUB"
   ```

   检查：`RSA_PUBLIC_KEY_FP` 是 `SHA256:` 加上第 1 步打印的那串；用户只有 AGENT 一个角色；AGENT 的权限检查返回 0 行。

3. **私钥放进 Secret Manager**（从本机文件读入）：

   ```
   gcloud secrets create snowflake-app-key --replication-policy=user-managed --locations=us-central1 \
     --data-file="$HOME/.snowflake/keys/svc_streamlit_app.p8" --project=$GCP_PROJECT_ID
   ```

   不用 `--replication-policy=automatic`：这个 project 的组织策略（`constraints/gcp.resourceLocations`）把 automatic 当成 global，直接拒（12/6 部署时遇到）。和已有的 `cloudsql-app-pw` 一样放 `us-central1`（见 `docs/setup.md`、`cloudsql/setup_instance.sh`）。

4. **部署**（要 project Owner：`APP_PUBLIC=1` 要给 service 加 allUsers 的 Run Invoker）：

   ```
   bash deploy/app/deploy.sh
   ```

   需要 `GCP_PROJECT_ID`、`SNOWFLAKE_ACCOUNT`。可选：`GCP_REGION`（默认 `us-central1`）、`APP_SNOWFLAKE_USER`（默认 `SVC_STREAMLIT_APP`）、`APP_KEY_SECRET`（默认 `snowflake-app-key`）、`APP_PUBLIC`（默认 1）。最后一行打印 URL。

5. **打开 URL**：第一次打开要等冷启动（实例从 0 起来，再连 Snowflake、唤醒 `TEAM6_WH`）。两页都应该有数，每页最底下的 Check expander 应该全部 match。

改了代码以后重跑 `bash deploy/app/deploy.sh` 就是发一个新 revision。

## 设置和原因

| 参数 | 值 | 为什么 |
|---|---|---|
| `--min-instances` / `--max-instances` | 0 / 1 | 没人用时不花钱；最多一个实例，花费有上限 |
| `--timeout` | 3600 | Streamlit 每个浏览器标签页开一个 websocket，Cloud Run 到超时会断开（默认 300 秒） |
| `--session-affinity` | 开 | 同一个标签页的请求回到同一个实例 |
| `--memory` / `--cpu` | 1Gi / 1 | streamlit + pandas + Snowflake connector；没有量过峰值 |
| `--cpu-boost` | 开 | 冷启动时多给 CPU，第一次打开快一点 |
| 认证 | `APP_PUBLIC=1` → `--allow-unauthenticated` | Steve 和 Zach 不用账号就能打开（CLO-80 11/14）。`APP_PUBLIC=0` 只是部署时不加 allUsers；已经加过的要另外用 `gcloud run services remove-iam-policy-binding` 去掉 |

## 花费（估算，没实测）

- Cloud Run 按请求计费的 service，每个月免费：180,000 vCPU 秒、360,000 GiB 秒、200 万次请求（us-central1）。
- 一个开着的标签页，实例就一直在算钱（websocket 算一个进行中的请求）。1 vCPU、1Gi：一小时 3,600 vCPU 秒、3,600 GiB 秒。免费额度大约够每月 50 小时"有人开着页面"。评分和录 demo 用不完。
- 风险：有人一直开着标签页不关，实例就一直在。`max-instances=1` 封顶：全月 24 小时不停约 260 万 vCPU 秒，超出免费额度的部分约 58 美元/月（按 0.000024 美元/vCPU 秒粗算，另有内存费）。
- Snowflake：查询结果缓存 10 分钟（`app/db.py`），只有缓存过期又有人打开时才唤醒 `TEAM6_WH`。

## 没有实测过的

- （12/6 起已实测）镜像由 Cloud Build 构建，service `insiders-app` 已部署；app 在 Cloud Run 上以只能用 key pair 登录的服务用户 `SVC_STREAMLIT_APP`（只有 AGENT）连 Snowflake，三页线上冒烟没有报错，数字和本地一样（[`docs/results/agent_smoke.md`](../../docs/results/agent_smoke.md) 第 3 节）。本机仍没有用 Docker build 过镜像。
- 项目如果属于某个 Google Cloud 组织，组织策略（Domain restricted sharing）可能不允许 allUsers；那时 `APP_PUBLIC=1` 那一步会报错，只能用 `APP_PUBLIC=0`，再给要看的人单独授权。
