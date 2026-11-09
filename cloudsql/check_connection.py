"""CLO-45: check you can reach the team Cloud SQL database through the Auth Proxy.

1. Start the proxy in another terminal (uses your gcloud login):
       cloud-sql-proxy --gcloud-auth <CLOUDSQL_INSTANCE>
   CLOUDSQL_INSTANCE is the connection name  <project>:<region>:team6-ops  (see docs/setup.md).
2. python cloudsql/check_connection.py

User comes from CLOUDSQL_USER (default `app`). Leave CLOUDSQL_PASSWORD empty: the password
is read from Secret Manager (`cloudsql-app-pw`, newest *enabled* version) with your gcloud
login, inside this process, and never printed. Needs the Secret Accessor role (CLO-45).
Don't read the secret by hand with `gcloud secrets versions access`: that prints it.
"""
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pymysql

ROOT = Path(__file__).resolve().parents[1]


def load_env():
    env = ROOT / ".env"
    if env.exists():
        for line in env.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                v = v.strip().strip('"').strip("'")
                if v:
                    os.environ.setdefault(k.strip(), v)


def password() -> str:
    pw = os.environ.get("CLOUDSQL_PASSWORD")
    if pw:
        return pw
    gcloud = shutil.which("gcloud") or shutil.which("gcloud.cmd")
    project = os.environ.get("GCP_PROJECT_ID")
    if not gcloud or not project:
        sys.exit("Set CLOUDSQL_PASSWORD, or GCP_PROJECT_ID + gcloud login to read Secret Manager")
    # Newest ENABLED version, not the `latest` alias: setup_instance.sh disables a version
    # whose password never reached the database, and that must not be picked up.
    ver = subprocess.run([gcloud, "secrets", "versions", "list", "cloudsql-app-pw", f"--project={project}",
                          "--filter=state=ENABLED", "--sort-by=~createTime", "--limit=1",
                          "--format=value(name)"], capture_output=True, text=True)
    version = ver.stdout.strip().rsplit("/", 1)[-1]
    if ver.returncode != 0 or not version:
        sys.exit("no enabled version of secret cloudsql-app-pw: " + ver.stderr.strip()[-300:])
    out = subprocess.run([gcloud, "secrets", "versions", "access", version, "--secret=cloudsql-app-pw",
                          f"--project={project}"], capture_output=True, text=True)
    if out.returncode != 0:
        sys.exit("could not read secret cloudsql-app-pw: " + out.stderr.strip()[-300:])
    return out.stdout


def main():
    load_env()
    conn = pymysql.connect(host=os.environ.get("CLOUDSQL_HOST", "127.0.0.1"),
                           port=int(os.environ.get("CLOUDSQL_PORT", "3306")),
                           user=os.environ.get("CLOUDSQL_USER", "app"), password=password(),
                           database=os.environ.get("CLOUDSQL_DB", "ops"), connect_timeout=15)
    with conn.cursor() as cur:
        cur.execute("SELECT 1, VERSION(), CURRENT_USER(), DATABASE()")
        one, version, user, db = cur.fetchone()
    conn.close()
    print(f"SELECT 1 -> {one} | MySQL {version} | user {user} | database {db}")


if __name__ == "__main__":
    main()
