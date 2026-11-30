# MCP server for Claude (CLO-85)

A local MCP server (stdio) that lets Claude Code query our Snowflake warehouse, read-only. It is the
Week 5 kit's `server.py` adapted to our data: three tools over `INSIDERS.MART`.

| Tool | What it answers |
|---|---|
| `flagged_companies` | The companies of one 2×2 cell in one quarter (default `sell_buy`, cell A: insiders selling while funds buy), with the quarter's candidates, universe and cell counts. A quarter with no data says so and lists the quarters that have data |
| `company_timeline` | One company by ticker or CIK: its names over time (`DIM_COMPANY`), its row in every signal quarter, its insiders' Form 4 Table I transactions per code, and the transactions themselves, newest first, with the reporting owners |
| `run_readonly_sql` | One `SELECT` / `WITH` statement over MART, at most 500 rows |

Signals come from `MART.SIGNAL_EVENT_V` (`snowflake/13_signal_event_view.sql`), the view the app and
MCP read (Linear CLO-65). Every result carries the SQL that ran, `row_count`, `truncated` and the
Snowflake `query_id`, so each number can be checked.

| File | What it does |
|---|---|
| `server.py` | The MCP server: connection, the three tool definitions Claude sees |
| `signal_tools.py` | The SQL and the read-only guard; no MCP or Snowflake import |
| `tests/` | `test_signal_tools.py` (guard, row cap, tools against a faked cursor), `test_mcp_server.py` (tool list, connection settings, AGENT-only session) |

There is no `mcp/__init__.py` on purpose: with one, this folder would shadow the `mcp` SDK package
that `server.py` imports.

## Read-only, three ways

1. **Role.** The server connects with the `AGENT` role (`snowflake/00_setup.sql`: USAGE on `TEAM6_WH`,
   `INSIDERS` and `MART`, SELECT on MART's tables and views) and runs `USE SECONDARY ROLES NONE`.
   Without that, the default secondary roles (`ALL`) give an AGENT session the privileges of your other
   roles too (checked 11/30: STAGING was readable as AGENT until secondary roles were turned off). The
   server checks `CURRENT_ROLE()` and `CURRENT_SECONDARY_ROLES()` after connecting and refuses to run
   any tool if the session is not AGENT-only.
2. **Guard** (`signal_tools.check_readonly`). `run_readonly_sql` takes exactly one statement, starting
   with `SELECT` or `WITH`. DDL, DML, transaction and session keywords (`INSERT`, `DELETE`, `CREATE`,
   `DROP`, `GRANT`, `USE`, `SET`, `CALL`, ...) outside strings and quoted names are refused, and so are
   `SYSTEM$` functions. Comments are stripped before the statement runs.
3. **Limits.** At most 500 rows per result (the cursor never fetches more than one row past the cap),
   and `STATEMENT_TIMEOUT_IN_SECONDS = 60` on the session. Queries are tagged `ivf-mcp` in
   `QUERY_HISTORY`.

## Set up

1. Install the dependencies (`mcp` is in `requirements.txt`):
   `./.venv/bin/pip install -r requirements.txt`
2. A Snowflake admin lets you use AGENT, once per person:
   `snow sql -c <admin_connection_name> -f snowflake/14_agent_access.sql -D "AGENT_USER=<NAME>"`
3. `MART.SIGNAL_EVENT_V` must exist: `snow sql -c <connection_name> -f snowflake/13_signal_event_view.sql`
   (TRANSFORMER, after `06_signal_quarter.sql`).
4. Name your connection in `~/.snowflake/connections.toml` in the environment Claude Code starts from.
   Only the name; the account, user and key stay in `connections.toml`:
   `export SNOWFLAKE_DEFAULT_CONNECTION_NAME=<connection_name>` (the snow CLI reads the same variable;
   it is also in `.env.example`, so `set -a; source .env; set +a` works too).
5. Start `claude` from the repo root. The shared `.mcp.json` defines the server `insiders-snowflake`
   (`.venv/bin/python mcp/server.py`); approve it when Claude Code asks, then check with `/mcp`.
   On Windows the interpreter is `.venv\Scripts\python.exe`; add the server for yourself with
   `claude mcp add` instead of editing the shared file.

Try: "Which companies were flagged in 2025Q3, and how many are in each cell?" or
"Show AMZN's timeline: which cell was it in, and did its insiders sell?"

## Tests

`./.venv/bin/python -m pytest -q mcp/tests` (no Snowflake connection needed).
