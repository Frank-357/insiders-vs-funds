# CLO-40 · P3-1 spike: which EDGAR feed for new Form 4

Findings and the final choice are in the Linear issue CLO-40.

## Run

```
pip install requests pandas
# poll two Atom-feed variants every 5 min (cover an afternoon through 22:00 ET)
python ingestion/spikes/clo40_edgar_feed/poll_atom.py --interval 300 --hours 8
# Q4: XML URL pattern from a few captured filings
python ingestion/spikes/clo40_edgar_feed/analyze.py xml
# Q1-3, next morning: compare with that day's daily index (count, misses, latency)
python ingestion/spikes/clo40_edgar_feed/analyze.py report 20261105
```

Output goes to `DATA_DIR/clo40/` (`filings_<feed>.jsonl`, `polls_<feed>.jsonl`). `.env` at the repo root needs `SEC_USER_AGENT`.

## Notes for P3-2 (poller)

- `type=4` in `browse-edgar?action=getcurrent` is a **prefix** match (424B2, 485BXT, ...):
  filter forms `4` / `4/A` locally. `owner=only` returns only ownership filings.
- Each filing appears twice in the feed (Issuer and Reporting rows): dedupe by accession.
- Raw XML: list `https://www.sec.gov/Archives/edgar/data/{cik}/{accession_no_dashes}/index.json`
  and take the `.xml` that is **not** under `xslF345X06/` (that one is rendered HTML).
  File names vary (`form4.xml`, `primary_doc.xml`, `form4-11052026_081103.xml`).
