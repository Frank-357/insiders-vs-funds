# CLO-80: the Streamlit app (app/) on Cloud Run. Build context = repo root:
#   gcloud builds submit --region=$GCP_REGION --config deploy/app/cloudbuild.yaml .
# No .env, no secrets.toml, no key in the image: Snowflake is reached with a key pair whose private key is a
# Secret Manager file mount, the rest are environment variables (app/db.py, deploy/app/deploy.sh).
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PORT=8080
WORKDIR /srv

COPY deploy/app/requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir -r /tmp/requirements.txt

# Only the app's own modules and pages (a page added later comes along; app/tests/ and .streamlit/ do not),
# and config/signals.yaml (app/queries.py reads it; AGENT cannot read OPS.SIGNAL_CONFIG).
# deploy/tests/test_deploy_files.py checks these against app/'s imports.
COPY app/*.py app/
COPY app/pages/*.py app/pages/
COPY config/signals.yaml config/

RUN useradd --create-home streamlit
USER streamlit

EXPOSE 8080
# Cloud Run sets PORT. Headless, no usage stats sent to Streamlit.
CMD ["sh", "-c", "exec python -m streamlit run app/streamlit_app.py --server.port=${PORT:-8080} --server.address=0.0.0.0 --server.headless=true --browser.gatherUsageStats=false"]
