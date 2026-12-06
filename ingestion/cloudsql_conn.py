"""Open a pymysql connection to Cloud SQL `ops` (shared by ingestion/form4/poll.py and ingestion/sync/).

CLOUDSQL_SOCKET (Cloud Run: /cloudsql/<connection name>) or CLOUDSQL_HOST / CLOUDSQL_PORT (Auth Proxy
locally, default 127.0.0.1:3306); CLOUDSQL_USER (default app), CLOUDSQL_DB (default ops). CLOUDSQL_PASSWORD
is injected by Cloud Run from Secret Manager; locally leave it empty and it is read from Secret Manager the
same way as cloudsql/check_connection.py (inside this process, never printed).
"""
import importlib.util
import os
from pathlib import Path


def _password() -> str:
    pw = os.environ.get("CLOUDSQL_PASSWORD")
    if pw:
        return pw.strip()
    p = Path(__file__).resolve().parents[1] / "cloudsql" / "check_connection.py"
    spec = importlib.util.spec_from_file_location("check_connection", p)
    cc = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(cc)
    return cc.password().strip()


def connect():
    import pymysql

    kw = dict(user=os.environ.get("CLOUDSQL_USER", "app"), password=_password(),
              database=os.environ.get("CLOUDSQL_DB", "ops"), charset="utf8mb4", connect_timeout=15, autocommit=False)
    if os.environ.get("CLOUDSQL_SOCKET"):
        return pymysql.connect(unix_socket=os.environ["CLOUDSQL_SOCKET"], **kw)
    return pymysql.connect(host=os.environ.get("CLOUDSQL_HOST", "127.0.0.1"),
                           port=int(os.environ.get("CLOUDSQL_PORT", "3306")), **kw)
