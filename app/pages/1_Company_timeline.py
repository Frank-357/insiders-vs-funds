"""CLO-82 · Company timeline: one company's insider selling, 13F holder count and stock price on one time axis.

Run from the repo root:  streamlit run app/streamlit_app.py   (this page is in the sidebar; setup: app/README.md)
Reads MART.DIM_SECURITY, DIM_COMPANY, FACT_DAILY_PRICE, FACT_INSIDER_TXN, BRIDGE_FILING_OWNER,
FACT_FUND_HOLDING and DIM_DATE (snowflake/05_mart.sql), and the signal rules in config/signals.yaml.
"""

import pandas as pd
import streamlit as st

import db
from check import Check, render_check_expander
from queries import (
    DEFAULT_TICKER,
    TimelineRules,
    company_matches_sql,
    holder_count_sql,
    holders_sql,
    insider_sale_count_sql,
    insider_sales_sql,
    load_signal_config,
    normalize_ticker,
    price_days_sql,
    price_sql,
)
from timeline import PLAN_YES, sales_by_day, timeline_chart

st.set_page_config(page_title="Company timeline · Insiders vs. funds", layout="wide")

st.title("Company timeline")
st.caption(
    "One company's insider selling, the number of 13F funds holding it, and its stock price on one time "
    "axis. A Form 4 sale sits on its original filing date; its shares and value are the latest version, "
    "which a later 4/A may have changed or added (marked 'Corrected later'). A quarter's 13F holder count "
    "sits on that quarter's 13F deadline (only filings made by then are counted). "
    "Rules: docs/signal_spec.md; thresholds: config/signals.yaml."
)

rules = TimelineRules.from_config(load_signal_config())

raw_ticker = st.text_input("Ticker", value=DEFAULT_TICKER)
try:
    ticker = normalize_ticker(raw_ticker)
except ValueError as e:
    st.error(str(e))
    st.stop()

matches_sql = company_matches_sql(ticker)
matches = db.run_query(matches_sql)
if matches.empty:
    st.warning(f"No security in MART.DIM_SECURITY has used the ticker {ticker}.")
    st.stop()


def _text(value) -> str:
    return "—" if pd.isna(value) else str(value)


def _security_label(i: int) -> str:
    row = matches.iloc[i]
    return (f"{_text(row['name_13f'])} · CIK {row['issuer_cik']} · CUSIP {row['cusip']} · "
            f"ticker {_text(row['tickers'])} · {row['first_valid_from']} to {row['last_valid_to']}")


choice = 0
if len(matches) > 1:
    choice = st.selectbox(f"{len(matches)} securities have used {ticker}; pick one",
                          options=range(len(matches)), format_func=_security_label)
pick = matches.iloc[choice]
cik, cusip = pick["issuer_cik"], pick["cusip"]

st.subheader(f"{ticker} · {_text(pick['company_name'])}")
st.caption(f"Issuer CIK {cik} · price line from CUSIP {cusip} · name in 13F filings: {_text(pick['name_13f'])}")

price_query = price_sql(cusip)
sales_query = insider_sales_sql(cik, rules)
holders_query = holders_sql(cik, rules)

prices = db.run_query(price_query)
sales = db.run_query(sales_query)
holders = db.run_query(holders_query)
latest = holders.iloc[-1] if len(holders) else None

col_price, col_sales, col_holders = st.columns(3)
col_price.metric("Trading days with a price", f"{len(prices):,}")
col_sales.metric("Insider sale lines", f"{len(sales):,}")
if latest is None:
    col_holders.metric("13F funds holding", "—")
else:
    col_holders.metric(f"13F funds holding, {latest['quarter']}", f"{int(latest['n_funds']):,}")


def _span(df, column: str) -> str:
    return f"{df[column].min()} to {df[column].max()}" if len(df) else "none"


n_plan = int(sales["is_10b5_1"].sum()) if len(sales) else 0
st.caption(
    f"Prices: {_span(prices, 'date')}. Form 4 sales filed: {_span(sales, 'public_date')}; "
    f"{n_plan:,} of {len(sales):,} sale lines were under a 10b5-1 plan, which the insider signal does not "
    f"count (spec 3.1, D8). 13F quarters: {', '.join(holders['quarter']) if len(holders) else 'none'}."
)

st.altair_chart(timeline_chart(prices, sales_by_day(sales), holders))

with st.expander("Insider sales: one row per Form 4 sale line"):
    st.caption(
        "Officers and directors (insider_selling.roles), Form 4 and 4/A, Table I, code "
        f"{', '.join(rules.transaction_codes)}; each line in its latest version. A joint filing lists all of "
        f"its officer and director owners. '{PLAN_YES}' = the filing's 10b5-1 box or a footnote (spec 3.1)."
    )
    st.dataframe(
        sales,
        hide_index=True,
        column_config={
            "public_date": st.column_config.DateColumn("Filed (original)", help="The day the sale first became public"),
            "transaction_date": st.column_config.DateColumn("Transaction date"),
            "filing_date": st.column_config.DateColumn("Filed (this version)"),
            "corrected_later": st.column_config.CheckboxColumn(
                "Corrected later",
                help="This version is a 4/A filed after the original: shares and value may differ from what "
                     "was public on the original filing date"),
            "document_type": st.column_config.TextColumn("Form"),
            "insiders": st.column_config.TextColumn("Insiders (as filed)"),
            "officer_titles": st.column_config.TextColumn("Officer title"),
            "shares": st.column_config.NumberColumn("Shares sold", format="localized"),
            "price_per_share_usd": st.column_config.NumberColumn("Price per share (USD)", format="dollar"),
            "value_usd": st.column_config.NumberColumn("Value sold (USD)", format="dollar"),
            "is_10b5_1": st.column_config.CheckboxColumn("10b5-1 plan"),
            "accession": st.column_config.TextColumn("Accession"),
            "line_no": st.column_config.NumberColumn("Line"),
        },
    )

with st.expander("13F holders: one row per quarter"):
    positive = (" with more than 0 shares (fund_buying.require_positive_shares, signals.yaml v5: a 0-share "
                "13F line is not a holding)" if rules.require_positive_shares else "")
    st.caption(
        f"Distinct 13F filer CIKs holding shares (SH, no put/call){positive} of any of the company's eligible "
        "common CUSIPs, by the id_map valid at the quarter end (spec 2 and 3.2, D10 v4). A quarter with no "
        "id_map version in DIM_SECURITY has no count."
    )
    st.dataframe(
        holders,
        hide_index=True,
        column_config={
            "quarter": st.column_config.TextColumn("Quarter"),
            "period_end_date": st.column_config.DateColumn("Quarter end"),
            "public_date": st.column_config.DateColumn(
                "13F deadline", help="Quarter end + disclosure lag, next trading day"
            ),
            "n_funds": st.column_config.NumberColumn("13F funds holding (count)", format="localized"),
            "cusips": st.column_config.TextColumn("CUSIPs counted"),
        },
    )

checks = [
    Check(
        label="Trading days with a price (distinct days in SQL)",
        page_value=len(prices),
        sql=price_days_sql(cusip),
        sql_value=int(db.run_query(price_days_sql(cusip)).iloc[0, 0]),
    ),
    Check(
        label="Insider sale lines = rows in the sales table",
        page_value=len(sales),
        sql=insider_sale_count_sql(cik, rules),
        sql_value=int(db.run_query(insider_sale_count_sql(cik, rules)).iloc[0, 0]),
    ),
]
if latest is not None:
    checks.append(Check(
        label=f"13F funds holding, {latest['quarter']}",
        page_value=int(latest["n_funds"]),
        sql=holder_count_sql(cik, latest["quarter"], rules),
        sql_value=int(db.run_query(holder_count_sql(cik, latest["quarter"], rules)).iloc[0, 0]),
    ))
render_check_expander(checks)

with st.expander("SQL behind the chart and tables"):
    for query in (matches_sql, price_query, sales_query, holders_query):
        st.code(query, language="sql")
