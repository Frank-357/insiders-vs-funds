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
| `tests/` | `test_signal_tools.py` (guard, row cap, tools against a faked cursor), `test_mcp_server.py` (tool list, connection settings, AGENT-only session), `test_kit.py` (the kit below) |
| `kit/` | The rest of the Week 5 kit: start `claude` there (see "The Claude kit" below) |

There is no `mcp/__init__.py` on purpose: with one, this folder would shadow the `mcp` SDK package
that `server.py` imports.

## Read-only, three ways

1. **Role.** The server connects with the `AGENT` role (`snowflake/00_setup.sql`: USAGE on `TEAM6_WH`,
   `INSIDERS` and `MART`, SELECT on MART's tables and views) and runs `USE SECONDARY ROLES NONE`.
   Without that, the default secondary roles (`ALL`) give an AGENT session the privileges of your other
   roles too (checked 11/30: STAGING was readable as AGENT until secondary roles were turned off). The
   server checks `CURRENT_ROLE()` and `CURRENT_SECONDARY_ROLES()` after connecting and refuses to run
   any tool if the session is not AGENT-only. The role decides which tables and views can be read; it
   does not cover what belongs to the Snowflake user (query history, query results, the user stage),
   which only the guard stops.
2. **Guard** (`signal_tools.check_readonly`). `run_readonly_sql` takes exactly one statement, starting
   with `SELECT` or `WITH`. DDL, DML, transaction and session keywords (`INSERT`, `DELETE`, `CREATE`,
   `DROP`, `GRANT`, `USE`, `SET`, `CALL`, ...) outside strings and quoted names are refused.
   Outside strings, and inside quoted names too (Snowflake runs `"SYSTEM$TYPEOF"(1)` like
   `SYSTEM$TYPEOF(1)`), it also refuses `SYSTEM$` functions, `RESULT_SCAN`, anything named
   `*_HISTORY*` (`QUERY_HISTORY`, `LOGIN_HISTORY`, `COPY_HISTORY`, ...) and stages (`@~`, `@%table`,
   `@stage`). The last three follow the user, not the role, so an AGENT-only session can still use
   them (checked 12/1): `INFORMATION_SCHEMA.QUERY_HISTORY()` returns the user's queries under every
   role, TRANSFORMER, LOADER and ACCOUNTADMIN included, with their full text; `RESULT_SCAN('<query_id>')`
   reads the result of a query the user ran as TRANSFORMER in the last 24 hours, so STAGING and RAW
   results too; `SELECT ... FROM @~` reads the user stage. `INFORMATION_SCHEMA.COLUMNS` and `TABLES`
   stay allowed: they show only what AGENT can see, and Claude uses them to find column names.
   The name check does not look inside strings, so it also refuses `IDENTIFIER(...)` and `TABLE(`
   followed by a string: both take a table or function name from a string
   (`IDENTIFIER('SYSTEM$TYPEOF')(1)`, `TABLE('SNOWFLAKE.ACCOUNT_USAGE.QUERY_HISTORY')`; Frank's review,
   12/2). `TABLE(FLATTEN(...))` and `TABLE(GENERATOR(...))` stay allowed.
   `$$` opens a string only when the character before it cannot be part of a name (`a$$` is a legal
   column alias). Comments are stripped before the statement runs.
3. **Limits.** At most 500 rows per result (the cursor never fetches more than one row past the cap),
   and `STATEMENT_TIMEOUT_IN_SECONDS = 60` on the session. Queries are tagged `ivf-mcp` in
   `QUERY_HISTORY`. `MULTI_STATEMENT_COUNT = 1` is set on the session too, so Snowflake itself
   refuses a second statement (000008) if one ever gets past the guard; it is the connector's
   default, but an account or user setting could change it.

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

## The Claude kit: `mcp/kit/` (CLO-86)

The rest of the Week 5 kit, on our data. Session 5: "this folder, adapted to your data, is a
deliverable". Start Claude **in `mcp/kit/`** to use it: Claude Code reads `.claude/settings.json` and
`.mcp.json` from the folder it starts in, so the repo root's settings (for development) stay as they are.

| Piece | File (in `mcp/kit/`) | What it does |
|---|---|---|
| tool | `.mcp.json` | The same server, `insiders-snowflake` (`../../.venv/bin/python ../server.py`) |
| leash | `.claude/settings.json` | Allows the three tools and edits to `prompts.md`; denies Bash, PowerShell, Monitor, web search and fetch, Write, the MCP resource tools and every other edit, and reads of `.env`, `~/.snowflake/`, gcloud credentials, `~/.ssh/`, `~/.aws/` and key files |
| log | `.claude/hooks/pre_tool_use.py` | One line per MCP, subagent, skill and edit call in `.claude/tool-log.txt` (git-ignored), written before the call; tool inputs only, and only the argument names of a blocked call. Blocks any MCP tool that is not one of the three, the MCP resource tools, and an edit of any file but `prompts.md`. A hook that fails blocks the call too |
| skill | `.claude/skills/number-check/` | A number, a second path to it, and a line shaped like `OPS.RECON_CHECK`: MATCH or DIFF, no tolerance |
| agent | `.claude/agents/verifier.md` | Recomputes a number with `run_readonly_sql` only |
| command | `.claude/commands/plan-verify.md` | `/plan-verify <question>`: PLAN, RUN, VERIFY |
| contract | `CLAUDE.md` | The tools, what one row of each MART table is, anchors from `OPS.RECON_CHECK`, the rules |
| notebook | `prompts.md` | Every prompt and whether it checked out; the demo questions are in `demo_questions.md` (CLO-87) |

Differences from the Week 5 kit: its `list_tables` / `describe_table` tools and schema resource are
`run_readonly_sql` over `INFORMATION_SCHEMA.COLUMNS` here; its `reconcile` prompt is `/plan-verify` plus the
number-check skill. AGENT cannot read `OPS`, so the check table's MART numbers are in `CLAUDE.md` as
anchors, with their batch time; the check table itself is readable through the view `MART.RECON_CHECK_V`
(`snowflake/17_recon_check_view.sql`), which is how the anchors are refreshed after MART is reloaded.

To use it: steps 1-4 of "Set up" above, then `cd mcp/kit && claude`, trust the folder, approve
`insiders-snowflake` if asked, and check `/mcp`. Use a checkout under your home folder: started in a
checkout under `/tmp` (`/private/tmp` on macOS), Claude Code loaded no project `CLAUDE.md`, so the kit's contract
was missing (checked 12/6, Linear CLO-128). The hook and the server both run with the repo's
`.venv/bin/python` (a POSIX path: on Windows neither starts, and the hook then blocks every call it sees).
Claude Code v2.1.314 or later is needed for all of it: the hook's `"onFailure": "block"` (a hook that times
out or cannot start blocks the call) needs v2.1.295, `blockWritesOutsideWorkingDirectories` v2.1.314; an
older version ignores those keys, and the hook's own checks (it exits 2 whenever it fails) are what is left.

## Tests

`./.venv/bin/python -m pytest -q mcp/tests` (no Snowflake connection needed). `test_kit.py` checks the kit:
the JSON files, that the leash allows nothing that writes, and that the hook logs and blocks.
