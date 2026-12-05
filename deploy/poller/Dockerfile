# CLO-43: live Form 4 poller image (Cloud Run Job). Build context = repo root:
#   gcloud builds submit --region=$GCP_REGION --config deploy/poller/cloudbuild.yaml .
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
WORKDIR /app

COPY deploy/poller/requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir -r /tmp/requirements.txt

# Only what the poller imports; no .env, no data (see .dockerignore at the repo root).
COPY ingestion/__init__.py ingestion/sec_http.py ingestion/cloudsql_conn.py ingestion/
COPY ingestion/form4/__init__.py ingestion/form4/parser.py ingestion/form4/load.py ingestion/form4/poll.py ingestion/form4/

RUN useradd --create-home poller
USER poller

ENTRYPOINT ["python", "-m", "ingestion.form4.poll"]
