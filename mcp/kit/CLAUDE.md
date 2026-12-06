# CLAUDE.md · Claude over MCP on the Team 6 warehouse (the Week 5 kit, adapted: Linear CLO-86)

## What this folder is

The Session 5 kit on our data. Start `claude` in this folder (`mcp/kit/`). Here Claude reaches Snowflake
only through the MCP server `insiders-snowflake` (`../server.py`, set up in `../README.md`): role AGENT,
read-only on `INSIDERS.MART`, three tools.

| Tool | Use it for |
|---|---|
| `flagged_companies` | The companies of one 2x2 cell in one quarter (default `sell_buy`, cell A: insiders selling while funds buy), with the quarter's candidate, universe and cell counts |
| `company_timeline` | One company by ticker or CIK: names over time, its row in every signal quarter, its insiders' Form 4 Table I transactions |
| `run_readonly_sql` | Anything else: one `SELECT` / `WITH`, at most 500 rows, 60 seconds |

Everything else is off (`.claude/settings.json` and its hook): no shell, no web, no MCP tools or MCP
resources from other servers, no file writes except `prompts.md`. Every MCP, subagent, skill and edit call is logged before it
runs to `.claude/tool-log.txt` (git-ignored; inputs only, never results).

Changing code, tests, Linear or PRs is done with Claude started at the repo root, under `../../CLAUDE.md`.
There is no Bash here, so that file's rule check (`check-rules.sh`) cannot run in this folder.

## Facts you must not guess

- Never invent a column. Look it up (this replaces the Week 5 kit's `describe_table`):
  `SELECT column_name, data_type FROM INSIDERS.INFORMATION_SCHEMA.COLUMNS WHERE table_schema = 'MART' AND table_name = '<TABLE>' ORDER BY ordinal_position`.
  Unquoted names are upper case in Snowflake; write them unquoted.
- AGENT reads MART only. OPS (the reconciliation tables), STAGING and RAW are refused by Snowflake; do
  not try, say so. The check table itself is readable as the view `INSIDERS.MART.RECON_CHECK_V` (same
  five columns as `OPS.RECON_CHECK`, `../../snowflake/17_recon_check_view.sql`; Linear CLO-84, 12/4).
  For "does MART match the SEC files?" or "the newest batch of the checks", run the per-layer SQL in
  section 6 of the number-check skill (`.claude/skills/number-check/SKILL.md`) as it is. Never take
  `MAX(checked_at_utc)` over the whole table: each layer has its own newest batch (layers 5-6 are written
  apart, by `../../ingestion/recon/form4_three_way.py`), so the overall newest batch leaves layers out.
- Signals: `MART.SIGNAL_EVENT_V`, the view the app and MCP read (Linear CLO-65), not
  `SIGNAL_COMPANY_QUARTER`. `cell` is set only for `in_universe` rows; cell A = `sell_buy`. The signal
  rules (who counts as a seller, 10b5-1, the event date) are in `../../config/signals.yaml`; the rows
  carry their `config_version`.
- A quarter with no rows means no data, not zero. `flagged_companies` lists the quarters that have data.
- Snowflake does not enforce primary keys: a duplicate loads silently, so every number needs a check.

## MART at a glance, with the anchors

What one row is comes from `../../docs/data_model.md` (it wins if the two disagree). The anchors are the
MART side of layer 3 (STAGING -> MART) of `OPS.RECON_CHECK`, batch `2026-12-06 06:11:00` UTC (read as AGENT
from `MART.RECON_CHECK_V`); recounted from MART as AGENT on 2026-12-06 21:08 UTC, same numbers (Linear
CLO-128). MART was last rebuilt 2026-12-06 04:02 UTC, before that batch.

| MART table | One row is | Anchor | RECON_CHECK |
|---|---|---|---|
| `FACT_INSIDER_TXN` | one transaction line of Table I or II of a Form 4 / 5 (4/A included); holdings are not in it | 3,801,266 rows | MATCH |
| `BRIDGE_FILING_OWNER` | one filing x one reporting owner | 1,977,565 rows | MATCH |
| `DIM_COMPANY` (SCD2) | one version of one issuer (CIK) | 10,471 distinct `cik` | MATCH |
| `DIM_INSIDER` (SCD2) | one version of one reporting owner (owner CIK) | 139,247 distinct `owner_cik` | MATCH |
| `DIM_SECURITY` (SCD2) | one version of one CUSIP (the id_map of every 13F quarter, not only 2025Q3) | 31,768 distinct `cusip` | MATCH |
| `DIM_FUND` | one 13F filer (CIK) | 16,517 rows | MATCH |
| `FACT_FUND_HOLDING` | one fund x one CUSIP x one quarter end | - | - |
| `FACT_DAILY_PRICE` | one ticker x one trading day | - | - |
| `DIM_DATE` | one calendar day | - | - |
| `SIGNAL_EVENT_V` | one candidate company x one signal quarter | - | - |

When MART is reloaded these numbers move. A DIFF against an anchor means MART changed after that batch
or the query is wrong; to tell which, read the newest batch of layer 3 from `MART.RECON_CHECK_V`
(`run_readonly_sql`, one layer at a time: all layers together pass the 500-row cap):

```sql
SELECT check_name, source_value, warehouse_value, result, checked_at_utc
FROM INSIDERS.MART.RECON_CHECK_V
WHERE STARTSWITH(check_name, '3 STAGING -> MART (rows) | ')
QUALIFY checked_at_utc = MAX(checked_at_utc) OVER ()
ORDER BY check_name;
```

If its numbers equal your recount, the anchors are just older than the batch. New batches come from
`../../snowflake/07_recon_checks.sql` (TRANSFORMER, run from the repo root).

## How to work here

- Prefer `flagged_companies` and `company_timeline`; use `run_readonly_sql` for the rest, with tables
  fully qualified (`INSIDERS.MART.<table>`).
- Report every number with its row count, what one row is, and the `query_id`.
- Every number ends in a check: the verifier subagent or `/number-check`. Say MATCH or DIFF.
- A question that ends in a number: `/plan-verify <question>`.
- Read-only. Asked to change data, say you cannot and give the SQL as text.
- Never ask for, print or write passwords, keys, tokens, connection names, account identifiers or
  project ids.
- The demo questions and their checked answers are in `../demo_questions.md` (CLO-87). Log each prompt
  in `prompts.md`.
