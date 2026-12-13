"""
Materialize the core analysis views as indexed tables, then run their checks.

    python materialize_tables.py <path to snf.db>

Run AFTER create_views.py. Applies sql/materialize/*.sql in name order, then sql/checks/60_*.sql.
Each table is dropped and rebuilt from its view. Close the database everywhere else first.
"""

import sqlite3
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent / "sql"

conn = sqlite3.connect(sys.argv[1])
for path in sorted((ROOT / "materialize").glob("*.sql")):
    start = time.time()
    conn.executescript(path.read_text(encoding="utf-8"))  # executescript commits each script
    print(f"  built {path.stem:<28} {time.time() - start:6.0f}s")

for path in sorted((ROOT / "checks").glob("60_*.sql")):
    for block in path.read_text(encoding="utf-8").split("-- @check"):
        sql = "\n".join(l for l in block.splitlines() if not l.strip().startswith("--")).strip()
        if sql:
            name, value, expect = conn.execute(sql).fetchone()  # (name, value, expectation)
            print(f"  {name:<50} {value!s:>10}   ({expect})")
            
conn.close()