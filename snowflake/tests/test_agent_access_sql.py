"""CLO-85: static checks on snowflake/14_agent_access.sql (who may use the read-only AGENT role).

The file is run by an admin, not by CI, so these pin what can be read from the text: it creates no
role, its only grant is AGENT to the user given with -D, no user name is written in it, and its
check on AGENT's privileges allows nothing but USAGE and SELECT on MART.
"""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SQL = (ROOT / "snowflake" / "14_agent_access.sql").read_text(encoding="utf-8")
CODE = "\n".join(line.split("--", 1)[0] for line in SQL.splitlines())
STATEMENTS = [s.strip() for s in CODE.split(";") if s.strip()]


def test_only_grant_is_agent_to_the_templated_user():
    grants = [s for s in STATEMENTS if s.upper().startswith("GRANT")]
    assert grants == ["GRANT ROLE AGENT TO USER <% AGENT_USER %>"]


def test_creates_alters_or_revokes_nothing():
    assert not re.search(r"\b(CREATE|ALTER|DROP|REVOKE|INSERT|UPDATE|DELETE|MERGE)\b", CODE, re.I)


def test_no_user_name_is_written():
    users = re.findall(r"\bUSER\s+(\S+)", CODE, re.I)
    assert users and set(users) == {"<%"}, users


def test_statements_are_grants_shows_and_selects():
    for statement in STATEMENTS:
        assert statement.split()[0].upper() in {"USE", "GRANT", "SHOW", "SELECT"}, statement[:60]


def test_privilege_check_allows_only_usage_and_select_on_mart():
    check = next(s for s in STATEMENTS if "RESULT_SCAN" in s and '"granted_on"' in s)
    allowed = re.findall(r"\"privilege\" = '(\w+)'", check)
    assert set(allowed) == {"USAGE", "SELECT"}
    assert "'INSIDERS.MART'" in check and "'INSIDERS.MART.%'" in check
