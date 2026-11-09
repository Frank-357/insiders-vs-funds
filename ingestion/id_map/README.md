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
1. the share of 13F holdings with a CIK;
2. the Form 4 issuers that are joinable to 13F holdings and have a ticker. Price coverage itself needs the Marketplace table (CLO-63).

Loading into Cloud SQL waits for the schema (CLO-46).
