"""
Load SNF Enrollments data into SQLite.

    python cms_loaders_snf.py --raw "<Raw Data>" --dry-run
    python cms_loaders_snf.py --raw "<Raw Data>" --db "<file>.db"

Keep this file next to cms_loaders.py; it reuses that script's functions for file finding and CSV reading.
Reruns rebuild the tables they load. Other tables in the database are not touched.
"""

import argparse
import sqlite3
from pathlib import PurePosixPath

from cms_loaders import find_files, label, read_csv

DATASETS = {
    "snf_enrollments": dict(zips="Skilled Nursing Facility Enrollments.zip",
                            files=r"SNF_Enrollments_.*\.csv$", period="month_folder", index="ccn"),
}


def load(conn, table, raw, cfg):
    files = find_files(raw, cfg)
    if not files:
        print(" no files found, table not touched")
        return

    conn.execute(f"DROP TABLE IF EXISTS {table}")
    conn.execute("DELETE FROM load_log WHERE table_name = ?", (table,))

    for snap, source in files.items():
        path = label(source)
        df = read_csv(*source)
        rows_read = len(df)
        if "ccn" in df:
            df["ccn"] = df["ccn"].str.strip().str.zfill(6)
        else:
            print(f"  warning: no ccn column in {path}")
        df["snapshot_date"] = snap
        df["source_file"] = path

        # CMS adds columns over time; add any new ones to the table before appending
        existing = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
        for col in df.columns:
            if existing and col not in existing:
                conn.execute(f'ALTER TABLE {table} ADD COLUMN "{col}" TEXT')
        df.to_sql(table, conn, if_exists="append", index=False)

        conn.execute("INSERT INTO load_log VALUES (?, ?, ?, ?, ?)",
                     (table, path, snap, rows_read, len(df)))
        print(f"  {snap}  {len(df):>9,} rows  {PurePosixPath(source[2]).name}")

    conn.execute(f"CREATE INDEX idx_{table} ON {table} ({cfg['index']}, snapshot_date)")
    conn.commit()


def main():
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--raw", required=True, help='path to "CMS Data/Raw Data"')
    parser.add_argument("--db", help="SQLite database to write to")
    parser.add_argument("--only", nargs="+", choices=DATASETS, help="load just these tables")
    parser.add_argument("--dry-run", action="store_true", help="list the files without loading")
    args = parser.parse_args()
    if not (args.db or args.dry_run):
        parser.error("--db is required unless using --dry-run")

    conn = None if args.dry_run else sqlite3.connect(args.db)
    if conn:
        conn.execute("""CREATE TABLE IF NOT EXISTS load_log (table_name TEXT, source_file TEXT,
                        snapshot_date TEXT, rows_read INTEGER, rows_loaded INTEGER)""")

    for table in args.only or DATASETS:
        print(table)
        if args.dry_run:
            for snap, source in find_files(args.raw, DATASETS[table]).items():
                print(f"  {snap}  {label(source)}")
        else:
            load(conn, table, args.raw, DATASETS[table])

    if conn:
        conn.close()


if __name__ == "__main__":
    main()
