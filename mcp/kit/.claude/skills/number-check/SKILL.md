---
name: number-check
description: Check one number from the insiders-snowflake tools the way Team 6 reconciles (OPS.RECON_CHECK) - say how many rows it came from and what one row is, recompute it by a second path with run_readonly_sql, and report MATCH or DIFF with no tolerance. Use before reporting any number, and whenever someone asks whether a number is right. Read-only.
---
# number-check

One number in, one check line out. The shape is our check table `INSIDERS.OPS.RECON_CHECK`
(`../../snowflake/07_recon_checks.sql`): a check name, two numbers, MATCH when they are equal, DIFF
otherwise. No tolerance, and a side with no number is DIFF.

## 1. State the claim

- The number, and the tool call or query it came from (its `query_id`).
- The table or view it was counted in and **what one row is** there. Use the grain column of the anchors
  table in `CLAUDE.md`; for `SIGNAL_EVENT_V` one row is one candidate company x one signal quarter.
- How many rows the result had (`row_count`; say so if `truncated` was true).
- Every filter that shaped it: quarter, cell, `in_universe`, transaction code, `table_kind = 'N'`
  (Table I), `is_current_version`, the dimension version (`valid_from <= date < valid_to` or `is_current`).

## 2. Pick a second path to the same number

Not the same SQL twice. Name the check before you run it, so you cannot pick a flattering one afterwards.

| The number came from | Second path |
|---|---|
| `flagged_companies`: a cell count (`n_sell_buy`, ...) | Count from the two flags, not from `cell`: `COUNT_IF(in_universe AND is_insider_selling AND is_fund_buying)` for `sell_buy`, and so on for the other three |
| `flagged_companies`: `n_universe` | The four cell counts added up; and `n_universe <= n_candidates` |
| `company_timeline`: lines per transaction code | `COUNT(*)` over the transaction list with the owners joined (a join that multiplied rows shows up here), against `n_lines` |
| Any count of a MART table | `COUNT(*)` against `COUNT(DISTINCT <primary key>)` (Snowflake does not enforce keys, so a duplicate loads silently); and the anchors in `CLAUDE.md` |
| A sum (`shares`, `value_usd`) | The same sum over the parts (per quarter, per filing) added up |

Signal columns (`n_insider_sellers`, `is_insider_selling`, `n_holders`, `is_fund_buying`) follow the
rules in `../../config/signals.yaml` (officers and directors only, code S in Table I, 10b5-1 excluded, filings
up to the event date). A plain count of `FACT_INSIDER_TXN` is not `n_insider_sellers`; compare like with
like, and if you cannot, say so instead of reporting a DIFF.

Look up any column you are not sure of first:
`SELECT column_name, data_type FROM INSIDERS.INFORMATION_SCHEMA.COLUMNS WHERE table_schema = 'MART' AND table_name = '<TABLE>' ORDER BY ordinal_position`.

## 3. Run it

One `run_readonly_sql` call. Fully qualify tables (`INSIDERS.MART.<table>`).

## 4. Report one line

```
check_name                                        | claimed | recomputed | result | rows · one row is            | query_ids
2025Q3 sell_buy: cell vs the two flags           | <n>     | <n>        | MATCH  | 1 · one quarter's cell count | <claim>, <check>
```

`claimed` plays `source_value`, `recomputed` plays `warehouse_value`. MATCH only when the two are equal.
Zero rows or NULL on either side is DIFF: zero rows means no data, not zero.

## 5. On a DIFF

Give the most likely cause in one line, then the next check as SQL text. Do not change the query until it
matches. Usual causes here: a join that multiplied rows (the owner bridge has one row per reporting
owner); a filter on one side only (`in_universe`, `is_current_version`, `table_kind`, the code); a
dimension joined without pinning its version; a different quarter or event date; the signal rules above.

## 6. "Does MART match the SEC files?"

That is `OPS.RECON_CHECK`, not something to recompute here. The AGENT role cannot read OPS (Snowflake
refuses it; do not try), but the same table is the MART view `INSIDERS.MART.RECON_CHECK_V`
(`../../snowflake/17_recon_check_view.sql`, Linear CLO-84), so read it with `run_readonly_sql`. Take the
newest batch of each layer: layers 1-4, 7 and 8 come from `07_recon_checks.sql`, layers 5-6 (Form 4
through Cloud SQL, CLO-68) are written as a batch of their own. The newest batches together are more than
the 500-row cap, so count per layer first, then list the DIFF rows:

```sql
WITH latest AS (
  SELECT * FROM INSIDERS.MART.RECON_CHECK_V
  QUALIFY checked_at_utc = MAX(checked_at_utc) OVER (PARTITION BY SPLIT_PART(check_name, ' | ', 1))
)
SELECT SPLIT_PART(check_name, ' | ', 1) AS layer, MAX(checked_at_utc) AS batch_utc, COUNT(*) AS n_checks,
       COUNT_IF(result = 'MATCH') AS n_match, COUNT_IF(result <> 'MATCH') AS n_diff
FROM latest
GROUP BY 1
ORDER BY 1;
```

For the DIFF rows, keep the same `latest` and end with
`SELECT check_name, source_value, warehouse_value, result, checked_at_utc FROM latest WHERE result <> 'MATCH' ORDER BY check_name`.
Filter after the newest batch is taken, not before (a `WHERE` inside `latest` would pick an older batch's
DIFF rows). Quote each layer with its batch time; the anchors in `CLAUDE.md` are layer 3 of one batch.
