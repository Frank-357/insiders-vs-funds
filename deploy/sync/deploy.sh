#!/usr/bin/env bash
# CLO-47: deploy the Cloud SQL -> Snowflake sync (ingestion/sync/cloudsql_to_snowflake.py) as Cloud Run Job
# cloudsql-sync, optionally with a Cloud Scheduler trigger. Re-runnable: creates what is missing, updates the
# rest (a new image every run). Does not start a run; the last line prints the command for that.
#
#   bash deploy/sync/deploy.sh              # from the repo root; values come from the environment / .env
#
# Needs (in .env or the environment, none in code): GCP_PROJECT_ID, CLOUDSQL_INSTANCE (<project>:<region>:team6-ops),
# SNOWFLAKE_ACCOUNT (the account identifier, as in your connections.toml). Optional:
#   GCP_REGION           default us-central1
#   SYNC_SNOWFLAKE_USER  default SVC_CLOUDSQL_SYNC   (deploy/sync/snowflake_service_user.sql)
#   SYNC_SNOWFLAKE_ROLE  default CLOUDSQL_SYNC       (same file; TRANSFORMER also works)
#   SYNC_KEY_SECRET      default snowflake-sync-key  (Secret Manager secret holding that user's private key)
#   SYNC_SCHEDULE        default empty = no Scheduler; e.g. "0 * * * *" (cron, UTC). Each run wakes TEAM6_WH.
#   SYNC_MEMORY          default 1Gi;  SYNC_TASK_TIMEOUT default 30m
#
# Before the first run (README.md in this folder): the Snowflake service user exists with your public key, and
# the private key is in Secret Manager as $SYNC_KEY_SECRET. This script only checks that the secret exists.
#
# Runs as service account cloudsql-sync (no key file): Cloud SQL Client; Secret Accessor on cloudsql-app-pw and
# on $SYNC_KEY_SECRET only; with SYNC_SCHEDULE, Run Invoker on this one job (Cloud Scheduler uses it). Adding
# Run Invoker on a job needs run.jobs.setIamPolicy, which Editor does not have: run this as a project Owner.
# Both secrets are pinned to their newest ENABLED version, not `latest` (same reason as deploy/poller/deploy.sh).
# The private key reaches the job as a read-only file (secret volume), never as an env var or in the image.
set -euo pipefail
cd "$(dirname "$0")/../.."

if [ -f .env ]; then set -a; . ./.env; set +a; fi
: "${GCP_PROJECT_ID:?set GCP_PROJECT_ID}"
: "${CLOUDSQL_INSTANCE:?set CLOUDSQL_INSTANCE (<project>:<region>:team6-ops)}"
: "${SNOWFLAKE_ACCOUNT:?set SNOWFLAKE_ACCOUNT (account identifier, as in connections.toml)}"
REGION="${GCP_REGION:-us-central1}"
P=(--project="$GCP_PROJECT_ID")
REPO=team6
JOB=cloudsql-sync
SA_NAME=cloudsql-sync
SA="$SA_NAME@$GCP_PROJECT_ID.iam.gserviceaccount.com"
DB_SECRET=cloudsql-app-pw
KEY_SECRET="${SYNC_KEY_SECRET:-snowflake-sync-key}"
KEY_MOUNT=/secrets/snowflake/rsa_key.p8
SF_USER="${SYNC_SNOWFLAKE_USER:-SVC_CLOUDSQL_SYNC}"
SF_ROLE="${SYNC_SNOWFLAKE_ROLE:-CLOUDSQL_SYNC}"
SCHEDULE="${SYNC_SCHEDULE:-}"
MEMORY="${SYNC_MEMORY:-1Gi}"
TASK_TIMEOUT="${SYNC_TASK_TIMEOUT:-30m}"
IMAGE="$REGION-docker.pkg.dev/$GCP_PROJECT_ID/$REPO/cloudsql-sync:$(date -u +%Y%m%d-%H%M%S)"

newest_enabled() {  # secret -> its newest ENABLED version number
  gcloud secrets versions list "$1" "${P[@]}" --filter="state=ENABLED" --sort-by=~createTime \
    --limit=1 --format="value(name)" | awk -F/ '{print $NF}'
}

echo "== secrets present?"
for s in "$DB_SECRET" "$KEY_SECRET"; do
  gcloud secrets describe "$s" "${P[@]}" >/dev/null 2>&1 ||
    { echo "Secret $s does not exist. deploy/sync/README.md, step 3, puts the private key there." >&2; exit 1; }
done

echo "== APIs"
gcloud services enable run.googleapis.com artifactregistry.googleapis.com cloudbuild.googleapis.com \
  sqladmin.googleapis.com secretmanager.googleapis.com "${P[@]}"

echo "== Artifact Registry"
gcloud artifacts repositories describe "$REPO" --location="$REGION" "${P[@]}" >/dev/null 2>&1 ||
  gcloud artifacts repositories create "$REPO" --repository-format=docker --location="$REGION" "${P[@]}"

echo "== service account"
gcloud iam service-accounts describe "$SA" "${P[@]}" >/dev/null 2>&1 ||
  gcloud iam service-accounts create "$SA_NAME" --display-name="CLO-47 Cloud SQL to Snowflake sync" "${P[@]}"
gcloud projects add-iam-policy-binding "$GCP_PROJECT_ID" --member="serviceAccount:$SA" \
  --role=roles/cloudsql.client --condition=None >/dev/null
for s in "$DB_SECRET" "$KEY_SECRET"; do
  gcloud secrets add-iam-policy-binding "$s" --member="serviceAccount:$SA" \
    --role=roles/secretmanager.secretAccessor "${P[@]}" >/dev/null
done

DB_VERSION=$(newest_enabled "$DB_SECRET")
KEY_VERSION=$(newest_enabled "$KEY_SECRET")
: "${DB_VERSION:?no enabled version of $DB_SECRET}"
: "${KEY_VERSION:?no enabled version of $KEY_SECRET}"

echo "== build $IMAGE"
gcloud builds submit --region="$REGION" --config deploy/sync/cloudbuild.yaml --substitutions=_IMAGE="$IMAGE" "${P[@]}" .

echo "== job $JOB"
verb=create
gcloud run jobs describe "$JOB" --region="$REGION" "${P[@]}" >/dev/null 2>&1 && verb=update
gcloud run jobs "$verb" "$JOB" --region="$REGION" "${P[@]}" --image="$IMAGE" \
  --service-account="$SA" --set-cloudsql-instances="$CLOUDSQL_INSTANCE" \
  --set-env-vars="CLOUDSQL_SOCKET=/cloudsql/$CLOUDSQL_INSTANCE,CLOUDSQL_USER=app,CLOUDSQL_DB=ops,SNOWFLAKE_ACCOUNT=$SNOWFLAKE_ACCOUNT,SNOWFLAKE_USER=$SF_USER,SNOWFLAKE_ROLE=$SF_ROLE,SNOWFLAKE_WAREHOUSE=TEAM6_WH,SNOWFLAKE_PRIVATE_KEY_FILE=$KEY_MOUNT" \
  --set-secrets="CLOUDSQL_PASSWORD=$DB_SECRET:$DB_VERSION,$KEY_MOUNT=$KEY_SECRET:$KEY_VERSION" \
  --args="-m,ingestion.sync.cloudsql_to_snowflake" --tasks=1 --max-retries=1 \
  --task-timeout="$TASK_TIMEOUT" --memory="$MEMORY" --cpu=1

if [ -n "$SCHEDULE" ]; then
  echo "== schedule ($SCHEDULE, UTC)"
  gcloud services enable cloudscheduler.googleapis.com "${P[@]}"
  gcloud run jobs add-iam-policy-binding "$JOB" --region="$REGION" "${P[@]}" \
    --member="serviceAccount:$SA" --role=roles/run.invoker >/dev/null
  uri="https://run.googleapis.com/v2/projects/$GCP_PROJECT_ID/locations/$REGION/jobs/$JOB:run"
  sverb=create
  gcloud scheduler jobs describe cloudsql-sync-schedule --location="$REGION" "${P[@]}" >/dev/null 2>&1 && sverb=update
  gcloud scheduler jobs "$sverb" http cloudsql-sync-schedule --location="$REGION" "${P[@]}" --schedule="$SCHEDULE" \
    --time-zone="Etc/UTC" --uri="$uri" --http-method=POST --oauth-service-account-email="$SA" --attempt-deadline=60s
else
  echo "== no schedule (SYNC_SCHEDULE empty): run it by hand. An existing cloudsql-sync-schedule is left as it is."
fi

echo "== done. Run it once and wait for the result:"
echo "gcloud run jobs execute $JOB --region=$REGION --project=$GCP_PROJECT_ID --wait"
