#!/usr/bin/env bash
# CLO-80: deploy the Streamlit app (app/) as Cloud Run service insiders-app. Re-runnable: describes the
# service first, then creates it or rolls out a new revision (a new image every run).
#
#   bash deploy/app/deploy.sh               # from the repo root; values come from the environment / .env
#
# Needs (in .env or the environment, none in code): GCP_PROJECT_ID, SNOWFLAKE_ACCOUNT (the account identifier,
# as in your connections.toml). Optional:
#   GCP_REGION          default us-central1
#   APP_SNOWFLAKE_USER  default SVC_STREAMLIT_APP   (deploy/app/snowflake_service_user.sql)
#   APP_KEY_SECRET      default snowflake-app-key   (Secret Manager secret holding that user's private key)
#   APP_PUBLIC          default 1: anyone with the URL can open it (Frank 11/14 in Linear CLO-80: Steve and
#                       Zach open it without a Snowflake account). 0: only signed-in project members.
#
# Settings from Frank's 11/14 decision (CLO-80): scale to zero (min-instances 0), max-instances 1, Snowflake key
# in Secret Manager, read-only AGENT role. --timeout 3600: Streamlit keeps a websocket open per browser tab and
# Cloud Run cuts a request at the timeout (default 300 s); session affinity keeps a tab on its instance.
#
# Runs as service account streamlit-app (no key file) with one permission: Secret Accessor on $APP_KEY_SECRET.
# No Cloud SQL, no bucket. The secret is pinned to its newest ENABLED version, not `latest`, and reaches the
# container as a read-only file (secret volume), never as an env var or in the image. APP_PUBLIC=1 adds an
# allUsers Run Invoker binding on this one service, which needs run.services.setIamPolicy: run as project Owner.
set -euo pipefail
cd "$(dirname "$0")/../.."

if [ -f .env ]; then set -a; . ./.env; set +a; fi
: "${GCP_PROJECT_ID:?set GCP_PROJECT_ID}"
: "${SNOWFLAKE_ACCOUNT:?set SNOWFLAKE_ACCOUNT (account identifier, as in connections.toml)}"
REGION="${GCP_REGION:-us-central1}"
P=(--project="$GCP_PROJECT_ID")
REPO=team6
SERVICE=insiders-app
SA_NAME=streamlit-app
SA="$SA_NAME@$GCP_PROJECT_ID.iam.gserviceaccount.com"
KEY_SECRET="${APP_KEY_SECRET:-snowflake-app-key}"
KEY_MOUNT=/secrets/snowflake/rsa_key.p8
SF_USER="${APP_SNOWFLAKE_USER:-SVC_STREAMLIT_APP}"
case "${APP_PUBLIC:-1}" in
  1) AUTH=--allow-unauthenticated ;;
  0) AUTH=--no-allow-unauthenticated ;;
  *) echo "APP_PUBLIC must be 1 or 0, got ${APP_PUBLIC}" >&2; exit 1 ;;
esac
IMAGE="$REGION-docker.pkg.dev/$GCP_PROJECT_ID/$REPO/insiders-app:$(date -u +%Y%m%d-%H%M%S)"

echo "== secret present?"
gcloud secrets describe "$KEY_SECRET" "${P[@]}" >/dev/null 2>&1 ||
  { echo "Secret $KEY_SECRET does not exist. deploy/app/README.md, step 3, puts the private key there." >&2; exit 1; }

echo "== APIs"
gcloud services enable run.googleapis.com artifactregistry.googleapis.com cloudbuild.googleapis.com \
  secretmanager.googleapis.com "${P[@]}"

echo "== Artifact Registry"
gcloud artifacts repositories describe "$REPO" --location="$REGION" "${P[@]}" >/dev/null 2>&1 ||
  gcloud artifacts repositories create "$REPO" --repository-format=docker --location="$REGION" "${P[@]}"

echo "== service account"
gcloud iam service-accounts describe "$SA" "${P[@]}" >/dev/null 2>&1 ||
  gcloud iam service-accounts create "$SA_NAME" --display-name="CLO-80 Streamlit app" "${P[@]}"
gcloud secrets add-iam-policy-binding "$KEY_SECRET" --member="serviceAccount:$SA" \
  --role=roles/secretmanager.secretAccessor "${P[@]}" >/dev/null

KEY_VERSION=$(gcloud secrets versions list "$KEY_SECRET" "${P[@]}" --filter="state=ENABLED" --sort-by=~createTime \
  --limit=1 --format="value(name)" | awk -F/ '{print $NF}')
: "${KEY_VERSION:?no enabled version of $KEY_SECRET}"

echo "== build $IMAGE"
gcloud builds submit --region="$REGION" --config deploy/app/cloudbuild.yaml --substitutions=_IMAGE="$IMAGE" "${P[@]}" .

# `gcloud run deploy` is the create-or-update command for services (there is no `services create`); the
# describe only decides what to print.
if gcloud run services describe "$SERVICE" --region="$REGION" "${P[@]}" >/dev/null 2>&1; then
  echo "== update $SERVICE (new revision)"
else
  echo "== create $SERVICE"
fi
gcloud run deploy "$SERVICE" --region="$REGION" "${P[@]}" --image="$IMAGE" --service-account="$SA" \
  --set-env-vars="SNOWFLAKE_ACCOUNT=$SNOWFLAKE_ACCOUNT,SNOWFLAKE_USER=$SF_USER,SNOWFLAKE_ROLE=AGENT,SNOWFLAKE_WAREHOUSE=TEAM6_WH,SNOWFLAKE_PRIVATE_KEY_FILE=$KEY_MOUNT" \
  --set-secrets="$KEY_MOUNT=$KEY_SECRET:$KEY_VERSION" \
  --port=8080 --cpu=1 --memory=1Gi --min-instances=0 --max-instances=1 --concurrency=80 \
  --timeout=3600 --session-affinity --cpu-boost --ingress=all "$AUTH"

echo "== done. URL:"
gcloud run services describe "$SERVICE" --region="$REGION" "${P[@]}" --format="value(status.url)"
