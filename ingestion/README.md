# ingestion/

Python that gets the data in: SEC bulk downloads to Cloud Storage, staging for Snowflake, the live
Form 4 poller and parser (`form4/`, see [`form4/README.md`](form4/README.md)), the CIK–CUSIP–ticker map
(`id_map/`, see [`id_map/README.md`](id_map/README.md)), the Cloud SQL → Snowflake sync (`sync/`) and the
reconciliation scripts (`recon/`). `eda/` holds the EDA scripts behind `docs/eda/`.

The two sections below moved here from the top-level README (CLO-97) unchanged. Run the commands
from the repo root.

## SEC bulk downloads (CLO-33)

`ingestion/sec_download.py` scrapes an SEC dataset page for its `.zip` links,
downloads each file, verifies it, and uploads it to
`gs://$GCS_BUCKET/raw/<source>/<period>/<filename>`.

```bash
# List what would be downloaded; needs no cloud credentials.
./.venv/bin/python ingestion/sec_download.py --source form345 --dry-run

# Download and upload, including the page's field documentation.
./.venv/bin/python ingestion/sec_download.py --source form345 --with-docs
```

| Flag | Meaning |
|---|---|
| `--source` | `form345`, `13f`, `fsn` or `daily` (required) |
| `--dry-run` | list the files and exit, downloading nothing |
| `--only SUBSTRING` | only handle files whose name contains `SUBSTRING` |
| `--limit N` | only handle the first N files |
| `--with-docs` | also fetch the readme / metadata into `raw/<source>/_docs/` |
| `--allow-undated` | accept dataset files whose name names no period |
| `--verbose` | debug logging |

`<period>` comes from the file name: a quarter (`2025q3_form345.zip` ->
`2025q3`), a 13F date range (`01dec2024-28feb2025_form13f.zip`), or an FSN
month (`2025_10_notes.zip` -> `2025m10`). Only the `daily` snapshots carry no
period, and they are filed under the UTC date they were downloaded on. If SEC
ever publishes a dataset file this does not recognise, the run stops rather
than filing it under today's date and downloading it again tomorrow; teach
`period_for()` the new naming, or pass `--allow-undated` to accept it.

The run is restartable. Every file that lands is appended to
`gs://$GCS_BUCKET/manifests/<source>.jsonl` (fields: `source`, `period`, `url`,
`filename`, `bytes`, `sha256`, `downloaded_at_utc`, `gcs_uri`). On the next run a
file is skipped when the manifest knows it *and* the object in GCS has the same
size, so a second pass reports `0 new file(s)`. Downloads stream to a `.part`
file in a temp directory and are only uploaded after the body is complete, so an
interrupted run leaves nothing half-written in the bucket.

Requests carry `SEC_USER_AGENT` from `.env` and are capped at 5 per second
(SEC allows 10). `429` and `5xx` responses and timeouts are retried up to 5
times with exponential backoff.

## Staging for Snowflake (CLO-37)

Snowflake's `COPY` cannot read a `.zip`. `ingestion/sec_stage.py` reads a raw
zip back out of GCS, writes every table it contains as a gzip TSV, and uploads
them to `gs://$GCS_BUCKET/staged/<source>/<period>/<TABLE>.tsv.gz`.

```bash
# List the zips that would be staged.
./.venv/bin/python -m ingestion.sec_stage --source form345 --period 2025q3 --dry-run

# Stage every table in two quarters.
./.venv/bin/python -m ingestion.sec_stage --source form345 --period 2025q3 --period 2025q4

# Stage one table only.
./.venv/bin/python -m ingestion.sec_stage --source form345 --period 2024q4 --only SUBMISSION
```

| Flag | Meaning |
|---|---|
| `--source` | `form345`, `13f` or `fsn` (required) |
| `--period` | period directory under `raw/<source>/`; repeat for more than one (required) |
| `--only TABLE` | only stage this table; repeat for more than one |
| `--dry-run` | list the zips and exit, staging nothing |
| `--force` | re-stage tables that are already in the staged manifest |
| `--verbose` | debug logging |

The output is what the CLO-37 handover agreed on: gzip TSV, UTF-8, header on
the first line, SEC's own column names, which Snowflake reads with
```
FILE_FORMAT = (TYPE = CSV FIELD_DELIMITER = '\t' SKIP_HEADER = 1
               ESCAPE_UNENCLOSED_FIELD = NONE FIELD_OPTIONALLY_ENCLOSED_BY = NONE)
```

The last two options are not optional: SEC's text contains backslashes, and
Snowflake treats `\` as an escape character by default, so a field ending in one
swallows the following tab. `snowflake/01_raw_copy.sql` loads with exactly this
format, and "rows here == records COPY reports" only holds with it. The bytes
are passed through unchanged — no re-encoding, no quoting, no renaming — and
the gzip header carries neither a timestamp nor a path, so staging the same
member twice gives the same sha256.

Which raw zips exist comes from `manifests/<source>.jsonl`, not from listing
the bucket, so a period that was never downloaded fails with the list of
periods that were. Every table that lands is recorded in
`manifests/staged_<source>.jsonl` (fields: `source`, `period`, `table`, `rows`,
`columns`, `ragged_rows`, `raw_bytes`, `gz_bytes`, `sha256`, `source_zip`,
`staged_at_utc`, `gcs_uri`), and a re-run skips a table when the manifest knows
it *and* the object in GCS has the same size.

Two checks run on every table. The uncompressed byte count has to match what
the zip's own directory says the member is, which catches a truncated read. And
`rows` counts lines, which is what `COPY` counts too, so the number in the
manifest is directly comparable with the row count after loading;
`ragged_rows` counts data lines whose field count differs from the header,
which is the warning sign that a field contained a stray tab or newline.

Run the tests with:

```bash
./.venv/bin/python -m pytest ingestion/tests/ -q
```

