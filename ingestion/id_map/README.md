# id_map v1 · CUSIP → ticker → CIK for one quarter (CLO-49 · P5-2)

Links 13F holdings (CUSIP) to Form 4 issuers (CIK) and prices (ticker).
Rules and why: [`rules.py`](rules.py) docstring and the CLO-48 spike
(`ingestion/spikes/clo48_id_map/README.md`, PR #1).

## Run

```
python -m ingestion.id_map.fetch --quarter 2026Q2   # downloads + OpenFIGI cache (~1 h once without a key)
python -m ingestion.id_map.build --quarter 2026Q2   # a few minutes
pytest ingestion/tests/test_id_map_rules.py -q
```

`.env` (repo root): `SEC_USER_AGENT` (required), `DATA_DIR` (outside OneDrive/iCloud),
`OPENFIGI_API_KEY` (optional free key, ~100x faster). OpenFIGI answers are cached in
`DATA_DIR/openfigi/`, so later quarters only query new CUSIPs.

Historical spot check: `--quarter 2016Q4 --min-holders 10 --sample 1500` on both commands.

## Share the result (manual step, no code yet)

`build` only writes to the local `DATA_DIR/id_map/`. The copy teammates read is uploaded by hand:

```
gcloud storage cp "$DATA_DIR/id_map/id_map_v1_2026Q2.csv" "$DATA_DIR/id_map/coverage_2026Q2.md"   "$DATA_DIR/id_map/review_2026Q2.csv" gs://$GCS_BUCKET/staged/id_map/2026Q2/
```

Re-run it after every `build` (the files are overwritten). A `--upload` switch can replace this once the
loader (P3-3 / CLO-50) needs it.

## v2: all history with validity ranges (CLO-50)

```
python -m ingestion.id_map.fetch --quarter <Q>      # each of 2017Q4..2025Q3 once (OpenFIGI cache is shared)
python -m ingestion.id_map.build --quarter <Q>      # each quarter; applies overrides.csv last
python -m ingestion.id_map.v2 --from 2017Q4 --to 2025Q3
pytest ingestion/tests/test_id_map_v2.py ingestion/tests/test_id_map_rules.py -q
```

- `build` stops if, after the overrides, one ticker belongs to two CIKs in the same quarter (two CUSIPs of
  the *same* CIK may share a ticker). Fix such a case with a row in `overrides.csv`, never by hand in the CSV.
- `overrides.csv`: one row per CUSIP and quarter range (`quarter_to` empty = open-ended). A non-empty `cik` /
  `ticker` replaces the computed value, `NONE` clears it, an empty cell keeps the computed value. Every row
  needs a `reason` that says how it was checked.
- `v2` writes `id_map_v2_by_quarter.csv` (all quarters stacked; join on `(cusip, quarter)`),
  `id_map_v2_ranges.csv` (`valid_from` / `valid_to` are quarter-end dates and **both inclusive**) and
  `docs/id_map_coverage.md`.

Upload, so that `snowflake/01_raw_copy.sql` (which reads `staged/id_map/<Q>/id_map_v1_<Q>.csv`) finds every
quarter, and the two v2 files next to them:

```
for q in $(python -c "from ingestion.id_map.v2 import quarters; print(*quarters('2017Q4', '2025Q3'))"); do
  gcloud storage cp "$DATA_DIR/id_map/id_map_v1_$q.csv" "$DATA_DIR/id_map/coverage_$q.md" \
    "$DATA_DIR/id_map/review_$q.csv" gs://$GCS_BUCKET/staged/id_map/$q/
done
gcloud storage cp "$DATA_DIR/id_map/id_map_v2_ranges.csv" "$DATA_DIR/id_map/id_map_v2_by_quarter.csv" \
  gs://$GCS_BUCKET/staged/id_map/v2/
```

## Known limits

- **Form 4 data after the quarter is used.** The Form 3/4/5 data sets read for the point-in-time ticker
  table run from 4 quarters before to 1 quarter after the target quarter (`fetch.py`, `build.py`). This only
  affects *which company a ticker belongs to*, never returns, so look-ahead risk is low; it is stated here so
  nobody reuses the table as a strictly as-of-date source.
- **Ambiguous matches are left unmapped, not guessed.** A normalized name or an issuer code (`cusip6`) that
  points at more than one CIK is skipped, and `coverage_<Q>.md` says how many CUSIPs that affected.

## Output: `DATA_DIR/id_map/id_map_v1_<Q>.csv`

One row per CUSIP held by at least `--min-holders` 13F filers (default 2; 99.7% of 2026Q2 holding rows).

| column | meaning |
|---|---|
| `cusip`, `cusip6` | 9-char CUSIP (upper case), issuer code |
| `cik` | 10-digit issuer CIK, or empty |
| `ticker` | ticker that resolved the CIK (join key for prices) |
| `category` | `common`, `adr`, `etf_fund`, `debt`, `preferred`, `warrant_right`, `unknown`. Only `common` and `adr` are linked to Form 4 issuers. |
| `method` | `pit_form4`, `sec_current`, `cusip6`, `exact_name`, `name_prefix` (see `build.py`) |
| `name_13f`, `cik_name`, `name_sim`, `needs_review` | sanity check; rows with `needs_review` are listed in `review_<Q>.csv` |
| `holders`, `rows`, `value` | 13F filers, holding rows, reported value for the quarter |

`coverage_<Q>.md` has the two check-in numbers:
1. the share of 13F holdings with a CIK (including a row for `unknown` CUSIPs that OpenFIGI could not resolve, so the survivorship-bias number comes from the program, not by hand);
2. the Form 4 issuers that are joinable to 13F holdings and have a ticker. Price coverage itself needs the Marketplace table (CLO-63).

Loading into Cloud SQL waits for the schema (CLO-46).
