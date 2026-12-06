#!/usr/bin/env bash
# CLO-43 · P3-4: deploy the live Form 4 poller as three Cloud Run Jobs + two Cloud Scheduler triggers.
# Re-runnable: creates what is missing, updates the rest (a new image every run).
#
#   bash deploy/poller/deploy.sh            # from the repo root; values come from the environment / .env
#
# Needs (all in .env or the environment, none in code): GCP_PROJECT_ID, GCP_REGION, CLOUDSQL_INSTANCE
# (<project>:<region>:team6-ops), SEC_USER_AGENT. Optional ALERT_EMAIL: if set, failed executions email it.
#
#   form4-poll       every 5 min        python -m ingestion.form4.poll                 (feed pass)
#   form4-backfill   07:00 New York     python -m ingestion.form4.poll --backfill yesterday
#   form4-load-dataset  by hand         python -m ingestion.form4.load_dataset --quarters ...   (CLO-47, CLO-114)
#
# form4-load-dataset only (CLO-114, deploy/poller/README.md has the run order): LOAD_TASKS (default 1: the
# first run is one quarter), LOAD_MEMORY (default 2Gi, at least 2Gi: a quarter's zip is read into memory),
# LOAD_TASK_TIMEOUT (default 3h: a task loads every LOAD_TASKS-th quarter of its range one after another).
# It gets GCS_BUCKET from .env, the bucket that holds raw/form345/ (also granted objectViewer below).
#
# form4-poll and form4-backfill run with 512Mi (one filing at a time; no pandas, no zip); only
# form4-load-dataset needs LOAD_MEMORY.
#
# Runs as service account form4-poller (no key file): Cloud SQL Client; Secret Accessor on cloudsql-app-pw
# only; Run Invoker on each of the three jobs only (Cloud Scheduler uses it to start them); and, when
# GCS_BUCKET is set, Storage Object Viewer on that one bucket (form4-load-dataset reads the zips). Adding Run
# Invoker on a job needs run.jobs.setIamPolicy, which Editor does not have: run this script as a project Owner.
# The DB password reaches the job as env var CLOUDSQL_PASSWORD from Secret Manager, pinned to the newest
# ENABLED version (setup_instance.sh disables a version that never reached the database, so the `latest`
# alias could point at a disabled one).
set -euo pipefail
cd "$(dirname "$0")/../.."

if [ -f .env ]; then set -a; . ./.env; set +a; fi
: "${GCP_PROJECT_ID:?set GCP_PROJECT_ID}"
: "${CLOUDSQL_INSTANCE:?set CLOUDSQL_INSTANCE (<project>:<region>:team6-ops)}"
: "${SEC_USER_AGENT:?set SEC_USER_AGENT}"
REGION="${GCP_REGION:-us-central1}"
P=(--project="$GCP_PROJECT_ID")
REPO=team6
SA_NAME=form4-poller
SA="$SA_NAME@$GCP_PROJECT_ID.iam.gserviceaccount.com"
SECRET=cloudsql-app-pw
IMAGE="$REGION-docker.pkg.dev/$GCP_PROJECT_ID/$REPO/form4-poller:$(date -u +%Y%m%d-%H%M%S)"
LOAD_TASKS="${LOAD_TASKS:-1}"
LOAD_MEMORY="${LOAD_MEMORY:-2Gi}"
LOAD_TASK_TIMEOUT="${LOAD_TASK_TIMEOUT:-3h}"
case "$LOAD_MEMORY" in
  *Gi) [ "${LOAD_MEMORY%Gi}" -ge 2 ] 2>/dev/null ;;
  *Mi) [ "${LOAD_MEMORY%Mi}" -ge 2048 ] 2>/dev/null ;;
  *) false ;;
esac || { echo "LOAD_MEMORY must be at least 2Gi (a quarter's zip is read into memory), got $LOAD_MEMORY" >&2; exit 1; }

echo "== APIs"
gcloud services enable run.googleapis.com cloudscheduler.googleapis.com artifactregistry.googleapis.com \
  cloudbuild.googleapis.com sqladmin.googleapis.com secretmanager.googleapis.com monitoring.googleapis.com "${P[@]}"

echo "== Artifact Registry"
gcloud artifacts repositories describe "$REPO" --location="$REGION" "${P[@]}" >/dev/null 2>&1 ||
  gcloud artifacts repositories create "$REPO" --repository-format=docker --location="$REGION" "${P[@]}"

echo "== service account"
gcloud iam service-accounts describe "$SA" "${P[@]}" >/dev/null 2>&1 ||
  gcloud iam service-accounts create "$SA_NAME" --display-name="CLO-43 Form 4 poller" "${P[@]}"
gcloud projects add-iam-policy-binding "$GCP_PROJECT_ID" --member="serviceAccount:$SA" \
  --role=roles/cloudsql.client --condition=None >/dev/null
gcloud secrets add-iam-policy-binding "$SECRET" --member="serviceAccount:$SA" \
  --role=roles/secretmanager.secretAccessor "${P[@]}" >/dev/null
if [ -n "${GCS_BUCKET:-}" ]; then   # form4-load-dataset reads raw/form345/<q>/<q>_form345.zip
  gcloud storage buckets add-iam-policy-binding "gs://$GCS_BUCKET" --member="serviceAccount:$SA" \
    --role=roles/storage.objectViewer "${P[@]}" >/dev/null
fi

VERSION=$(gcloud secrets versions list "$SECRET" "${P[@]}" --filter="state=ENABLED" --sort-by=~createTime \
  --limit=1 --format="value(name)" | awk -F/ '{print $NF}')
: "${VERSION:?no enabled version of $SECRET}"

echo "== build $IMAGE"
gcloud builds submit --region="$REGION" --config deploy/poller/cloudbuild.yaml --substitutions=_IMAGE="$IMAGE" "${P[@]}" .

job() {  # name, task timeout, args (comma separated, may be empty), [tasks], [memory], [extra env vars]
  local name=$1 timeout=$2 args=$3 tasks=${4:-1} memory=${5:-512Mi} extra_env=${6:-} verb=create
  gcloud run jobs describe "$name" --region="$REGION" "${P[@]}" >/dev/null 2>&1 && verb=update
  gcloud run jobs "$verb" "$name" --region="$REGION" "${P[@]}" --image="$IMAGE" \
    --service-account="$SA" --set-cloudsql-instances="$CLOUDSQL_INSTANCE" \
    --set-env-vars="CLOUDSQL_SOCKET=/cloudsql/$CLOUDSQL_INSTANCE,CLOUDSQL_USER=app,CLOUDSQL_DB=ops,SEC_USER_AGENT=$SEC_USER_AGENT${extra_env:+,$extra_env}" \
    --set-secrets="CLOUDSQL_PASSWORD=$SECRET:$VERSION" \
    --args="$args" --tasks="$tasks" --max-retries=1 --task-timeout="$timeout" --memory="$memory" --cpu=1
  gcloud run jobs add-iam-policy-binding "$name" --region="$REGION" "${P[@]}" \
    --member="serviceAccount:$SA" --role=roles/run.invoker >/dev/null
}

echo "== jobs"
job form4-poll 10m "-m,ingestion.form4.poll"
job form4-backfill 30m "-m,ingestion.form4.poll,--backfill,yesterday"
# Not scheduled. An execution's --args / --tasks / --task-timeout replace the job's (README: 1 quarter, then
# 2-3 tasks, then 7, then --relink-only), e.g.
#   gcloud run jobs execute form4-load-dataset --region=$REGION --wait --tasks=1 \
#     --args=-m,ingestion.form4.load_dataset,--quarters,2017q1
# No --parallelism: an execution's tasks may all run at once.
job form4-load-dataset "$LOAD_TASK_TIMEOUT" "-m,ingestion.form4.load_dataset,--help" "$LOAD_TASKS" "$LOAD_MEMORY" \
  "${GCS_BUCKET:+GCS_BUCKET=$GCS_BUCKET}"

trigger() {  # scheduler name, cron, time zone, job
  local name=$1 cron=$2 tz=$3 target=$4 verb=create
  local uri="https://run.googleapis.com/v2/projects/$GCP_PROJECT_ID/locations/$REGION/jobs/$target:run"
  gcloud scheduler jobs describe "$name" --location="$REGION" "${P[@]}" >/dev/null 2>&1 && verb=update
  gcloud scheduler jobs "$verb" http "$name" --location="$REGION" "${P[@]}" --schedule="$cron" --time-zone="$tz" \
    --uri="$uri" --http-method=POST --oauth-service-account-email="$SA" --attempt-deadline=60s
}

echo "== schedules"
trigger form4-poll-every-5min "*/5 * * * *" "Etc/UTC" form4-poll
trigger form4-backfill-daily "0 7 * * *" "America/New_York" form4-backfill

echo "== alert on failed executions"
if [ -n "${ALERT_EMAIL:-}" ]; then
  CH=$(gcloud beta monitoring channels list "${P[@]}" --filter="labels.email_address=\"$ALERT_EMAIL\"" \
    --format="value(name)" | head -1)
  [ -n "$CH" ] || CH=$(gcloud beta monitoring channels create --type=email --display-name="team6 poller" \
    --channel-labels=email_address="$ALERT_EMAIL" "${P[@]}" --format="value(name)")
  if ! gcloud alpha monitoring policies list "${P[@]}" --filter='displayName="form4 poller failed"' \
      --format="value(name)" | grep -q .; then
    gcloud alpha monitoring policies create "${P[@]}" --notification-channels="$CH" \
      --policy-from-file=deploy/poller/alert_policy.json
  fi
else
  echo "ALERT_EMAIL not set: no alert policy (failed runs still show in Cloud Run > Jobs and in Logging)"
fi

echo "== done. First run now:"
gcloud run jobs execute form4-poll --region="$REGION" "${P[@]}" --wait
