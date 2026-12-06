# CLO-43: live Form 4 poller image (Cloud Run Jobs). Build context = repo root:
#   gcloud builds submit --region=$GCP_REGION --config deploy/poller/cloudbuild.yaml .
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
WORKDIR /app

COPY deploy/poller/requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir -r /tmp/requirements.txt

# Only what the jobs import; no .env, no data (see .dockerignore at the repo root).
COPY ingestion/__init__.py ingestion/sec_http.py ingestion/cloudsql_conn.py ingestion/
COPY ingestion/form4/__init__.py ingestion/form4/parser.py ingestion/form4/load.py ingestion/form4/poll.py \
     ingestion/form4/load_dataset.py ingestion/form4/
# load_dataset --quarters reconciles each quarter against its zip (CLO-114, CLO-68)
COPY ingestion/recon/__init__.py ingestion/recon/form4_three_way.py ingestion/recon/

RUN useradd --create-home poller
USER poller

# Each job passes its module as args (deploy.sh): -m ingestion.form4.poll | -m ingestion.form4.load_dataset
ENTRYPOINT ["python"]
CMD ["-m", "ingestion.form4.poll"]
