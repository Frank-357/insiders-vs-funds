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
from ingestion.form4.load import load_filing
res = load_filing(conn, parse_form4(xml, accession=acc), source="live", accepted_at_utc=accepted)
# res.status is "inserted" or "skipped" (accession already in `filing`: nothing is written)
```

One filing is one transaction. Re-running the same feed adds 0 rows. A 4/A stores `amends_accession`
(found by issuer + period + owner + original submission date); if the original is not loaded yet it stays
NULL and is linked when the original arrives. The original row is never modified. `filing_date` or
`accepted_at_utc` is required. Tests: `ingestion/tests/test_load_filing.py` (needs a scratch MySQL, see its
docstring).
