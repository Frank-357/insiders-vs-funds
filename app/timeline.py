"""Data shaping and the chart for the company timeline page (CLO-82). No Streamlit import.

Three panels share one time axis (Altair vconcat with a shared x scale). Prices sit on their
trading day, 13F holder counts on the quarter's 13F deadline and Form 4 sales on the original
filing date. A sale shows the latest version of its line, which a later 4/A may have changed or
added after that date; the tooltip counts those lines (corrected_later).
"""

import altair as alt
import pandas as pd

PLAN_YES = "10b5-1 plan"
PLAN_NO = "Not 10b5-1"

# Same width for every panel's y axis, so the three plot areas line up under each other.
_Y_AXIS = {"minExtent": 70, "maxExtent": 70}
_WIDTH = 900
# The color legend sits above the panel: on the right it would stretch the short sales panel.
_LEGEND = alt.Legend(orient="top", direction="horizontal")

SALES_BY_DAY_COLUMNS = ["public_date", "plan", "n_lines", "n_corrected", "shares", "value_usd", "insiders"]


def to_dates(values: pd.Series) -> pd.Series:
    """Snowflake DATE columns arrive as datetime.date objects; Altair wants datetimes."""
    return pd.to_datetime(values)


def sales_by_day(sales: pd.DataFrame) -> pd.DataFrame:
    """One row per public date and 10b5-1 flag: sale lines, lines corrected later by a 4/A, shares,
    value in USD and who sold.

    value_usd is NaN (not 0) on a day when no line has a price (price only in a footnote), so the
    chart does not show such a day as a zero-value sale.
    """
    if sales.empty:
        return pd.DataFrame(columns=SALES_BY_DAY_COLUMNS)
    df = sales.assign(
        public_date=to_dates(sales["public_date"]),
        plan=sales["is_10b5_1"].map({True: PLAN_YES, False: PLAN_NO}),
        shares=pd.to_numeric(sales["shares"]),
        value_usd=pd.to_numeric(sales["value_usd"]),   # NUMBER(38,12) arrives as Decimal
    )
    out = df.groupby(["public_date", "plan"], as_index=False).agg(
        n_lines=("accession", "size"),
        # corrected_later = filing_date > root_filing_date. Both are public dates since CLO-47 (#75), so live
        # filings have them too; it is NULL only if the filing has neither filing_date nor accepted_at_utc.
        n_corrected=("corrected_later", lambda v: int(v.fillna(False).astype(bool).sum())),
        shares=("shares", "sum"),
        value_usd=("value_usd", lambda v: v.sum(min_count=1)),
        insiders=("insiders", lambda v: "; ".join(sorted(set(v.dropna())))),
    )
    return out[SALES_BY_DAY_COLUMNS]


def timeline_chart(prices: pd.DataFrame, sales_daily: pd.DataFrame, holders: pd.DataFrame) -> alt.VConcatChart:
    """Price, insider sales and 13F holders stacked on one shared date axis."""
    price_panel = (
        alt.Chart(prices.assign(date=to_dates(prices["date"])))
        .mark_line()
        .encode(
            x=alt.X("date:T", title="Trading day"),
            y=alt.Y("close_adj_usd:Q", title="Adjusted close (USD)", scale=alt.Scale(zero=False),
                    axis=alt.Axis(**_Y_AXIS)),
            tooltip=[
                alt.Tooltip("date:T", title="Trading day"),
                alt.Tooltip("ticker:N", title="Ticker"),
                alt.Tooltip("close_adj_usd:Q", title="Adjusted close (USD)", format=",.2f"),
            ],
        )
        .properties(width=_WIDTH, height=220, title="Stock price")
    )

    sales_panel = (
        alt.Chart(sales_daily.assign(date=sales_daily["public_date"]))
        .mark_circle(opacity=0.7)
        .encode(
            x=alt.X("date:T", title="Form 4 filing date (original filing)"),
            y=alt.Y("plan:N", title=None, scale=alt.Scale(domain=[PLAN_NO, PLAN_YES]), axis=alt.Axis(**_Y_AXIS)),
            # No size legend: a row of circle sizes is wider than the chart. The title and tooltip say it.
            size=alt.Size("value_usd:Q", title="Value sold (USD)", scale=alt.Scale(range=[20, 900]), legend=None),
            color=alt.Color("plan:N", title="Sale", scale=alt.Scale(domain=[PLAN_NO, PLAN_YES]), legend=_LEGEND),
            tooltip=[
                alt.Tooltip("date:T", title="Filing date"),
                alt.Tooltip("plan:N", title="Sale"),
                alt.Tooltip("insiders:N", title="Insiders"),
                alt.Tooltip("n_lines:Q", title="Sale lines"),
                alt.Tooltip("n_corrected:Q", title="Lines corrected later by a 4/A"),
                alt.Tooltip("shares:Q", title="Shares sold", format=",.0f"),
                alt.Tooltip("value_usd:Q", title="Value sold (USD)", format=",.0f"),
            ],
        )
        .properties(width=_WIDTH, height=110,
                    title="Insider sales: officers and directors, Form 4, Table I (circle area = value sold, USD)")
    )

    holder_panel = (
        alt.Chart(holders.assign(date=to_dates(holders["public_date"]),
                                 period_end_date=to_dates(holders["period_end_date"])))
        .mark_line(point=True)
        .encode(
            x=alt.X("date:T", title="13F deadline (quarter end + disclosure lag, next trading day)"),
            y=alt.Y("n_funds:Q", title="13F funds holding (count)", scale=alt.Scale(zero=False),
                    axis=alt.Axis(format=",d", **_Y_AXIS)),
            tooltip=[
                alt.Tooltip("quarter:N", title="Quarter"),
                alt.Tooltip("period_end_date:T", title="Quarter end"),
                alt.Tooltip("date:T", title="13F deadline"),
                alt.Tooltip("n_funds:Q", title="13F funds holding (count)", format=","),
                alt.Tooltip("cusips:N", title="CUSIPs counted"),
            ],
        )
        .properties(width=_WIDTH, height=160, title="13F funds holding the company")
    )

    return (alt.vconcat(price_panel, sales_panel, holder_panel)
            .resolve_scale(x="shared", color="independent", size="independent"))
