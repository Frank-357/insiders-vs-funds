| Query | Table layout | Partitions scanned | MB scanned | Execution, median ms | Elapsed, median ms |
|---|---|--:|--:|--:|--:|
| One company's Form 4 lines (MCP txn_summary_sql, issuer_cik = ...) | MART table as loaded | 11 / 12 | 54.3 | 65 | 116 |
| One company's Form 4 lines (MCP txn_summary_sql, issuer_cik = ...) | copy sorted by issuer_cik | 1 / 8 | 2.0 | 25 | 172 |
| One company's Form 4 lines (MCP txn_summary_sql, issuer_cik = ...) | copy sorted by quarter | 8 / 8 | 55.6 | 54 | 112 |
| One quarter's insider-selling lines (06, quarter = ...) | MART table as loaded | 11 / 12 | 10.6 | 59 | 238 |
| One quarter's insider-selling lines (06, quarter = ...) | copy sorted by issuer_cik | 8 / 8 | 40.4 | 81 | 216 |
| One quarter's insider-selling lines (06, quarter = ...) | copy sorted by quarter | 1 / 8 | 3.8 | 54 | 347 |
