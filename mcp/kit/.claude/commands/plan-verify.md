---
description: Plan first, then run, then prove - PLAN (tables, grain, the one number to reconcile to), RUN (one tool call), VERIFY (verifier subagent, MATCH or DIFF).
argument-hint: <a question that ends in a number>
---
Question: $ARGUMENTS

Answer in three visible steps, each with its label.

1. **PLAN** - which tool (`flagged_companies`, `company_timeline` or `run_readonly_sql`); which MART tables
   and columns (look columns up in `INSIDERS.INFORMATION_SCHEMA.COLUMNS`, never guess one); what one row
   is; the filters; and the ONE number you will reconcile to, with the second path that will recompute it
   (see the number-check skill). Do not run anything yet.
2. **RUN** - one tool call. Show the rows or the number, `row_count`, what one row is, and the `query_id`.
   If the quarter or company has no rows, say there is no data and stop.
3. **VERIFY** - give the number, its source and its query_id to the verifier subagent. Show its line:
   check name · claimed · recomputed · MATCH or DIFF. If it says DIFF, say so plainly; do not rerun with a
   different query until the numbers agree.

Finish with one sentence a manager could read. Then add one row to the Log table in `prompts.md`: the
question, the tools used, that sentence, claimed · recomputed, MATCH or DIFF. Leave "what was wrong" and
"what we changed" for the person running the session.
