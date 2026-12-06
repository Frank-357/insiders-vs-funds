"""Snowflake access for the app (CLO-80).

Every page reads Snowflake through run_query(), so moving the app between local runs,
Streamlit in Snowflake and Cloud Run only touches this file and the secrets, not the pages.

Which connection:
  * Cloud Run (deploy/app/): SNOWFLAKE_PRIVATE_KEY_FILE is set. Key-pair login of the read-only
    service user (deploy/app/snowflake_service_user.sql): the private key is a Secret Manager secret
    mounted as a file; SNOWFLAKE_ACCOUNT, SNOWFLAKE_USER (SNOWFLAKE_ROLE default AGENT,
    SNOWFLAKE_WAREHOUSE default TEAM6_WH) are plain environment variables. No secrets.toml in the image.
  * Otherwise st.connection("snowflake") picks the connection by itself:
      - Streamlit in Snowflake: the app's own session, no secrets needed.
      - Local: [connections.snowflake] in .streamlit/secrets.toml
        (template: .streamlit/secrets.toml.example; the real file is git-ignored).
"""

import os

import pandas as pd
import streamlit as st

# Results are cached per SQL string; after MART is rebuilt the page catches up within this time.
CACHE_TTL_SECONDS = 600

# A name other than "snowflake": with that name and no secrets, Streamlit ignores keyword arguments
# and falls back to the default connection (checked in streamlit 1.47.0 and 1.68.0).
KEYPAIR_CONNECTION_NAME = "snowflake_keypair"


def keypair_kwargs(env) -> dict | None:
    """Connection arguments for the Cloud Run service user, or None when not on Cloud Run."""
    key_file = env.get("SNOWFLAKE_PRIVATE_KEY_FILE")
    if not key_file:
        return None
    missing = [v for v in ("SNOWFLAKE_ACCOUNT", "SNOWFLAKE_USER") if not env.get(v)]
    if missing:
        raise RuntimeError(f"SNOWFLAKE_PRIVATE_KEY_FILE is set but {', '.join(missing)} is not")
    return {"account": env["SNOWFLAKE_ACCOUNT"], "user": env["SNOWFLAKE_USER"],
            "authenticator": "SNOWFLAKE_JWT", "private_key_file": key_file,
            "role": env.get("SNOWFLAKE_ROLE") or "AGENT",
            "warehouse": env.get("SNOWFLAKE_WAREHOUSE") or "TEAM6_WH", "database": "INSIDERS"}


def connection():
    kw = keypair_kwargs(os.environ)
    if kw is None:
        return st.connection("snowflake")
    return st.connection(KEYPAIR_CONNECTION_NAME, type="snowflake", **kw)


def run_query(sql: str) -> pd.DataFrame:
    """Run a read-only query; column names come back lower case (Snowflake returns them upper case)."""
    df = connection().query(sql, ttl=CACHE_TTL_SECONDS, show_spinner=False)
    return df.rename(columns=str.lower)
