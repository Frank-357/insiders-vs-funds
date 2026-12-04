"""SQL and checks behind the MCP server's three read-only tools (CLO-85).

No MCP or Snowflake import, so everything here is tested without a connection (mcp/tests/).
server.py opens the connection (read-only AGENT role) and hands each tool a `run` function made by
connection_runner(); the tools build their SQL here and return what ran next to the rows.

  flagged_companies  companies of one 2x2 cell (default sell_buy, cell A) in one quarter
  company_timeline   one company: its signal quarters and its insiders' Form 4 transactions
  run_readonly_sql   one SELECT / WITH statement, checked by check_readonly(), row-capped

Signals come from MART.SIGNAL_EVENT_V (snowflake/13_signal_event_view.sql), the view Frank decided
the app and MCP read (Linear CLO-65, 11/28, item 7). Company names, insiders and transactions come
from the MART dimension and fact tables (docs/data_model.md).
"""

import re
import time
from datetime import date, datetime
from decimal import Decimal

SIGNAL_VIEW = "INSIDERS.MART.SIGNAL_EVENT_V"
COMPANY_TABLE = "INSIDERS.MART.DIM_COMPANY"
SECURITY_TABLE = "INSIDERS.MART.DIM_SECURITY"
TXN_TABLE = "INSIDERS.MART.FACT_INSIDER_TXN"
OWNER_TABLE = "INSIDERS.MART.BRIDGE_FILING_OWNER"

# The four 2x2 cells (docs/signal_spec.md); cell A = insiders selling while funds are buying.
CELLS = ("sell_buy", "sell_nobuy", "nosell_buy", "nosell_nobuy")
FLAGGED_CELL = "sell_buy"

MAX_ROWS = 500                    # hard cap on rows any tool returns
STATEMENT_TIMEOUT_SECONDS = 60    # session parameter set by server.py; Snowflake cancels longer statements

_QUARTER_RE = re.compile(r"\d{4}Q[1-4]")
_TICKER_RE = re.compile(r"[A-Z][A-Z0-9.\-]{0,9}")
_CIK_RE = re.compile(r"\d{1,10}")
_CODE_RE = re.compile(r"[A-Z]")


# ---------------------------------------------------------------- running SQL
def _clean(v):
    """Make a Snowflake value JSON-friendly."""
    if isinstance(v, Decimal):
        return int(v) if v == v.to_integral_value() else float(v)
    if isinstance(v, (date, datetime)):
        return v.isoformat()
    if isinstance(v, (bytes, bytearray)):
        return f"<{len(v)} bytes>"
    return v


def connection_runner(get_connection):
    """Return run(sql, params=None, max_rows=MAX_ROWS) over get_connection().cursor().

    run() fetches at most max_rows + 1 rows, so it can say whether the result was cut off without
    pulling the rest. Column names come back lower case (Snowflake returns them upper case).
    """
    def run(sql, params=None, max_rows=MAX_ROWS):
        started = time.monotonic()
        cur = get_connection().cursor()
        try:
            if params:
                cur.execute(sql, params)
            else:
                cur.execute(sql)
            columns = [d[0].lower() for d in (cur.description or [])]
            rows = cur.fetchmany(max_rows + 1)
            truncated = len(rows) > max_rows
            rows = [[_clean(v) for v in row] for row in rows[:max_rows]]
            return {"sql": sql, "params": params, "columns": columns, "rows": rows,
                    "row_count": len(rows), "truncated": truncated, "query_id": cur.sfqid,
                    "elapsed_seconds": round(time.monotonic() - started, 3)}
        finally:
            cur.close()
    return run


def _records(result):
    return [dict(zip(result["columns"], row)) for row in result["rows"]]


def _limit(n) -> int:
    return max(1, min(int(n), MAX_ROWS))


def _quarter(quarter) -> str:
    if not isinstance(quarter, str) or not _QUARTER_RE.fullmatch(quarter):
        raise ValueError(f"quarter must look like 2025Q3, got {quarter!r}")
    return quarter


# ---------------------------------------------------------------- tool 1: flagged companies
def flagged_summary_sql() -> str:
    """Candidates, universe and the four cells of one quarter (bind: quarter)."""
    cells = ",\n       ".join(f"COUNT_IF(in_universe AND cell = '{c}') AS n_{c}" for c in CELLS)
    return f"""SELECT COUNT(*) AS n_candidates,
       COUNT_IF(in_universe) AS n_universe,
       {cells},
       MAX(event_date) AS event_date,
       MAX(config_version) AS config_version
FROM {SIGNAL_VIEW}
WHERE quarter = %(quarter)s"""


def flagged_companies_sql() -> str:
    """One row per in-universe company of the cell (binds: quarter, cell). Same filter and order as
    the app's flagged-companies page (app/queries.py); the name is the dim_company version valid on
    the event date, and versions of one CIK do not overlap, so the join adds no rows."""
    return f"""SELECT s.issuer_cik,
       s.ticker,
       c.name AS company_name,
       s.n_insider_sellers,
       s.insider_signal_date,
       s.n_holders_prev,
       s.n_holders,
       s.holder_growth_pct,
       s.holder_growth_pctile,
       s.event_date,
       s.config_version
FROM {SIGNAL_VIEW} s
LEFT JOIN {COMPANY_TABLE} c
  ON c.cik = s.issuer_cik
 AND s.event_date >= c.valid_from AND s.event_date < c.valid_to
WHERE s.quarter = %(quarter)s
  AND s.in_universe
  AND s.cell = %(cell)s
ORDER BY s.ticker, s.issuer_cik"""


def quarters_sql() -> str:
    return f"""SELECT quarter, COUNT(*) AS n_candidates, COUNT_IF(in_universe) AS n_universe
FROM {SIGNAL_VIEW}
GROUP BY quarter
ORDER BY quarter"""


def flagged_companies(run, quarter, cell=FLAGGED_CELL, limit=100) -> dict:
    quarter = _quarter(quarter)
    if cell not in CELLS:
        raise ValueError(f"cell must be one of {', '.join(CELLS)}, got {cell!r}")
    summary = run(flagged_summary_sql(), {"quarter": quarter})
    counts = _records(summary)[0]
    out = {"quarter": quarter, "cell": cell, "summary": counts, "summary_query": summary}
    if not counts["n_candidates"]:
        quarters = run(quarters_sql())
        out["available_quarters"] = _records(quarters)
        out["note"] = (f"{SIGNAL_VIEW} has no rows for {quarter}. That means no data for that quarter, "
                       "not zero flagged companies; available_quarters lists the quarters it has.")
        return out
    companies = run(flagged_companies_sql(), {"quarter": quarter, "cell": cell}, _limit(limit))
    out["companies"] = companies
    out["note"] = (f"companies lists {companies['row_count']} of the {counts['n_' + cell]} in-universe "
                   f"companies in cell {cell}, ordered by ticker. holder_growth_pct is a decimal "
                   "(0.15 = +15%); n_holders counts distinct 13F filers.")
    return out


# ---------------------------------------------------------------- tool 2: company timeline
def parse_company(company):
    """('cik', '0000320193') for a CIK (digits, padded to 10), ('ticker', 'AAPL') for a ticker."""
    if not isinstance(company, str) or not company.strip():
        raise ValueError("company must be a ticker (AAPL) or a CIK (320193 or 0000320193)")
    s = company.strip().upper()
    if _CIK_RE.fullmatch(s):
        return "cik", s.zfill(10)
    if _TICKER_RE.fullmatch(s):
        return "ticker", s
    raise ValueError(f"company must be a ticker (AAPL) or a CIK (320193 or 0000320193), got {company!r}")


def resolve_ticker_sql() -> str:
    """Issuer CIKs the ticker belongs to, in the signal view or in dim_security (bind: ticker)."""
    return f"""WITH m AS (
  SELECT issuer_cik FROM {SIGNAL_VIEW} WHERE ticker = %(ticker)s
  UNION
  SELECT issuer_cik FROM {SECURITY_TABLE} WHERE ticker = %(ticker)s AND issuer_cik IS NOT NULL
)
SELECT m.issuer_cik, c.name AS company_name
FROM m
LEFT JOIN {COMPANY_TABLE} c ON c.cik = m.issuer_cik AND c.is_current
ORDER BY m.issuer_cik"""


def company_versions_sql() -> str:
    """The company's dim_company versions (SCD2), oldest first (bind: cik)."""
    return f"""SELECT cik, name, ticker AS ticker_as_filed, valid_from, valid_to, is_current
FROM {COMPANY_TABLE}
WHERE cik = %(cik)s
ORDER BY valid_from"""


def company_signals_sql() -> str:
    """The company's rows in the signal view, one per signal quarter (bind: cik)."""
    return f"""SELECT quarter, ticker, in_universe, exclude_reason,
       n_insider_sellers, insider_signal_date, is_insider_selling,
       n_holders_prev, n_holders, holder_growth_pct, holder_growth_pctile, is_fund_buying,
       cell, event_date, config_version
FROM {SIGNAL_VIEW}
WHERE issuer_cik = %(cik)s
ORDER BY quarter"""


def txn_summary_sql() -> str:
    """Table I lines per transaction code, current versions (bind: cik)."""
    return f"""SELECT transaction_code, acquired_disposed,
       COUNT(*) AS n_lines, COUNT(DISTINCT accession) AS n_filings,
       SUM(shares) AS shares, SUM(value_usd) AS value_usd,
       MIN(transaction_date) AS first_date, MAX(transaction_date) AS last_date
FROM {TXN_TABLE}
WHERE issuer_cik = %(cik)s AND table_kind = 'N' AND is_current_version
GROUP BY transaction_code, acquired_disposed
ORDER BY n_lines DESC, transaction_code, acquired_disposed"""


def txn_list_sql(with_code: bool) -> str:
    """Table I lines, newest first, with the filing's owners on one line (binds: cik[, code]).
    Owners are aggregated per filing first, so a joint filing does not repeat its lines."""
    code = "\n    AND transaction_code = %(code)s" if with_code else ""
    return f"""WITH t AS (
  SELECT accession, line_no, quarter, transaction_date, filing_date, document_type,
         transaction_code, acquired_disposed, shares, price_per_share_usd, value_usd,
         shares_owned_after, direct_indirect, is_10b5_1
  FROM {TXN_TABLE}
  WHERE issuer_cik = %(cik)s AND table_kind = 'N' AND is_current_version{code}
), o AS (
  SELECT b.accession,
         LISTAGG(b.owner_name_as_filed || COALESCE(' (' || b.officer_title || ')', ''), '; ')
           WITHIN GROUP (ORDER BY b.owner_cik) AS owners,
         BOOLOR_AGG(b.is_officer) AS any_officer,
         BOOLOR_AGG(b.is_director) AS any_director
  FROM {OWNER_TABLE} b
  JOIN (SELECT DISTINCT accession FROM t) a ON a.accession = b.accession
  GROUP BY b.accession
)
SELECT t.transaction_date, t.filing_date, t.quarter, t.document_type, t.transaction_code,
       t.acquired_disposed, t.shares, t.price_per_share_usd, t.value_usd, t.shares_owned_after,
       t.direct_indirect, t.is_10b5_1, o.owners, o.any_officer, o.any_director, t.accession
FROM t
LEFT JOIN o ON o.accession = t.accession
ORDER BY t.transaction_date DESC, t.accession, t.line_no"""


def company_timeline(run, company, transaction_code=None, limit=50) -> dict:
    kind, value = parse_company(company)
    if transaction_code is not None:
        transaction_code = str(transaction_code).strip().upper()
        if not _CODE_RE.fullmatch(transaction_code):
            raise ValueError(f"transaction_code must be one letter such as S or P, got {transaction_code!r}")
    if kind == "ticker":
        match = run(resolve_ticker_sql(), {"ticker": value})
        if match["row_count"] == 0:
            raise ValueError(f"no company has ticker {value} in {SIGNAL_VIEW} or {SECURITY_TABLE}; "
                             "try the CIK, or look it up with run_readonly_sql")
        if match["row_count"] > 1:
            return {"company": value, "ambiguous": True, "candidates": _records(match),
                    "note": "This ticker belongs to more than one CIK; call again with one of the CIKs.",
                    "resolve_query": match}
        cik = match["rows"][0][0]
    else:
        cik = value
    params = {"cik": cik}
    versions = run(company_versions_sql(), params)
    signals = run(company_signals_sql(), params)
    if versions["row_count"] == 0 and signals["row_count"] == 0:
        raise ValueError(f"no company with CIK {cik} in {COMPANY_TABLE} or {SIGNAL_VIEW}")
    summary = run(txn_summary_sql(), params)
    txn_params = dict(params, code=transaction_code) if transaction_code else params
    transactions = run(txn_list_sql(transaction_code is not None), txn_params, _limit(limit))
    return {
        "cik": cik,
        "company_versions": versions,
        "signal_quarters": signals,
        "transaction_summary": summary,
        "transactions": transactions,
        "note": ("Form 4 Table I lines, latest version of each filing (is_current_version: what is "
                 "known now; the signal itself counts the version valid on the event date). "
                 "Codes: S = open-market sale, P = purchase, A = grant, M = option exercise, "
                 "F = tax withholding. Prices are not included; read MART.FACT_DAILY_PRICE with "
                 "run_readonly_sql."),
    }


# ---------------------------------------------------------------- tool 3: restricted read-only SQL
# Checked on `code` (quoted identifiers blanked), so a column named "UPDATE" is still fine.
_FORBIDDEN = re.compile(
    r"\b(INSERT|UPDATE|DELETE|MERGE|CREATE|ALTER|DROP|TRUNCATE|UNDROP|RENAME|GRANT|REVOKE|COPY|PUT|"
    r"REMOVE|CALL|EXECUTE|USE|SET|UNSET|BEGIN|COMMIT|ROLLBACK|TRANSACTION)\b",
    re.IGNORECASE)

# Checked on `names` (quoted identifiers kept): Snowflake runs "SYSTEM$TYPEOF"(1) like SYSTEM$TYPEOF(1).
# RESULT_SCAN, the *_HISTORY functions and views (QUERY_HISTORY, LOGIN_HISTORY, COPY_HISTORY, ...)
# and stages (@~, @%t, @s) follow the Snowflake user, not the role: an AGENT-only session can read
# other roles' query text and results through them (Frank's review of PR #70, 12/1).
# IDENTIFIER('...') and TABLE('...') use a string as an object or function name, and `names` has the
# strings blanked to '', so a name hidden in one would pass the check (Frank's review, 12/2).
_FORBIDDEN_NAME = re.compile(r"SYSTEM\$|RESULT_SCAN|\w*_HISTORY\w*|@|\bIDENTIFIER\b|"
                             r"\bTABLE\s*\(\s*''", re.IGNORECASE)


def _ident_char(ch: str) -> bool:
    """A character that can be part of an unquoted Snowflake identifier ($ too: a$$ is a legal name)."""
    return ch.isalnum() or ch in "_$"


def _scan(sql: str):
    """Split SQL into (code, names, clean).

    code:  string literals, quoted identifiers and comments blanked, for the keyword checks.
    names: string literals and comments blanked, quoted identifiers kept, for the name checks.
    clean: the statement with comments replaced by a space, strings kept, for running.
    Knows Snowflake's '...' (with '' and backslash escapes), "..." identifiers, $$...$$ strings
    ($$ opens a string only when the character before it cannot be part of a name),
    -- and // line comments and /* */ block comments.
    """
    code, names, clean, i, n = [], [], [], 0, len(sql)
    while i < n:
        ch, two = sql[i], sql[i:i + 2]
        if two in ("--", "//"):
            j = sql.find("\n", i)
            j = n if j < 0 else j
            code.append(" ")
            names.append(" ")
            clean.append(" ")
            i = j
        elif two == "/*":
            j = sql.find("*/", i + 2)
            if j < 0:
                raise ValueError("unterminated /* comment")
            code.append(" ")
            names.append(" ")
            clean.append(" ")
            i = j + 2
        elif two == "$$" and not (i > 0 and _ident_char(sql[i - 1])):
            j = sql.find("$$", i + 2)
            if j < 0:
                raise ValueError("unterminated $$ string")
            code.append("''")
            names.append("''")
            clean.append(sql[i:j + 2])
            i = j + 2
        elif ch in ("'", '"'):
            j = i + 1
            while True:
                if j >= n:
                    raise ValueError(f"unterminated {ch} quote")
                if ch == "'" and sql[j] == "\\":
                    j += 2
                    continue
                if sql[j] == ch:
                    if j + 1 < n and sql[j + 1] == ch:
                        j += 2
                        continue
                    break
                j += 1
            code.append(ch * 2)
            names.append("''" if ch == "'" else sql[i:j + 1])
            clean.append(sql[i:j + 1])
            i = j + 1
        else:
            code.append(ch)
            names.append(ch)
            clean.append(ch)
            i += 1
    return "".join(code), "".join(names), "".join(clean)


def check_readonly(sql) -> str:
    """Return the statement to run, or raise ValueError unless it is ONE read-only SELECT / WITH.

    Refused: more than one statement, anything not starting with SELECT or WITH, any DDL / DML /
    transaction / session keyword outside strings and quoted names, and, outside strings (quoted
    names included), SYSTEM$ functions, RESULT_SCAN, *_HISTORY, stages (@), IDENTIFIER and
    TABLE('...') (a name in a string). This guard is the second line; the first is the AGENT role,
    which can only read MART. What follows the user rather than the role (query history, RESULT_SCAN,
    stages) only this guard stops.
    """
    if not isinstance(sql, str):
        raise ValueError("sql must be a string")
    code, names, clean = _scan(sql)
    code, clean = code.strip(), clean.strip()
    if code.endswith(";"):
        code, clean = code[:-1].rstrip(), clean[:-1].rstrip()
    if not code:
        raise ValueError("empty statement")
    if ";" in code:
        raise ValueError("only one statement is allowed")
    first = re.match(r"[A-Za-z]+", code)
    if not first or first.group(0).upper() not in ("SELECT", "WITH"):
        raise ValueError("only SELECT or WITH statements are allowed")
    hit = _FORBIDDEN.search(code)
    if hit:
        raise ValueError(f"'{hit.group(1).upper()}' is not allowed: this tool is read-only")
    hit = _FORBIDDEN_NAME.search(names)
    if hit:
        raise ValueError(f"'{hit.group(0).upper()}' is not allowed: SYSTEM$ functions, RESULT_SCAN, "
                         "*_HISTORY and stages (@) reach past the read-only AGENT role, and IDENTIFIER "
                         "and TABLE('...') take a name from a string, where the guard cannot check it")
    return clean


def run_readonly_sql(run, sql, max_rows=100) -> dict:
    statement = check_readonly(sql)
    return run(statement, None, _limit(max_rows))
