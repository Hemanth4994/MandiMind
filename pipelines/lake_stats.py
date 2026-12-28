"""Print measured facts about the Parquet lake: files, rows, size, years, cities.

    python pipelines/lake_stats.py [lake folder]

Use these numbers (and only these) on a resume or in the README.
"""
import sys

import lake

if __name__ == "__main__":
    s = lake.stats(sys.argv[1] if len(sys.argv) > 1 else "lake")
    if not s["files"]:
        print("the lake is empty")
        sys.exit(0)
    print(f"files:     {s['files']:,} (average {s['avg_file_kb']} KB each)")
    print(f"rows:      {s['rows']:,}")
    print(f"size:      {s['size_mb']} MB on disk")
    print(f"years:     {s['years'][0]} to {s['years'][-1]} ({len(s['years'])} years)")
    print(f"cities:    {s['cities']}")
