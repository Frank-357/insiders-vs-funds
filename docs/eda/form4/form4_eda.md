# Form 4 EDA (CLO-75)

Source: SEC Form 3/4/5 data sets 2006Q1-2026Q3, Form 4 and 4/A, Table I lines. Charts: `docs/eda/form4/*.png`. Re-run: see `ingestion/eda/form4_eda.py`.

## 1. Filings per year

- Form 4 per full year: min 169,537 (2025), max 234,776 (2007); 2025: 169,537; 2026 Jan-Sep: 140,206.
- 4/A (amendments) are 2.5% of Form 4 count overall; 1.5% in 2025.

## 2. Transaction codes and missing values

Top codes by share of lines: S 36.8%, A 17.3%, M 13.4%, P 11.7%, F 11.5%, J 3.2%.

| code | lines | no price | no shares | price = 0 |
|---|---|---|---|---|
| S | 2,657,384 | 0.2% | 0.0% | 0.2% |
| P | 847,766 | 0.7% | 0.0% | 1.3% |
| F | 830,481 | 0.6% | 0.0% | 2.3% |
| M | 971,481 | 13.2% | 0.0% | 24.1% |
| A | 1,252,950 | 7.2% | 0.0% | 63.5% |
| G | 150,945 | 6.8% | 0.0% | 85.6% |

## 3. Filing delay (filing date - trade date), open-market sells

- Filed within 2 days of the trade: 71.1% of all S lines, 73.0% since 2023.
- Filed after 30 days: 1.8%. Negative delays (filing before the trade date) are excluded from the shares above (437 lines).

## 4. 10b5-1 checkbox

- Share of Form 4 filings with the box ticked: 6.5% in 2023Q2 -> 14.9% in 2026Q3 (peak 14.9% in 2026Q3).

## 5. Sell amounts and outliers

- Open-market sells (S, disposed) with a price: total value per full year ranges $6B (2009) to $106B (2021); median line $132,189.
- **The data sets contain typos.** 820 sell lines are worth more than $2B each (a price of $525,600,000 per share, a share count with extra zeros ...), and 3,370 lines belong to issuers without a ticker. The totals above leave both out; summing the typos in would give quadrillions.

Largest lines that look like typos (excluded from totals):

| trade date | issuer | ticker | shares | price | value (USD) | accession |
|---|---|---|---|---|---|---|
| 2017-08-04 | ADVANCED MICRO DEVICES INC | AMD | 40,000,000 | 525,600,000.00 | 21,024,000,000,000,000 | 0000947871-17-000614 |
| 2015-12-15 | TORTOISE MLP FUND, INC. | NTG | 400,000,000 | 10,000,000.00 | 4,000,000,000,000,000 | 0000916302-15-000005 |
| 2008-07-11 | SAUER DANFOSS INC | SHS | 8,222,211 | 241,200,268.00 | 1,983,199,496,752,548 | 0001031323-08-000032 |
| 2024-09-11 | BrightSpring Health Services, Inc. | BTSG | 11,619,998 | 129,330,577.74 | 1,502,821,054,677,644 | 0000950170-24-106535 |
| 2013-01-30 | TRI Pointe Homes, Inc. | TPH | 5,742,350 | 97,619,950.00 | 560,567,919,882,500 | 0001181431-13-006976 |

Largest remaining lines, issuers with a ticker (still check them by hand before trusting a total; one trade can also appear in two filings):

| trade date | issuer | ticker | shares | price | value (USD) | accession |
|---|---|---|---|---|---|---|
| 2006-06-20 | CARDINAL COMMUNICATIONS, INC | CDNC | 479,000 | 4,130.50 | 1,978,509,500 | 0001302329-06-000090 |
| 2023-05-18 | agilon health, inc. | AGL | 94,173,804 | 20.80 | 1,958,815,123 | 0001209191-23-030592 |
| 2011-10-03 | Cyber Supply Inc. | CBBS | 300,000 | 6,522.00 | 1,956,600,000 | 0001294606-11-000150 |
| 2014-11-06 | Hilton Worldwide Holdings Inc. | HLT | 79,063,114 | 24.50 | 1,937,046,293 | 0001209191-14-067773 |
| 2014-11-06 | Hilton Worldwide Holdings Inc. | HLT | 79,063,114 | 24.50 | 1,937,046,293 | 0001209191-14-067769 |
| 2014-11-06 | Hilton Worldwide Holdings Inc. | HLT | 79,063,114 | 24.50 | 1,937,046,293 | 0001209191-14-067768 |
| 2007-10-22 | GLOBAL MED TECHNOLOGIES INC | GLOB.OB | 40,000 | 47,900.00 | 1,916,000,000 | 0001270755-07-000002 |
| 2007-10-22 | GLOBAL MED TECHNOLOGIES INC | GLOB | 40,000 | 47,900.00 | 1,916,000,000 | 0001270755-08-000004 |
| 2012-07-23 | Minerco Resources, Inc. | MINE.OB | 2,500,000 | 750.00 | 1,875,000,000 | 0001354488-12-006401 |
| 2011-03-09 | Public Storage | PSA | 1,666 | 1,124,523.00 | 1,873,455,318 | 0001140361-11-015814 |
