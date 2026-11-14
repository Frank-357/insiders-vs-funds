"""Snowflake access for the app (CLO-80).

Every page reads Snowflake through run_query(), so moving the app between local runs,
Streamlit in Snowflake and Cloud Run only touches this file and the secrets, not the pages.

st.connection("snowflake") picks the connection by itself:
  * Streamlit in Snowflake: the app's own session, no secrets needed.
  * Local or Cloud Run: [connections.snowflake] in .streamlit/secrets.toml
    (template: .streamlit/secrets.toml.example; the real file is git-ignored).
"""

import pandas as pd
import streamlit as st

# Results are cached per SQL string; after MART is rebuilt the page catches up within this time.
CACHE_TTL_SECONDS = 600


def run_query(sql: str) -> pd.DataFrame:
    """Run a read-only query; column names come back lower case (Snowflake returns them upper case)."""
    df = st.connection("snowflake").query(sql, ttl=CACHE_TTL_SECONDS, show_spinner=False)
    return df.rename(columns=str.lower)
