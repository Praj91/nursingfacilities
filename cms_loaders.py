"""
Load CMS SNF datasets from the OneDrive "CMS Data/Raw Data" folder into SQLite.

python cms_loaders.py --raw "<Raw Data>" --dry-run
python cms_loaders.py --raw "<Raw Data>" --db "<file>.db" [--only TABLE ...]

Reruns rebuild the tables they load. Other tables in the database are not touched.
"""

import argparse
import io
import re
import sqlite3
import zipfile
from pathlib import Path, PurePosixPath

import pandas as pd

NH = "Nursing Homes Including Rehab services data archives/nursing-homes_annual_*.zip"

# address/contact columns repeated on every measure row (provider_info keeps them)
FACILITY_COLS = {
    "provider_name", "provider_address", "provider_city", "city_town",
    "provider_zip_code", "zip_code", "location",
}

DATASETS = {
    "chow_owners": dict(zips="Skilled Nursing Facility Change of Ownership - Owner Information.zip",
                        files=r"SNF_CHOW_Owners_.*\.csv$", period="quarter", index="enrollment_id"),
    "cost_report": dict(zips="Skilled Nursing Facility Cost Report.zip",
                        files=r"CostReportsnf_.*\.csv$", period="year", index="ccn"),
    "provider_info": dict(zips=NH, files=r"NH_ProviderInfo_.*\.csv$", period="month", index="ccn"),
    "nh_qm_mds": dict(zips=NH, files=r"NH_QualityMsr_MDS_.*\.csv$", period="month", index="ccn",
                      short_stay_only=True),
    "nh_qm_claims": dict(zips=NH, files=r"NH_QualityMsr_Claims_.*\.csv$", period="month", index="ccn",
                         short_stay_only=True),
}

# CMS renamed these columns partway through
RENAMES = {
    "federal_provider_number": "ccn",
    "cms_certification_number_ccn": "ccn",
    "provider_ccn": "ccn",
    "provider_state": "state",
}
MONTHS = ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"]


def clean(col):
    col = re.sub(r"[^a-z0-9]+", "_", col.strip().lower()).strip("_")
    return RENAMES.get(col, col)


def snapshot(path, period):
    """Data period from the path: 2023-Q4 folder, 2024 folder, or Sep2026 in the file name."""
    if period == "quarter" and (m := re.search(r"/(\d{4})-Q([1-4])/", path)):
        return f"{m[1]}-{3 * int(m[2]) - 2:02d}-01"
    if period == "year" and (m := re.search(r"/(\d{4})/", path)):
        return f"{m[1]}-01-01"
    if period == "month_folder" and (m := re.search(r"/(\d{4})-(\d{2})/", path)):
        return f"{m[1]}-{m[2]}-01"
    month = "|".join(MONTHS)
    if period == "month" and (m := re.search(rf"({month})(\d{{4}})", PurePosixPath(path).name, re.I)):
        return f"{m[2]}-{MONTHS.index(m[1].lower()) + 1:02d}-01"
    return None


def find_files(raw, cfg):
    """{snapshot: (zip, inner zip or None, csv name)}. The Nursing Homes archives are
    zips of monthly zips. CMS re-published a few months; the later release wins."""
    found = {}
    for zpath in sorted(Path(raw).glob(cfg["zips"])):
        zf = zipfile.ZipFile(zpath)
        for name in zf.namelist():
            if "__MACOSX" in name:
                continue
            if name.endswith(".zip"):
                inner = zipfile.ZipFile(io.BytesIO(zf.read(name)))
                members = [(name, m) for m in inner.namelist() if "__MACOSX" not in m]
            else:
                members = [(None, name)]
            for inner_name, member in members:
                if not re.search(cfg["files"], PurePosixPath(member).name):
                    continue
                snap = snapshot(member, cfg["period"])
                if snap is None:
                    print(f"  skipped, no date found: {member}")
                else:
                    found[snap] = (zpath, inner_name, member)
    return dict(sorted(found.items()))


def label(source):
    return "::".join(part if isinstance(part, str) else part.name for part in source if part)


def read_csv(zpath, inner_name, member):
    zf = zipfile.ZipFile(zpath)
    if inner_name:
        zf = zipfile.ZipFile(io.BytesIO(zf.read(inner_name)))
    data = zf.read(member)
    # newer CHOW owner files are Windows-1252, everything else is UTF-8
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = data.decode("cp1252", errors="replace")
    df = pd.read_csv(io.StringIO(text), dtype=str)  # str keeps leading zeros in CCNs and ZIPs
    df.columns = [clean(c) for c in df.columns]
    return df


def load(conn, table, raw, cfg):
    conn.execute(f"DROP TABLE IF EXISTS {table}")
    conn.execute("DELETE FROM load_log WHERE table_name = ?", (table,))

    for snap, source in find_files(raw, cfg).items():
        path = label(source)
        df = read_csv(*source)
        rows_read = len(df)
        if cfg.get("short_stay_only"):
            df = df[df["resident_type"] == "Short Stay"].drop(columns=FACILITY_COLS, errors="ignore")
        if "ccn" in df:
            df["ccn"] = df["ccn"].str.strip().str.zfill(6)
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

    date_col = "snapshot_date"
    if table == "chow_owners":
        # Releases are cumulative but older records change or drop out, so keep each
        # distinct record once with the first and last release it appeared in.
        cols = [r[1] for r in conn.execute("PRAGMA table_info(chow_owners)")
                if r[1] not in ("snapshot_date", "source_file")]
        col_list = ", ".join(f'"{c}"' for c in cols)
        conn.execute(f"""CREATE TABLE chow_owners_tmp AS
            SELECT {col_list},
                   MIN(snapshot_date) AS first_seen_snapshot,
                   MAX(snapshot_date) AS last_seen_snapshot,
                   COUNT(DISTINCT snapshot_date) AS n_snapshots
            FROM chow_owners GROUP BY {col_list}""")
        conn.execute("DROP TABLE chow_owners")
        conn.execute("ALTER TABLE chow_owners_tmp RENAME TO chow_owners")
        date_col = "first_seen_snapshot"

    conn.execute(f"CREATE INDEX idx_{table} ON {table} ({cfg['index']}, {date_col})")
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
