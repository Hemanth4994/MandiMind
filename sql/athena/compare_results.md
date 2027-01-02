# Athena: raw table against curated table (2027-01-02)

Measured by `python pipelines/athena_compare.py` in the workgroup `mandimind`. Every value is the middle of 3 runs. A change below 0% means the curated table is better.

| Question | Data scanned raw (MB) | Data scanned curated (MB) | Change | Engine time raw (ms) | Engine time curated (ms) | Change | Same answer |
|---|---|---|---|---|---|---|---|
| All data | 14.01 | 13.76 | -2% | 2234 | 726 | -68% | yes |
| One year | 1.26 | 1.24 | -2% | 716 | 497 | -31% | yes |
| One city and year | 0.01 | 0.03 | +153% | 575 | 489 | -15% | yes |

## All runs (engine time in ms)

| Question | Table | Run 1 | Run 2 | Run 3 |
|---|---|---|---|---|
| All data | raw | 2234 | 2194 | 2236 |
| All data | curated | 726 | 784 | 521 |
| One year | raw | 924 | 688 | 716 |
| One year | curated | 478 | 497 | 536 |
| One city and year | raw | 633 | 575 | 529 |
| One city and year | curated | 545 | 471 | 489 |
