"""MCP server (stdio) over the project's Snowflake MART: three read-only tools for Claude (CLO-85).

Adapted from the Week 5 kit's server.py (ClassicModels) to our data:
  1. flagged_companies  - companies of one 2x2 cell (default sell_buy: insiders selling, funds buying) in a quarter
  2. company_timeline   - one company by ticker or CIK: its signal quarters and its insiders' Form 4 transactions
  3. run_readonly_sql   - one SELECT / WITH statement over MART, row-capped
The SQL and the checks are in signal_tools.py, tested without a connection in mcp/tests/.

Connection: the Snowflake connection named by the environment variable SNOWFLAKE_DEFAULT_CONNECTION_NAME,
an entry in ~/.snowflake/connections.toml (the snow CLI reads the same variable). The account, user and key
stay in that file; this server only names the connection. It switches to the read-only AGENT role and
TEAM6_WH (snowflake/00_setup.sql) and turns secondary roles off, so the session has AGENT's privileges and
nothing else: with the default secondary roles ('ALL') a session in AGENT can still read and write with
the user's other roles. If the session is not AGENT-only, the server refuses to run any tool.

Run: .venv/bin/python mcp/server.py (Claude Code starts it from .mcp.json and talks over stdin/stdout).
"""
import atexit
import logging
import os
from typing import Annotated, Literal, Optional

import snowflake.connector
from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations
from pydantic import Field

import signal_tools as T

CONNECTION_ENV = "SNOWFLAKE_DEFAULT_CONNECTION_NAME"
ROLE = "AGENT"            # read-only on MART (snowflake/00_setup.sql); granted per person by 14_agent_access.sql
WAREHOUSE = "TEAM6_WH"
QUERY_TAG = "ivf-mcp"     # find this server's queries in QUERY_HISTORY

# FastMCP logs at INFO to stderr, which Claude Code keeps in its MCP log. The connector's INFO lines
# include the login URL, i.e. the account identifier, so only its warnings and errors go there.
logging.getLogger("snowflake.connector").setLevel(logging.WARNING)

_conn = None


def _connect():
    """Open one Snowflake connection on first use, check it is AGENT-only, and reuse it."""
    global _conn
    if _conn is not None and not _conn.is_closed():
        return _conn
    name = os.environ.get(CONNECTION_ENV)
    if not name:
        raise RuntimeError(f"Set {CONNECTION_ENV} to the name of your connection in "
                           "~/.snowflake/connections.toml (see mcp/README.md).")
    conn = snowflake.connector.connect(
        connection_name=name, role=ROLE, warehouse=WAREHOUSE, application=QUERY_TAG,
        session_parameters={"QUERY_TAG": QUERY_TAG,
                            "STATEMENT_TIMEOUT_IN_SECONDS": T.STATEMENT_TIMEOUT_SECONDS,
                            # one statement per call even if the account or user default changes
                            # (Frank's review of PR #70, 12/1); the guard checks this too
                            "MULTI_STATEMENT_COUNT": 1})
    cur = conn.cursor()
    try:
        cur.execute("USE SECONDARY ROLES NONE")
        cur.execute("SELECT CURRENT_ROLE(), CURRENT_SECONDARY_ROLES()")
        role, secondary = cur.fetchone()
    finally:
        cur.close()
    if role != ROLE or '"roles":""' not in (secondary or "").replace(" ", ""):
        conn.close()
        raise RuntimeError(f"Session is not read-only: role {role}, secondary roles {secondary}. "
                           f"Ask the Snowflake admin to run snowflake/14_agent_access.sql for your user.")
    _conn = conn
    return _conn


@atexit.register
def _close():
    if _conn is not None:
        _conn.close()


run = T.connection_runner(_connect)

READ_ONLY = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)

mcp = FastMCP(
    "insiders-vs-funds",
    instructions=(
        "Read-only tools over the Team 6 Snowflake warehouse (database INSIDERS, schema MART): do insiders "
        "who sell, or funds that buy, get it right? Signals are in INSIDERS.MART.SIGNAL_EVENT_V, one row per "
        "candidate company x signal quarter, with columns issuer_cik, quarter ('2025Q3'), ticker, in_universe, "
        "exclude_reason, n_insider_sellers, insider_signal_date, is_insider_selling, n_holders, n_holders_prev, "
        "holder_growth_pct (decimal, 0.15 = +15%), holder_growth_pctile, is_fund_buying, cell (sell_buy, "
        "sell_nobuy, nosell_buy, nosell_nobuy; only for in_universe rows), event_date, config_version. "
        "Cell A = sell_buy = insiders selling while funds are buying. Other MART tables: DIM_COMPANY (SCD2, "
        "cik, name, valid_from/valid_to), DIM_SECURITY (CUSIP -> issuer_cik, ticker, price_ticker), "
        "FACT_INSIDER_TXN (one Form 4 transaction line), BRIDGE_FILING_OWNER (filing x reporting owner), "
        "DIM_INSIDER, FACT_FUND_HOLDING (fund x CUSIP x quarter), DIM_FUND, FACT_DAILY_PRICE (ticker x day). "
        "Use flagged_companies for 'which companies were flagged in quarter X', company_timeline for one "
        "company, and run_readonly_sql for anything else. Every result carries the SQL that ran and its "
        "query_id; report numbers with what one row means. A quarter with no rows means no data, not zero."),
)


@mcp.tool(annotations=READ_ONLY)
def flagged_companies(
    quarter: Annotated[str, Field(description="Signal quarter, YYYYQn, e.g. 2025Q3.")],
    cell: Annotated[Literal[T.CELLS], Field(description=(
        "2x2 cell: sell_buy (cell A, insiders selling and funds buying, the default), sell_nobuy, "
        "nosell_buy or nosell_nobuy."))] = T.FLAGGED_CELL,
    limit: Annotated[int, Field(description=f"Companies to list, 1-{T.MAX_ROWS}; larger is capped.")] = 100,
) -> dict:
    """List the companies of one 2x2 cell in one quarter (default: cell A, insiders selling while funds buy).

    Use this for 'which companies were flagged in 2025Q3' or 'how many companies were in each cell'. Returns
    a summary (candidates, universe size, count of each cell, event date, config version) and one row per
    in-universe company of the cell: CIK, ticker, company name on the event date, number of insider sellers,
    the date the insider signal was reached, fund holders last quarter and this quarter, holder growth and
    its percentile. If the quarter has no data, says so and lists the quarters that have data.
    """
    return T.flagged_companies(run, quarter, cell, limit)


@mcp.tool(annotations=READ_ONLY)
def company_timeline(
    company: Annotated[str, Field(description="Ticker (AAPL) or SEC CIK (320193 or 0000320193).")],
    transaction_code: Annotated[Optional[str], Field(description=(
        "Only Form 4 lines with this transaction code, e.g. S (open-market sale) or P (purchase). "
        "Omit for all codes."))] = None,
    limit: Annotated[int, Field(description=f"Transactions to list, newest first, 1-{T.MAX_ROWS}.")] = 50,
) -> dict:
    """Everything about one company over time: its names (dim_company versions), its row in every signal
    quarter (insider sellers, fund holders and growth, 2x2 cell), a summary of its insiders' Form 4 Table I
    transactions per code, and the transactions themselves, newest first, with the reporting owners.

    A ticker that belongs to more than one CIK returns the candidates instead; call again with the CIK.
    Stock prices are not included (use run_readonly_sql on MART.FACT_DAILY_PRICE).
    """
    return T.company_timeline(run, company, transaction_code, limit)


@mcp.tool(annotations=READ_ONLY)
def run_readonly_sql(
    sql: Annotated[str, Field(description="ONE SELECT or WITH statement. Fully qualify tables: INSIDERS.MART.<table>.")],
    max_rows: Annotated[int, Field(description=f"Rows to return, 1-{T.MAX_ROWS}; larger is capped.")] = 100,
) -> dict:
    """Run one read-only SQL statement on INSIDERS.MART and return the rows.

    Only a single SELECT or WITH statement is accepted; anything that writes or changes the session
    (INSERT, UPDATE, DELETE, MERGE, CREATE, DROP, GRANT, USE, SET, CALL, ...) is refused. Also refused,
    even as quoted names: SYSTEM$ functions, RESULT_SCAN, *_HISTORY (QUERY_HISTORY, LOGIN_HISTORY, ...)
    and stages (@). The session's role (AGENT) can SELECT only from MART, but query history, RESULT_SCAN
    and stages follow the Snowflake user, not the role. IDENTIFIER(...) and TABLE('...') are refused too:
    they take a table or function name from a string. INFORMATION_SCHEMA.COLUMNS and TABLES are allowed
    (they show only what AGENT can see). Statements running longer than 60 seconds are cancelled.
    Prefer flagged_companies or company_timeline when they answer the question.
    The result includes the SQL that ran, row_count, truncated, elapsed_seconds and the Snowflake query_id.
    """
    return T.run_readonly_sql(run, sql, max_rows)


if __name__ == "__main__":
    mcp.run()   # stdio
