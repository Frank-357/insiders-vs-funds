"""Offline tests for scripts/run_snowflake.sh (CLO-91): a fake `snow` on PATH records what it got.

No Snowflake connection is used. Runs in CI with the rest of pytest; skipped where there is no bash.
"""
import os
import shutil
import stat
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "run_snowflake.sh"

pytestmark = pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash")

FAKE_SNOW = """#!/usr/bin/env bash
printf '%s\\n' "$@" > "$FAKE_DIR/args"
cat > "$FAKE_DIR/stdin"
"""


@pytest.fixture
def fake(tmp_path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    snow = bin_dir / "snow"
    snow.write_text(FAKE_SNOW)
    snow.chmod(snow.stat().st_mode | stat.S_IXUSR)
    env = {k: v for k, v in os.environ.items() if k != "SNOWFLAKE_DEFAULT_CONNECTION_NAME"}
    env["PATH"] = f"{bin_dir}{os.pathsep}{env.get('PATH', '')}"
    env["FAKE_DIR"] = str(tmp_path)
    return tmp_path, env


def run(args, env, cwd=ROOT):
    return subprocess.run(["bash", str(SCRIPT), *args], env=env, cwd=cwd,
                          capture_output=True, text=True)


def test_prepends_secondary_roles_none_and_passes_options(fake):
    tmp, env = fake
    sql = tmp / "q.sql"
    sql.write_text("USE ROLE TRANSFORMER;\nSELECT 1;\n")
    env["SNOWFLAKE_DEFAULT_CONNECTION_NAME"] = "my_conn"
    r = run([str(sql), "-D", "QUARTER=2025Q3"], env)
    assert r.returncode == 0, r.stderr
    assert (tmp / "args").read_text().split("\n")[:5] == ["sql", "-c", "my_conn", "--stdin", "-D"]
    assert "QUARTER=2025Q3" in (tmp / "args").read_text()
    sent = (tmp / "stdin").read_text()
    assert sent.startswith("USE SECONDARY ROLES NONE;\nUSE ROLE TRANSFORMER;\n")
    assert sent.endswith("SELECT 1;\n")


def test_python_file_output_is_sent(fake):
    tmp, env = fake
    py = tmp / "gen.py"
    py.write_text("print('SELECT 42;')\n")
    env["SNOWFLAKE_DEFAULT_CONNECTION_NAME"] = "c"
    env["PYTHON"] = shutil.which("python3") or "python3"
    r = run([str(py)], env)
    assert r.returncode == 0, r.stderr
    assert (tmp / "stdin").read_text() == "USE SECONDARY ROLES NONE;\nSELECT 42;\n"


def test_failing_python_file_sends_nothing(fake):
    tmp, env = fake
    py = tmp / "bad.py"
    py.write_text("print('SELECT 1;')\nraise SystemExit(3)\n")
    env["SNOWFLAKE_DEFAULT_CONNECTION_NAME"] = "c"
    env["PYTHON"] = shutil.which("python3") or "python3"
    r = run([str(py)], env)
    assert r.returncode != 0
    assert not (tmp / "stdin").exists()


def test_no_connection_name_stops_before_snow(fake, tmp_path_factory):
    tmp, env = fake
    sql = tmp / "q.sql"
    sql.write_text("SELECT 1;\n")
    # Copy the script into an empty "repo" so a real .env in the checkout is not read.
    repo = tmp_path_factory.mktemp("repo")
    (repo / "scripts").mkdir()
    shutil.copy(SCRIPT, repo / "scripts" / "run_snowflake.sh")
    r = subprocess.run(["bash", str(repo / "scripts" / "run_snowflake.sh"), str(sql)],
                       env=env, capture_output=True, text=True)
    assert r.returncode == 2
    assert "SNOWFLAKE_DEFAULT_CONNECTION_NAME" in r.stderr
    assert not (tmp / "args").exists()


def test_connection_name_read_from_dotenv_only_that_line(fake, tmp_path_factory):
    tmp, env = fake
    sql = tmp / "q.sql"
    sql.write_text("SELECT 1;\n")
    repo = tmp_path_factory.mktemp("repo")
    (repo / "scripts").mkdir()
    shutil.copy(SCRIPT, repo / "scripts" / "run_snowflake.sh")
    (repo / ".env").write_text('OTHER=x\nSNOWFLAKE_DEFAULT_CONNECTION_NAME="from_env_file"  # mine\n')
    r = subprocess.run(["bash", str(repo / "scripts" / "run_snowflake.sh"), str(sql)],
                       env=env, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    assert (tmp / "args").read_text().split("\n")[:3] == ["sql", "-c", "from_env_file"]


def test_dry_run_runs_nothing(fake):
    tmp, env = fake
    env["SNOWFLAKE_DEFAULT_CONNECTION_NAME"] = "c"
    r = run(["--dry-run", "snowflake/15_data_tests.sql"], env)
    assert r.returncode == 0, r.stderr
    assert "snow sql -c c --stdin" in r.stdout
    assert "| USE SECONDARY ROLES NONE;" in r.stdout
    assert not (tmp / "args").exists()


def test_missing_file_and_wrong_type(fake):
    tmp, env = fake
    env["SNOWFLAKE_DEFAULT_CONNECTION_NAME"] = "c"
    assert run(["snowflake/no_such_file.sql"], env).returncode == 2
    other = tmp / "x.txt"
    other.write_text("SELECT 1;")
    assert run([str(other)], env).returncode == 2
