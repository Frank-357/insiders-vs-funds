"""deploy/: the images contain what the code imports and nothing secret; the scripts keep their promises.

Offline checks only (no Docker, no gcloud): Dockerfile COPY lists against the import graph, requirements
against third-party imports, secret pinning and scale settings in the deploy scripts, the Snowflake drafts.
"""
import ast
import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

# import name -> requirement name, for imports whose package is named differently or comes with another one
PROVIDED_BY = {"yaml": "pyyaml", "snowflake": "snowflake-connector-python", "altair": "streamlit",
               "google": "google-cloud-storage"}
# Imported somewhere in the image's module closure, but only on a path the image never runs.
# ingestion/recon/form4_three_way.py imports snowflake.connector inside its own CLI main() (--connection);
# the poller image only calls its checks / db_side / file_values (ingestion/form4/load_dataset.py quarter_recon).
NOT_RUN_IN_IMAGE = {"deploy/poller/Dockerfile": {"snowflake"}}


def copied_files(dockerfile: str) -> set[str]:
    """Repo paths a Dockerfile COPYs (the last word of a COPY is the destination; globs expanded)."""
    text = (ROOT / dockerfile).read_text(encoding="utf-8").replace("\\\n", " ")
    out = set()
    for line in text.splitlines():
        words = line.split()
        if words and words[0] == "COPY":
            for w in words[1:-1]:
                if w.startswith("--"):
                    continue
                if "*" in w:
                    out.update(str(p.relative_to(ROOT)) for p in ROOT.glob(w) if p.is_file())
                else:
                    out.add(w)
    return out


def requirements(path: str) -> set[str]:
    names = set()
    for line in (ROOT / path).read_text(encoding="utf-8").splitlines():
        line = line.split("#")[0].strip()
        if line:
            names.add(re.split(r"[\[<>=!~ ]", line, maxsplit=1)[0].lower())
    return names


def imports(path: Path) -> set[str]:
    """Absolute module names imported anywhere in the file (also inside functions)."""
    mods = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            mods.update(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            mods.add(node.module)
    return mods


def ingestion_closure(entry: str) -> set[str]:
    """The ingestion.* module files an entry module needs, following imports (packages' __init__ included)."""
    need, todo = set(), [entry]
    while todo:
        mod = todo.pop()
        parts = mod.split(".")
        for i in range(1, len(parts)):
            need.add("/".join(parts[:i]) + "/__init__.py")
        f = "/".join(parts) + ".py"
        if f in need:
            continue
        need.add(f)
        todo += [m for m in imports(ROOT / f) if m.split(".")[0] == "ingestion" and (ROOT / (m.replace(".", "/") + ".py")).exists()]
    return need


# app/'s own modules (the pages import them by bare name: db, queries, data_checks, ...).
APP_MODULES = {p.stem for p in (ROOT / "app").glob("*.py")}


def third_party(files) -> set[str]:
    local = {"ingestion"} | APP_MODULES
    tops = {m.split(".")[0] for f in files for m in imports(ROOT / f)}
    return {t for t in tops if t not in sys.stdlib_module_names and t not in local}


# ---------------------------------------------------------------- images

def test_app_image_copies_every_app_module_and_no_tests():
    copied = copied_files("deploy/app/Dockerfile")
    app_py = {str(p.relative_to(ROOT)) for p in (ROOT / "app").glob("*.py")} | \
             {str(p.relative_to(ROOT)) for p in (ROOT / "app" / "pages").glob("*.py")}
    assert {c for c in copied if c.endswith(".py")} == app_py
    assert "config/signals.yaml" in copied            # app/queries.py reads it (AGENT cannot read OPS)
    assert not [c for c in copied if "tests" in c or "secrets" in c or c.startswith(".")]
    for c in copied:
        assert (ROOT / c).exists(), c


def test_app_requirements_cover_its_imports():
    copied = [c for c in copied_files("deploy/app/Dockerfile") if c.endswith(".py")]
    reqs = requirements("deploy/app/requirements.txt")
    missing = {m for m in third_party(copied) if PROVIDED_BY.get(m, m) not in reqs}
    assert not missing


@pytest.mark.parametrize("dockerfile,entries,reqs", [
    ("deploy/sync/Dockerfile", ["ingestion.sync.cloudsql_to_snowflake"], "deploy/sync/requirements.txt"),
    ("deploy/poller/Dockerfile", ["ingestion.form4.poll", "ingestion.form4.load_dataset"],
     "deploy/poller/requirements.txt"),
])
def test_job_image_copies_what_its_modules_import(dockerfile, entries, reqs):
    need = set().union(*(ingestion_closure(e) for e in entries))
    copied = copied_files(dockerfile)
    assert need <= copied, sorted(need - copied)
    missing = {m for m in third_party(need) if PROVIDED_BY.get(m, m) not in requirements(reqs)}
    assert not missing - NOT_RUN_IN_IMAGE.get(dockerfile, set())


def test_sync_image_has_no_connections_toml_and_runs_the_sync():
    text = (ROOT / "deploy/sync/Dockerfile").read_text(encoding="utf-8")
    assert "connections.toml" not in copied_files("deploy/sync/Dockerfile")
    assert 'CMD ["-m", "ingestion.sync.cloudsql_to_snowflake"]' in text
    assert "snowflake-connector-python[pandas]" in (ROOT / "deploy/sync/requirements.txt").read_text()


# System users already in the Debian base image (python:3.12-slim; base-passwd and apt). `useradd sync` failed
# on 2026-12-06 with "user 'sync' already exists" (CLO-127); the offline tests never built the image.
DEBIAN_SYSTEM_USERS = {"root", "daemon", "bin", "sys", "sync", "games", "man", "lp", "mail", "news", "uucp",
                       "proxy", "www-data", "backup", "list", "irc", "gnats", "nobody", "_apt",
                       "systemd-network", "systemd-timesync", "messagebus"}
DOCKERFILES = ["deploy/poller/Dockerfile", "deploy/sync/Dockerfile", "deploy/app/Dockerfile"]


@pytest.mark.parametrize("dockerfile", DOCKERFILES)
def test_image_user_is_not_a_debian_system_user(dockerfile):
    text = (ROOT / dockerfile).read_text(encoding="utf-8")
    added = re.findall(r"^RUN useradd\b.*?(\S+)\s*$", text, re.M)
    assert len(added) == 1, added
    assert added[0] not in DEBIAN_SYSTEM_USERS, added[0]
    assert re.findall(r"^USER\s+(\S+)\s*$", text, re.M) == added      # runs as the user it made, not root


def test_dockerignore_has_the_gitignore_secret_patterns():
    ignored = set((ROOT / ".dockerignore").read_text(encoding="utf-8").split())
    for pattern in (".env", "*.pem", "*.p8", "*.key", "connections.toml", ".streamlit/secrets.toml",
                    "service-account*.json"):
        assert pattern in ignored, pattern


# ---------------------------------------------------------------- deploy scripts

SCRIPTS = ["deploy/poller/deploy.sh", "deploy/sync/deploy.sh", "deploy/app/deploy.sh"]


@pytest.mark.parametrize("script", SCRIPTS)
def test_script_parses_and_pins_secrets(script):
    subprocess.run(["bash", "-n", str(ROOT / script)], check=True)
    text = (ROOT / script).read_text(encoding="utf-8")
    assert "set -euo pipefail" in text
    assert ":latest" not in text and "versions access" not in text     # pinned versions; never read a secret
    assert "--set-secrets=" in text
    assert "keys/create" not in text and "service-accounts keys" not in text   # no SA key files


def test_sync_job_mounts_the_key_as_a_file_and_is_not_scheduled_by_default():
    text = (ROOT / "deploy/sync/deploy.sh").read_text(encoding="utf-8")
    assert "$KEY_MOUNT=$KEY_SECRET:$KEY_VERSION" in text                # volume mount, not an env var
    assert "SNOWFLAKE_PRIVATE_KEY_FILE=$KEY_MOUNT" in text
    assert "--set-cloudsql-instances=" in text and "CLOUDSQL_SOCKET=/cloudsql/" in text
    assert 'SCHEDULE="${SYNC_SCHEDULE:-}"' in text
    assert "jobs execute" not in text.replace('echo "gcloud run jobs execute', "")   # deploy does not run it


def test_app_service_scales_to_zero_with_one_instance_and_read_only_role():
    text = (ROOT / "deploy/app/deploy.sh").read_text(encoding="utf-8")
    for flag in ("--min-instances=0", "--max-instances=1", "--timeout=3600", "--session-affinity"):
        assert flag in text, flag
    assert "SNOWFLAKE_ROLE=AGENT" in text
    assert "--set-cloudsql-instances" not in text                       # the app does not touch Cloud SQL
    assert "$KEY_MOUNT=$KEY_SECRET:$KEY_VERSION" in text


def test_poller_jobs_get_512mi_and_load_dataset_keeps_load_memory():
    text = (ROOT / "deploy/poller/deploy.sh").read_text(encoding="utf-8")
    assert "memory=${5:-512Mi}" in text
    assert re.search(r'job form4-load-dataset .*"\$LOAD_TASKS" "\$LOAD_MEMORY"', text)
    assert 'LOAD_MEMORY="${LOAD_MEMORY:-2Gi}"' in text


def test_docs_do_not_create_secrets_with_automatic_replication():
    # The organization policy constraints/gcp.resourceLocations rejects automatic (= global) replication
    # (2026-12-06, CLO-127); secrets go to one region, like cloudsql-app-pw (cloudsql/setup_instance.sh).
    tracked = subprocess.run(["git", "ls-files"], cwd=ROOT, capture_output=True, text=True, check=True).stdout
    hits = []
    for name in tracked.splitlines():
        if not name.endswith((".md", ".sh", ".py", ".yaml", ".yml", ".txt")) or name.startswith("deploy/tests/"):
            continue
        path = ROOT / name
        if not path.is_file():
            continue
        text = path.read_text(encoding="utf-8", errors="ignore").replace("\\\n", " ")
        for line in text.splitlines():
            if "gcloud secrets create" in line:
                if "automatic" in line or "--locations=" not in line:
                    hits.append(f"{name}: {line.strip()}")
    assert not hits, hits


# ---------------------------------------------------------------- Snowflake drafts

@pytest.mark.parametrize("sql", ["deploy/sync/snowflake_service_user.sql", "deploy/app/snowflake_service_user.sql"])
def test_service_user_drafts(sql):
    text = (ROOT / sql).read_text(encoding="utf-8")
    assert "2026-12-06 已用 SECURITYADMIN 跑过" in text and "DRAFT" not in text   # run once on 12/6 (CLO-127)
    assert "RSA_PUBLIC_KEY = '<% PUBLIC_KEY %>'" in text                 # the key comes in with -D
    assert "TYPE = SERVICE" in text and "DEFAULT_SECONDARY_ROLES = ()" in text
    assert "PASSWORD" not in text.replace("has_password", "")
    assert "-----BEGIN" not in text and "MII" not in text                # no key pasted in


def test_sync_role_covers_every_table_the_sync_writes():
    from ingestion.sync import cloudsql_to_snowflake as S

    text = (ROOT / "deploy/sync/snowflake_service_user.sql").read_text(encoding="utf-8")
    for target, _, _ in S.TABLES.values():
        assert f"GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE INSIDERS.RAW.{target} TO ROLE CLOUDSQL_SYNC;" in text
    assert "GRANT SELECT, INSERT ON TABLE INSIDERS.OPS.CLOUDSQL_SYNC_RUN TO ROLE CLOUDSQL_SYNC;" in text
    statements = "\n".join(l for l in text.splitlines() if not l.lstrip().startswith("--"))
    assert "STAGING" not in statements and "MART" not in statements


def test_app_reads_only_mart():
    # Every module and page the image carries: the service user has only AGENT, which reads MART only
    # (the Data checks page reads OPS.RECON_CHECK through MART.RECON_CHECK_V).
    app_py = [p for p in (ROOT / "app").glob("*.py")] + [p for p in (ROOT / "app" / "pages").glob("*.py")]
    sql_text = "\n".join(p.read_text(encoding="utf-8") for p in app_py)
    tables = set(re.findall(r"INSIDERS\.([A-Z_]+)\.", sql_text))
    assert tables == {"MART"}
    assert "INSIDERS.MART.RECON_CHECK_V" in sql_text
    user_sql = (ROOT / "deploy/app/snowflake_service_user.sql").read_text(encoding="utf-8")
    assert "GRANT ROLE AGENT TO USER SVC_STREAMLIT_APP;" in user_sql
    statements = "\n".join(l for l in user_sql.splitlines() if not l.lstrip().startswith("--"))
    assert "CREATE ROLE" not in statements                                  # no separate app role
    assert not re.search(r"^\s*GRANT\b.*\bTO ROLE\b", statements, re.M)    # AGENT gets nothing new
