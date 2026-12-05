#!/usr/bin/env bash
# Run one file of snowflake/ with the Snowflake CLI, the way the team runs them (CLO-91).
#
#   scripts/run_snowflake.sh [--dry-run] <file> [snow sql options, e.g. -D "QUARTER=2025Q3"]
#
#   <file>  a .sql file, sent as is; or a .py file that prints SQL (snowflake/03_signal_config.py),
#           which is run first and its output sent.
#
# Connection: the entry of ~/.snowflake/connections.toml named by SNOWFLAKE_DEFAULT_CONNECTION_NAME
# (the same variable the snow CLI and mcp/server.py read; it is in .env.example). If the variable is not
# set in the environment, this script reads that one line from .env in the repo root, and nothing else
# from .env. The account, user and key stay in connections.toml; nothing here prints them.
# For the admin-only files (00_setup.sql, 14_agent_access.sql), name the admin connection for one run:
#   SNOWFLAKE_DEFAULT_CONNECTION_NAME=<admin_connection_name> scripts/run_snowflake.sh snowflake/14_agent_access.sql -D "AGENT_USER=<NAME>"
#
# Every run starts with USE SECONDARY ROLES NONE. A user's default secondary roles are ALL, and then a
# session that switches to TRANSFORMER still has the privileges of the user's other roles (ACCOUNTADMIN,
# say). With them turned off, a file runs with exactly the role it names in its USE ROLE line, so a run
# shows that the role is enough (rubric item 5, "runs from the repo").
#
# The SQL is written to a temporary file first and fed to `snow sql --stdin`, so a .py file that fails
# half-way sends nothing. -D values are rendered by the CLI as with -f. snow sql stops at the first
# error; the files that write keep their writes in one transaction, so nothing is committed then.
#
# --dry-run prints the connection name, the command and the first lines of what would be sent, and
# runs nothing (it does not need the snow CLI).
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PYTHON="${PYTHON:-}"
if [ -z "$PYTHON" ]; then
  if [ -x "$ROOT/.venv/bin/python" ]; then PYTHON="$ROOT/.venv/bin/python"; else PYTHON="python3"; fi
fi

usage() {
  sed -n '2,8p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//' >&2
  exit 2
}

DRY_RUN=0
if [ "${1:-}" = "--dry-run" ]; then DRY_RUN=1; shift; fi
[ $# -ge 1 ] || usage
case "$1" in -h|--help) usage ;; esac

FILE="$1"; shift
if [ ! -f "$FILE" ]; then
  echo "run_snowflake: no such file: $FILE" >&2
  exit 2
fi
case "$FILE" in
  *.sql|*.py) ;;
  *) echo "run_snowflake: expected a .sql or .py file: $FILE" >&2; exit 2 ;;
esac

CONN="${SNOWFLAKE_DEFAULT_CONNECTION_NAME:-}"
if [ -z "$CONN" ] && [ -f "$ROOT/.env" ]; then
  # Only this one variable; strip optional quotes and a trailing comment.
  CONN="$(sed -n 's/^[[:space:]]*SNOWFLAKE_DEFAULT_CONNECTION_NAME[[:space:]]*=[[:space:]]*//p' "$ROOT/.env" \
          | tail -n 1 | sed -e 's/[[:space:]]#.*$//' -e 's/[[:space:]]*$//' -e 's/^["'\'']//' -e 's/["'\'']$//')"
fi
if [ -z "$CONN" ]; then
  echo "run_snowflake: set SNOWFLAKE_DEFAULT_CONNECTION_NAME to the name of your entry in" >&2
  echo "  ~/.snowflake/connections.toml (in the environment or in .env; docs/setup.md section 4)." >&2
  exit 2
fi

TMP="$(mktemp)"
trap 'rm -f "$TMP"' EXIT
echo "USE SECONDARY ROLES NONE;" > "$TMP"
case "$FILE" in
  *.py) "$PYTHON" "$FILE" >> "$TMP" ;;
  *)    cat "$FILE" >> "$TMP" ;;
esac

if [ "$DRY_RUN" = 1 ]; then
  echo "connection: $CONN"
  printf 'command:    snow sql -c %q --stdin' "$CONN"
  [ $# -gt 0 ] && printf ' %q' "$@"
  printf '\n'
  echo "first lines sent ($(wc -l < "$TMP" | tr -d ' ') in all):"
  head -n 5 "$TMP" | sed 's/^/  | /'
  exit 0
fi

if ! command -v snow > /dev/null 2>&1; then
  echo "run_snowflake: the Snowflake CLI (snow) is not on PATH; see docs/setup.md section 4." >&2
  exit 2
fi
echo "run_snowflake: $FILE on connection $CONN" >&2
snow sql -c "$CONN" --stdin "$@" < "$TMP"
