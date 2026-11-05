# CLO-48 · P5-1 spike: CUSIP → ticker / CIK sources

Measures how well free sources map 13F CUSIPs to tickers and SEC CIKs.
Decision, coverage table and known gaps are in the Linear issue CLO-48.

## Run

```
pip install requests pandas tabulate
python ingestion/spikes/clo48_id_map/s1_download.py      # latest 13F data set + SEC ticker file
python ingestion/spikes/clo48_id_map/s2_sample.py        # top 1,000 + random 200 CUSIPs
python ingestion/spikes/clo48_id_map/s3_openfigi.py      # OpenFIGI (~6 min without key)
python ingestion/spikes/clo48_id_map/s3b_openfigi_us.py  # re-query: exchCode=US, ID_CINS
python ingestion/spikes/clo48_id_map/s4_form345.py 8     # ticker->CIK from 8 quarters of Form 3/4/5
python ingestion/spikes/clo48_id_map/s5_evaluate.py > report.md
```

`.env` at the repo root needs `SEC_USER_AGENT`; optional `DATA_DIR` (keep it outside
OneDrive/iCloud) and `OPENFIGI_API_KEY` (free key, ~100x faster). OpenFIGI responses are
cached in `DATA_DIR/clo48/*.jsonl`, so reruns don't hit the API again.

## Mapping rules learned (carry into P5-2)

1. Free OpenFIGI returns only some listings; collect candidate tickers from all of them.
2. Foreign-listing tickers collide with unrelated US tickers (`AVBC` Vienna = AvalonBay,
   `AVBC` NYSE = Avidia Bancorp). US listings (`exchCode` starting with `U`) are trusted;
   foreign ones need issuer-name similarity ≥ 0.6. The primary US-composite ticker wins.
3. CUSIPs starting with a letter are CINS → `idType=ID_CINS`.
4. Fuzzy name matching is unsafe (0.94 gave EXCO → ESCO); exact normalized names only.
5. SEC's ticker file is current-only (XOM now → new holding-company CIK; tickers get
   reused). Prefer the issuer CIK that Form 4 filings used at that date.
