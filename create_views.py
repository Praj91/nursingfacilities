# create_views.py
import sqlite3, sys
from pathlib import Path

db_path = sys.argv[1]
con = sqlite3.connect(db_path)
for f in sorted(Path("sql/views").glob("*.sql")):
    con.executescript(f.read_text())       
    print(f"applied {f.name}")
con.close()