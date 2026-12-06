"""app/db.py: which connection it opens (Cloud Run key pair vs. st.connection("snowflake")). No Snowflake."""
import pandas as pd
import pytest

import db

CLOUD_RUN_ENV = {"SNOWFLAKE_PRIVATE_KEY_FILE": "/secrets/snowflake/rsa_key.p8", "SNOWFLAKE_ACCOUNT": "acct",
                 "SNOWFLAKE_USER": "SVC_STREAMLIT_APP"}


def test_no_key_file_means_not_on_cloud_run():
    assert db.keypair_kwargs({}) is None
    assert db.keypair_kwargs({"SNOWFLAKE_ACCOUNT": "acct"}) is None


def test_cloud_run_key_pair_is_read_only_agent_by_default():
    kw = db.keypair_kwargs(CLOUD_RUN_ENV)
    assert kw == {"account": "acct", "user": "SVC_STREAMLIT_APP", "authenticator": "SNOWFLAKE_JWT",
                  "private_key_file": "/secrets/snowflake/rsa_key.p8", "role": "AGENT",
                  "warehouse": "TEAM6_WH", "database": "INSIDERS"}
    assert "password" not in kw and "private_key" not in kw     # only a path to the mounted file


def test_key_file_without_account_or_user_fails_loudly():
    with pytest.raises(RuntimeError, match="SNOWFLAKE_USER"):
        db.keypair_kwargs({"SNOWFLAKE_PRIVATE_KEY_FILE": "/k", "SNOWFLAKE_ACCOUNT": "a"})


class _Conn:
    def query(self, sql, ttl, show_spinner):
        assert ttl == db.CACHE_TTL_SECONDS and show_spinner is False
        return pd.DataFrame({"TICKER": ["AMZN"], "N_HOLDERS": [1]})


def _record_st_connection(monkeypatch):
    calls = []

    def fake(name, **kw):
        calls.append((name, kw))
        return _Conn()

    monkeypatch.setattr(db.st, "connection", fake)
    return calls


def test_local_run_uses_the_snowflake_secrets_entry(monkeypatch):
    for v in CLOUD_RUN_ENV:
        monkeypatch.delenv(v, raising=False)
    calls = _record_st_connection(monkeypatch)
    df = db.run_query("SELECT 1")
    assert calls == [("snowflake", {})]
    assert list(df.columns) == ["ticker", "n_holders"]


def test_cloud_run_uses_a_separately_named_key_pair_connection(monkeypatch):
    """Not the name "snowflake": with that name and no secrets.toml, Streamlit drops the keyword arguments."""
    for k, v in CLOUD_RUN_ENV.items():
        monkeypatch.setenv(k, v)
    calls = _record_st_connection(monkeypatch)
    db.run_query("SELECT 1")
    (name, kw), = calls
    assert name == db.KEYPAIR_CONNECTION_NAME != "snowflake"
    assert kw.pop("type") == "snowflake"
    assert kw == db.keypair_kwargs(CLOUD_RUN_ENV)
