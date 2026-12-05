"""SQL behind the app's pages (CLO-80, CLO-82, CLO-83). No Streamlit import, so it is tested without a connection.

The quarter (and on the timeline page the ticker, CIK and CUSIP) is written into the SQL as a
literal (after a format check) instead of a bind parameter, so the SQL shown in a Check expander is
exactly what ran and can be pasted into Snowsight as is.
"""

import re
from dataclasses import dataclass
from pathlib import Path

import yaml

# Check-in quarter (Linear CLO-24 / CLO-60). The flagged-companies page opens on it when the signal
# view has it, otherwise on the view's latest quarter.
QUARTER = "2025Q3"

# Cell A of the 2x2: insiders selling while funds are buying (docs/signal_spec.md, data_model.md).
FLAGGED_CELL = "sell_buy"

# The 2x2 (docs/signal_spec.md section 6): (insiders selling?, funds buying?) -> cell value in the view.
CELLS = {
    (True, True): "sell_buy",        # A
    (True, False): "sell_nobuy",     # B
    (False, True): "nosell_buy",     # C
    (False, False): "nosell_nobuy",  # D
}

# The app reads signal events only through this view (snowflake/13_signal_event_view.sql, Linear CLO-65
# item 7): today it is MART.SIGNAL_COMPANY_QUARTER (2025Q3), after the full backtest MART.BACKTEST_EVENT
# (every quarter); the columns stay the same, so the pages do not change.
SIGNAL_VIEW = "INSIDERS.MART.SIGNAL_EVENT_V"
COMPANY_TABLE = "INSIDERS.MART.DIM_COMPANY"

_QUARTER_RE = re.compile(r"\d{4}Q[1-4]")


def _quarter_literal(quarter: str) -> str:
    if not isinstance(quarter, str) or not _QUARTER_RE.fullmatch(quarter):
        raise ValueError(f"quarter must look like 2025Q3, got {quarter!r}")
    return f"'{quarter}'"


def quarters_sql() -> str:
    """The quarters the signal view has, newest first (the page's quarter picker)."""
    return f"""SELECT DISTINCT quarter
FROM {SIGNAL_VIEW}
ORDER BY quarter DESC"""


def default_quarter(quarters) -> str | None:
    """QUARTER when the view has it, otherwise the newest quarter; None when the view is empty."""
    quarters = list(quarters)
    if QUARTER in quarters:
        return QUARTER
    return max(quarters) if quarters else None


def flagged_companies_sql(quarter: str) -> str:
    """One row per flagged company (cell A, in the universe) of the quarter.

    The company name is the dim_company version valid on the event date; versions of one CIK do
    not overlap (valid_to = next valid_from), so the join adds no rows.
    """
    q = _quarter_literal(quarter)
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
WHERE s.quarter = {q}
  AND s.in_universe
  AND s.cell = '{FLAGGED_CELL}'
ORDER BY s.ticker, s.issuer_cik"""


def flagged_count_sql(quarter: str) -> str:
    """Number of flagged companies, counted in SQL (checks the row count of the page's table)."""
    q = _quarter_literal(quarter)
    return f"""SELECT COUNT(*) AS n_flagged
FROM {SIGNAL_VIEW}
WHERE quarter = {q}
  AND in_universe
  AND cell = '{FLAGGED_CELL}'"""


def universe_count_sql(quarter: str) -> str:
    """Number of companies in the quarter's universe."""
    q = _quarter_literal(quarter)
    return f"""SELECT COUNT(*) AS n_universe
FROM {SIGNAL_VIEW}
WHERE quarter = {q}
  AND in_universe"""


def cell_counts_sql(quarter: str) -> str:
    """The 2x2 of the quarter: in-universe companies per cell (the four counts add up to the universe)."""
    q = _quarter_literal(quarter)
    return f"""SELECT cell,
       COUNT(*) AS n_companies
FROM {SIGNAL_VIEW}
WHERE quarter = {q}
  AND in_universe
GROUP BY cell
ORDER BY cell"""


# ---------------------------------------------------------------------------------------------
# CLO-82 · Company timeline: one company's insider selling, 13F holder count and stock price.
# ---------------------------------------------------------------------------------------------

# The test case in CLO-82's done criterion; the page opens on it.
DEFAULT_TICKER = "AMZN"

SECURITY_TABLE = "INSIDERS.MART.DIM_SECURITY"
DATE_TABLE = "INSIDERS.MART.DIM_DATE"
PRICE_TABLE = "INSIDERS.MART.FACT_DAILY_PRICE"
INSIDER_TXN_TABLE = "INSIDERS.MART.FACT_INSIDER_TXN"
FILING_OWNER_TABLE = "INSIDERS.MART.BRIDGE_FILING_OWNER"
FUND_HOLDING_TABLE = "INSIDERS.MART.FACT_FUND_HOLDING"

# Signal rules live only in config/signals.yaml (CLAUDE.md). The app's AGENT role reads MART only,
# not OPS.SIGNAL_CONFIG, so the page reads the file itself.
SIGNALS_YAML = Path(__file__).resolve().parents[1] / "config" / "signals.yaml"

# 13F class titles that are not common stock: an 'unknown' CUSIP with one of these is not eligible
# (spec section 2; the same pattern as snowflake/06_signal_quarter.sql, SQ_SECURITY).
_NOT_COMMON_TITLE_RE = ".*(PFD|PREF|NOTE|BOND|DEBT|WT|WARRANT|RIGHT|UNIT|ETF|FUND).*"

# Officer / director flags on BRIDGE_FILING_OWNER, by the role names in insider_selling.roles.
_ROLE_COLUMNS = {"officer": "b.is_officer", "director": "b.is_director"}

_TICKER_RE = re.compile(r"[A-Z0-9][A-Z0-9.\-]{0,9}")
_CIK_RE = re.compile(r"\d{10}")
_CUSIP_RE = re.compile(r"[0-9A-Z]{9}")
_CONFIG_VALUE_RE = re.compile(r"[A-Za-z0-9_/]{1,20}")   # form types, transaction codes, categories


def load_signal_config(path: Path = SIGNALS_YAML) -> dict:
    with open(path, encoding="utf-8") as f:
        return yaml.safe_load(f)


@dataclass(frozen=True)
class TimelineRules:
    """The parts of config/signals.yaml the timeline uses, so it shows the signals' own definitions."""
    form_types: tuple[str, ...]           # insider_selling.form_types
    transaction_codes: tuple[str, ...]    # insider_selling.transaction_codes
    roles: tuple[str, ...]                # insider_selling.roles
    security_categories: tuple[str, ...]  # universe.security_categories
    include_unknown_if_mapped: bool       # universe.include_unknown_if_mapped
    require_cusip_check_digit: bool       # universe.require_cusip_check_digit
    disclosure_lag_days: int              # fund_buying.disclosure_lag_days
    require_positive_shares: bool         # fund_buying.require_positive_shares (v5, CLO-119)

    @classmethod
    def from_config(cls, config: dict) -> "TimelineRules":
        insider, universe, fund = config["insider_selling"], config["universe"], config["fund_buying"]
        return cls(
            form_types=tuple(str(v) for v in insider["form_types"]),
            transaction_codes=tuple(str(v) for v in insider["transaction_codes"]),
            roles=tuple(str(v) for v in insider["roles"]),
            security_categories=tuple(str(v) for v in universe["security_categories"]),
            include_unknown_if_mapped=bool(universe["include_unknown_if_mapped"]),
            require_cusip_check_digit=bool(universe["require_cusip_check_digit"]),
            disclosure_lag_days=int(fund["disclosure_lag_days"]),
            require_positive_shares=_require_positive_shares(config),
        )


def _require_positive_shares(config: dict) -> bool:
    """fund_buying.require_positive_shares, read the way docs/signal_spec.md 3.2 says (as 06's -20007 check).

    Version 4 or earlier may leave it out: read as false (the old rule, 0-share rows count). From
    version 5 it is required. Present but not a boolean ('true', 1, null) is an error in any version.
    """
    fund = config["fund_buying"]
    if "require_positive_shares" not in fund:
        if int(config["version"]) <= 4:
            return False
        raise ValueError("fund_buying.require_positive_shares is required from signals.yaml version 5")
    value = fund["require_positive_shares"]
    if not isinstance(value, bool):
        raise ValueError(f"fund_buying.require_positive_shares must be true or false, got {value!r}")
    return value


def normalize_ticker(raw) -> str:
    """Upper-cased, trimmed ticker; raises ValueError unless it looks like one (AMZN, BRK.B, BF-B)."""
    ticker = raw.strip().upper() if isinstance(raw, str) else raw
    if not isinstance(ticker, str) or not _TICKER_RE.fullmatch(ticker):
        raise ValueError(f"a ticker is 1-10 letters, digits, '.' or '-', got {raw!r}")
    return ticker


def _literal(value, pattern: re.Pattern, what: str) -> str:
    if not isinstance(value, str) or not pattern.fullmatch(value):
        raise ValueError(f"{what} has an unexpected format: {value!r}")
    return f"'{value}'"


def _in_list(values, what: str) -> str:
    if not values:
        raise ValueError(f"{what} is empty")
    return "(" + ", ".join(_literal(v, _CONFIG_VALUE_RE, what) for v in values) + ")"


def _role_filter(roles) -> str:
    unknown = [r for r in roles if r not in _ROLE_COLUMNS]
    if not roles or unknown:
        raise ValueError(f"insider_selling.roles must be some of {sorted(_ROLE_COLUMNS)}, got {list(roles)!r}")
    return "(" + " OR ".join(_ROLE_COLUMNS[r] for r in roles) + ")"


def company_matches_sql(ticker: str) -> str:
    """One row per security (issuer CIK x CUSIP) that has used the ticker in any DIM_SECURITY version.

    Matches the id_map ticker (BF-B) or the price-table form (BF.B). Several rows mean the ticker was
    reused or covers several CUSIPs; the page then asks which one. The company name is the current
    DIM_COMPANY version (as filed on Form 3/4/5); name_13f is how 13F filers wrote it.
    """
    t = _literal(normalize_ticker(ticker), _TICKER_RE, "ticker")
    return f"""SELECT s.issuer_cik,
       s.cusip,
       c.name AS company_name,
       MAX(s.name_13f) AS name_13f,
       LISTAGG(DISTINCT s.ticker, ', ') WITHIN GROUP (ORDER BY s.ticker) AS tickers,
       MIN(s.valid_from) AS first_valid_from,
       MAX(s.valid_to) AS last_valid_to
FROM {SECURITY_TABLE} s
LEFT JOIN {COMPANY_TABLE} c
  ON c.cik = s.issuer_cik
 AND c.is_current
WHERE (s.ticker = {t} OR s.price_ticker = {t})
  AND s.issuer_cik IS NOT NULL
GROUP BY s.issuer_cik, s.cusip, c.name
ORDER BY last_valid_to DESC, s.issuer_cik, s.cusip"""


def _price_from(cusip: str) -> str:
    c = _literal(cusip, _CUSIP_RE, "CUSIP")
    return f"""FROM {SECURITY_TABLE} s
JOIN {PRICE_TABLE} p
  ON p.ticker = s.price_ticker
 AND p.date >= s.valid_from AND p.date < s.valid_to
WHERE s.cusip = {c}"""


def price_sql(cusip: str) -> str:
    """One row per trading day with a price for the security.

    Each day uses the ticker DIM_SECURITY had for this CUSIP on that day (spec 5.4: a ticker can
    later belong to another security), so a renamed ticker continues the same line (spec 5.3).
    Versions of one CUSIP do not overlap, so each day comes once.
    """
    return f"""SELECT p.date,
       p.ticker,
       p.close_adj_usd,
       p.close_raw_usd,
       p.snapshot_date
{_price_from(cusip)}
ORDER BY p.date"""


def price_days_sql(cusip: str) -> str:
    """Distinct trading days with a price, counted in SQL (checks that no day comes twice)."""
    return f"""SELECT COUNT(DISTINCT p.date) AS n_price_days
{_price_from(cusip)}"""


def _insider_sale_filter(cik: str, rules: TimelineRules) -> str:
    k = _literal(cik, _CIK_RE, "issuer CIK")
    return f"""WHERE t.issuer_cik = {k}
  AND t.document_type IN {_in_list(rules.form_types, 'insider_selling.form_types')}
  AND t.table_kind = 'N'
  AND t.transaction_code IN {_in_list(rules.transaction_codes, 'insider_selling.transaction_codes')}
  AND t.is_current_version"""


def insider_sales_sql(cik: str, rules: TimelineRules) -> str:
    """One row per Form 4 sale line (Table I, insider_selling codes) by an officer or director.

    Same line filter as the insider signal (spec 3.1, 06_signal_quarter.sql section 3), but 10b5-1
    sales are kept and flagged (the signal drops them), and every line is shown in its latest
    version (is_current_version: what is known now, data_model.md). public_date is the original
    filing date (root_filing_date): the sale is drawn on the day it first became public, but shares
    and value are the latest version, which a later 4/A may have changed or added after that day.
    corrected_later marks those lines: this version was filed after the original.
    Owners are aggregated per filing first, so a joint filing does not repeat its lines.
    """
    return f"""WITH owners AS (
  SELECT b.accession,
         LISTAGG(DISTINCT b.owner_name_as_filed, '; ') WITHIN GROUP (ORDER BY b.owner_name_as_filed) AS insiders,
         LISTAGG(DISTINCT b.officer_title, '; ') WITHIN GROUP (ORDER BY b.officer_title) AS officer_titles
  FROM {FILING_OWNER_TABLE} b
  WHERE {_role_filter(rules.roles)}
  GROUP BY b.accession
)
SELECT t.root_filing_date AS public_date,
       t.transaction_date,
       t.filing_date,
       t.filing_date > t.root_filing_date AS corrected_later,
       t.document_type,
       o.insiders,
       o.officer_titles,
       t.shares,
       t.price_per_share_usd,
       t.value_usd::FLOAT AS value_usd,   -- NUMBER(38,12) would arrive as Decimal
       t.is_10b5_1,
       t.accession,
       t.line_no
FROM {INSIDER_TXN_TABLE} t
JOIN owners o ON o.accession = t.accession
{_insider_sale_filter(cik, rules)}
ORDER BY public_date, t.accession, t.line_no"""


def insider_sale_count_sql(cik: str, rules: TimelineRules) -> str:
    """Number of sale lines, counted in SQL without the owner join (checks the table's row count)."""
    return f"""SELECT COUNT(*) AS n_sale_lines
FROM {INSIDER_TXN_TABLE} t
{_insider_sale_filter(cik, rules)}
  AND EXISTS (SELECT 1 FROM {FILING_OWNER_TABLE} b
              WHERE b.accession = t.accession AND {_role_filter(rules.roles)})"""


def _eligible_securities(cik: str, rules: TimelineRules) -> str:
    """The company's eligible common-stock security versions (spec section 2, as in 06's SQ_SECURITY).

    category in universe.security_categories, or (include_unknown_if_mapped) an 'unknown' CUSIP whose
    13F class title does not look like a preferred, debt, warrant, unit or fund. With
    require_cusip_check_digit, a CUSIP whose check digit is known to be wrong is left out (D9).
    """
    k = _literal(cik, _CIK_RE, "issuer CIK")
    category = f"s.category IN {_in_list(rules.security_categories, 'universe.security_categories')}"
    if rules.include_unknown_if_mapped:
        category = (f"({category}\n       OR (s.category = 'unknown'"
                    f"\n           AND NOT REGEXP_LIKE(UPPER(COALESCE(s.title_13f, '')), '{_NOT_COMMON_TITLE_RE}')))")
    check_digit = "\n  AND s.check_digit_ok IS DISTINCT FROM FALSE" if rules.require_cusip_check_digit else ""
    return f"""SELECT s.security_sk
  FROM {SECURITY_TABLE} s
  WHERE s.issuer_cik = {k}
  AND {category}{check_digit}"""


def _positive_shares(rules: TimelineRules, keyword: str) -> str:
    """With fund_buying.require_positive_shares (v5), a 13F row with 0 shares is not a holder (spec 3.2)."""
    return f"\n  {keyword} h.shares > 0" if rules.require_positive_shares else ""


def holders_sql(cik: str, rules: TimelineRules) -> str:
    """One row per quarter: distinct 13F filers holding the company's eligible common stock.

    Spec 3.2 / D10 v4 rule A: all eligible CUSIPs of the company together, one count per fund CIK.
    With require_positive_shares (v5, CLO-119) only rows with shares > 0 count; FACT_FUND_HOLDING keeps
    the 0-share rows. FACT_FUND_HOLDING already keeps only filings made by the quarter's 13F deadline.
    The CUSIP is tied to the company through FACT_FUND_HOLDING.security_sk, the DIM_SECURITY version
    valid at the quarter end (that quarter's id_map); a quarter with no such version has no row.
    public_date is the deadline: quarter end + fund_buying.disclosure_lag_days, moved to the next
    trading day.
    """
    return f"""WITH eligible AS (
  {_eligible_securities(cik, rules)}
), quarters AS (
  SELECT h.quarter,
         h.period_end_date,
         COUNT(DISTINCT h.fund_cik) AS n_funds,
         LISTAGG(DISTINCT h.cusip, ', ') WITHIN GROUP (ORDER BY h.cusip) AS cusips
  FROM {FUND_HOLDING_TABLE} h
  JOIN eligible e ON e.security_sk = h.security_sk{_positive_shares(rules, "WHERE")}
  GROUP BY h.quarter, h.period_end_date
)
SELECT q.quarter,
       q.period_end_date,
       MIN(d.date) AS public_date,
       q.n_funds,
       q.cusips
FROM quarters q
JOIN {DATE_TABLE} d
  ON d.is_trading_day
 AND d.date >= DATEADD(day, {int(rules.disclosure_lag_days)}, q.period_end_date)
GROUP BY q.quarter, q.period_end_date, q.n_funds, q.cusips
ORDER BY q.quarter"""


def holder_count_sql(cik: str, quarter: str, rules: TimelineRules) -> str:
    """Distinct 13F filers of one quarter, counted in SQL on its own (checks the page's latest count)."""
    q = _quarter_literal(quarter)
    return f"""SELECT COUNT(DISTINCT h.fund_cik) AS n_funds
FROM {FUND_HOLDING_TABLE} h
WHERE h.quarter = {q}
  AND h.security_sk IN (
  {_eligible_securities(cik, rules)}
  ){_positive_shares(rules, "AND")}"""
