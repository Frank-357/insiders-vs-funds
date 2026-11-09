#!/usr/bin/env bash
# CLO-45 · P4-1: create the team Cloud SQL instance, database and `app` user.
# Re-runnable: each step is skipped if the resource already exists.
#
#   GCP_PROJECT_ID=... GCP_REGION=us-central1 bash cloudsql/setup_instance.sh
#
# Spec decided in CLO-23: MySQL 8.0, db-custom-2-7680 (2 vCPU / 7.5 GB), 20 GB,
# always on (the live Form 4 poller writes to it). Connect only through the Cloud SQL
# Auth Proxy; never add 0.0.0.0/0 to authorized networks.
#
# The `app` password is generated here, stored in Secret Manager (secret
# `cloudsql-app-pw`) and never printed. Do not read it by hand: that prints it in the
# terminal (and into the transcript when Claude runs it). Leave CLOUDSQL_PASSWORD empty;
# cloudsql/check_connection.py and the loaders read the secret themselves.
set -euo pipefail

: "${GCP_PROJECT_ID:?set GCP_PROJECT_ID (value in Linear CLO-27)}"
REGION="${GCP_REGION:-us-central1}"
INSTANCE="${CLOUDSQL_INSTANCE_NAME:-team6-ops}"
TIER="${CLOUDSQL_TIER:-db-custom-2-7680}"
DB=ops
SECRET=cloudsql-app-pw
P=(--project="$GCP_PROJECT_ID")

if gcloud sql instances describe "$INSTANCE" "${P[@]}" >/dev/null 2>&1; then
  echo "instance $INSTANCE exists"
else
  gcloud sql instances create "$INSTANCE" "${P[@]}" \
    --database-version=MYSQL_8_0 --edition=ENTERPRISE --tier="$TIER" \
    --region="$REGION" --storage-size=20GB
fi

if gcloud sql databases describe "$DB" --instance="$INSTANCE" "${P[@]}" >/dev/null 2>&1; then
  echo "database $DB exists"
else
  gcloud sql databases create "$DB" --instance="$INSTANCE" "${P[@]}"
fi

store_secret() {  # stdin -> new secret version; prints the version's resource name.
  # Org policy allows only regional resources, so the secret must be user-managed in
  # $REGION ("automatic" replication = global and is rejected).
  if ! gcloud secrets describe "$SECRET" "${P[@]}" >/dev/null 2>&1; then
    gcloud secrets create "$SECRET" --replication-policy=user-managed --locations="$REGION" \
      "${P[@]}" >/dev/null
  fi
  gcloud secrets versions add "$SECRET" --data-file=- "${P[@]}" --format="value(name)"
}

# Python for the password generator: python3 (Mac/Linux), else python (Windows).
PY=""
for c in python3 python; do
  if command -v "$c" >/dev/null 2>&1 && "$c" -c 'import secrets' >/dev/null 2>&1; then PY="$c"; break; fi
done

user_exists=$(gcloud sql users list --instance="$INSTANCE" "${P[@]}" --format="value(name)" | grep -cx app || true)
secret_exists=$(gcloud secrets versions list "$SECRET" "${P[@]}" --filter="state=ENABLED" --format="value(name)" 2>/dev/null | head -1 || true)
if [ "$user_exists" = 1 ] && [ -n "$secret_exists" ]; then
  echo "user app exists (password in Secret Manager: $SECRET)"
else
  : "${PY:?need python3 or python to generate the password}"
  PW="$("$PY" -c 'import secrets; print(secrets.token_urlsafe(24))')"
  # Store first, then set the password, so a failure never leaves a password nobody has.
  VERSION="$(printf '%s' "$PW" | store_secret)"
  if [ "$user_exists" = 1 ]; then action=(set-password); else action=(create); fi
  if ! gcloud sql users "${action[@]}" app --instance="$INSTANCE" --host=% --password="$PW" "${P[@]}" >/dev/null; then
    # The new version holds a password the database never got. Disable it so the
    # secret keeps pointing at the real one, and a re-run starts over cleanly.
    unset PW
    gcloud secrets versions disable "${VERSION##*/}" --secret="$SECRET" "${P[@]}" >/dev/null || true
    echo "ERROR: 'gcloud sql users ${action[*]}' failed; disabled secret version ${VERSION##*/}" >&2
    exit 1
  fi
  unset PW
  echo "user app ready; password stored in Secret Manager ($SECRET, $REGION, version ${VERSION##*/})"
fi

gcloud sql instances describe "$INSTANCE" "${P[@]}" \
  --format="table(name,databaseVersion,settings.tier,settings.dataDiskSizeGb,settings.activationPolicy,state,connectionName)"
