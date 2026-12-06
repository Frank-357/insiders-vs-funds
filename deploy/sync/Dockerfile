# CLO-47: Cloud SQL -> Snowflake sync image (Cloud Run Job cloudsql-sync). Build context = repo root:
#   gcloud builds submit --region=$GCP_REGION --config deploy/sync/cloudbuild.yaml .
# No connections.toml and no key in the image: the job gets the Snowflake private key as a Secret Manager
# file mount and the rest as environment variables (deploy/sync/deploy.sh, ingestion/sync/cloudsql_to_snowflake.py).
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
WORKDIR /app

COPY deploy/sync/requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir -r /tmp/requirements.txt

# Only what the job imports; no .env, no keys (see .dockerignore at the repo root).
COPY ingestion/__init__.py ingestion/cloudsql_conn.py ingestion/
COPY ingestion/sync/__init__.py ingestion/sync/cloudsql_to_snowflake.py ingestion/sync/

# Not "sync": Debian (the python:3.12-slim base) already has a system user sync (uid 4); useradd fails.
RUN useradd --create-home syncjob
USER syncjob

ENTRYPOINT ["python"]
CMD ["-m", "ingestion.sync.cloudsql_to_snowflake"]
