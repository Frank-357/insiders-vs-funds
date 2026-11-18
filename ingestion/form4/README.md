# Form 4 XML parser (CLO-41 · P3-2)

`parse_form4(xml_bytes, accession=None) -> Form4` reads one EDGAR ownership XML
(Form 3/4/5 and amendments) into dataclasses. The live poller (P3-3) calls it on each new filing.

```python
from ingestion.form4 import parse_form4
doc = parse_form4(xml_bytes, accession="0001654737-26-000015")
doc.issuer_cik            # '0001736946'  (10-digit string, team convention)
doc.aff10b5_one           # True / False / None (checkbox exists only from 2023-04)
doc.mentions_10b5_1       # footnotes/remarks *mention* 10b5-1 (old filings); also True for
                          # 'NOT pursuant to a 10b5-1 plan', so it is a hint, not the flag
doc.owners[0].is_officer, doc.owners[0].officer_title
doc.transactions[0].code, .shares, .price, .acquired_disposed, .shares_after
doc.to_rows()             # flat dicts, one per transaction line, for loading
```

What it returns:
- **Filing**: schema version, document type (`is_amendment`, `date_of_original_submission` on 4/A), period of report, issuer CIK / name / ticker, remarks, signature.
- **Reporting owners**: CIK, name, director / officer / 10% owner / other, officer title.
- **Lines**: Table I and Table II, with transactions and holdings kept apart. Each line has code, date, shares, price, A/D, shares after, D/I, footnote ids; Table II lines add exercise price, dates and the underlying security.
- **Footnotes**: `{id: text}`.

Numbers are `Decimal` (exact, as filed), dates are ISO strings, and a field the filing leaves empty is `None`.

## Tests and validation

```
pytest ingestion/tests -q
python -m ingestion.form4.check_vs_dataset path/to/2026q3_form345.zip --n 100
```

- 22 real filings in `ingestion/tests/fixtures/form4/` cover:
  - schemas X0306 / X0508 / X0609
  - codes A C D F G J M P S
  - a 4/A
  - 7 joint owners
  - 21 lines in one filing
  - all spellings of the 10b5-1 flag
  - price given only in a footnote
- `check_vs_dataset` compares the parser with SEC's own Form 3/4/5 data set: row count, codes and share totals per filing, for Table I and Table II. On 100 random 2026Q3 Form 4s: **99/99 match**; 1 filing was skipped after an SEC 503.
  - Note: SEC's data set rounds shares to 2 decimals, so the check rounds the same way. The parser itself keeps the exact value.

## Writing to Cloud SQL (`load.py`, CLO-42)

```python
from ingestion.form4.load import load_filing, relink_all
res = load_filing(conn, parse_form4(xml, accession=acc), source="live", accepted_at_utc=accepted)
# res.status is "inserted" or "skipped" (accession already in `filing`: nothing is written)
relink_all(conn)   # after a back-fill: re-link 4/As whose original arrived later
# -> {"relinked": n, "orphan_chains": n, "orphans_left": n, "forks": 0}   (reconciliation numbers, P8-3)
```

One filing is one transaction (deadlocks are retried). Re-running the same feed adds 0 rows; the only thing a
re-run may do is fill a `filing_date` / `accepted_at_utc` that was still NULL. 4/As form a chain through
`amends_accession` (original <- first 4/A <- second 4/A), in any arrival order; `filing_current` keeps only the
newest version. A chain stays inside one **family**: same issuer + period + form + the **exact same set of
reporting owners** (a joint A+B filing and A's own filing are different families). The original is the one
whose `filing_date` equals the 4/A's original-submission date; only if none matches, a live original whose
`accepted_at_utc` falls on that day in New York time. 4/As whose original is not loaded stay unlinked and only
chain to 4/As naming the same original date. `filing_date` or `accepted_at_utc` is required; a timezone-aware
`accepted_at_utc` is converted to UTC.

**Known window: late-evening and weekend live originals.** EDGAR gives a filing accepted after 22:00 Eastern
(or on a weekend / holiday) the *next business day* as its filing date, and a 4/A names that date as its
original submission. A live original only has `accepted_at_utc`, whose New York calendar day is the earlier
day, so until the data set backfills its `filing_date` the 4/A stays unlinked and **both the original and the
4/A count as current** in `filing_current` (a live signal can count that filing twice for a while). It corrects
itself: when the data set row arrives, `filing_date` is filled and the family is re-linked. Reconciliation
(P8-3) sees these as `orphan_chains` from `relink_all`.

### Running the tests (`ingestion/tests/test_load_filing.py`)

They need a throw-away MySQL 8 and are **skipped** otherwise, including in the automatic review. The database
name must end in `_ci` or `_test` (the tables are dropped and recreated):

```
mysqld --initialize-insecure --datadir=<new dir> && mysqld --datadir=<new dir> --port=3307 --bind-address=127.0.0.1
mysql --host=127.0.0.1 --port=3307 --user=root -e "CREATE DATABASE ops_schema_ci"
CLOUDSQL_TEST_DB=ops_schema_ci CLOUDSQL_USER=root CLOUDSQL_PASSWORD= CLOUDSQL_PORT=3307     pytest ingestion/tests/test_load_filing.py -q
```
