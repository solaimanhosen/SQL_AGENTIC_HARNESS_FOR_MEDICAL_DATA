"""Build a dataset's SQLite database from its source files.

This module is the only component that writes to the databases. Everything else opens them
read-only. A database is built in a temporary file and moved into place only after every
table loads and its row count matches the source file, so a failed run never leaves a
half-built database behind. Building one dataset never touches another's database.

Run it from the Backend folder, which is where the package is importable from:

    .venv/bin/python -m sql_agent.load_data                  # Synthea, from data/synthea
    .venv/bin/python -m sql_agent.load_data --dataset um     # UM, from data/um
    .venv/bin/python -m sql_agent.load_data --source-dir /path/to/csvs --db /path/to/out.db

The source and database paths themselves come from settings and do not depend on the
current directory, so the same command always reads and writes the same files.
"""

from __future__ import annotations

import argparse
import csv
import os
import re
import sqlite3
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import openpyxl
import pandas as pd
from sqlalchemy import create_engine

from .config import ConfigError, load_settings
from .datasets import DATASET_IDS, get_dataset
from .datasets.um import SOURCES as UM_SOURCES

# Pandas reads any column containing blanks as floating point, which turns clinical codes
# into values like 44054006.0. Columns whose values are money, coordinates or averages keep
# that floating point type. Everything else that holds only whole numbers becomes an integer.
DECIMAL_NAME_PATTERN = re.compile(
    r"(cost|amount|payment|adjustment|transfer|outstanding|revenue|coverage"
    r"|expense|income|price|charge|avg|lat|lon)s?$"
)

# Single column indexes, created on every table that has the column.
INDEXED_COLUMNS = (
    "id", "patient", "encounter", "code", "start", "date", "claimid",
    "patientid", "providerid", "organization", "provider", "payer", "servicedate",
)

# Composite indexes for the joins the agent runs most often.
COMPOSITE_INDEXES = {
    "encounters": [("patient", "encounterclass"), ("patient", "start")],
    "conditions": [("patient", "code")],
    "observations": [("patient", "code")],
    "medications": [("patient", "code")],
    "procedures": [("patient", "code")],
}

# The UM files' money columns: rates, savings and fees. They are stored as decimals even when
# every value is whole, so arithmetic on them never turns into integer division.
UM_DECIMAL_PATTERN = re.compile(r"(rate_per_day|rate_per_unit|savings|fee_per_review|total_fees)$")

# UM joins on case and member ids, rate tables join on review and service type, and the ICD-10
# chapters join on the diagnosis code.
UM_INDEXED_COLUMNS = (
    "case_id", "member_id", "original_case_id", "review_type", "service_type",
    "primary_diagnosis_code", "icd10_code",
)


class LoadError(RuntimeError):
    """Raised when the loaded data does not match the source files."""


@dataclass(frozen=True)
class Source:
    """One file and the table it becomes."""

    table: str
    path: Path
    read: Callable[[Path], pd.DataFrame]
    count: Callable[[Path], int]
    """Counts the file's data rows independently of how pandas read it."""


@dataclass(frozen=True)
class TableLoad:
    name: str
    rows: int
    columns: int
    source_rows: int
    integer_columns: tuple[str, ...]

    @property
    def ok(self) -> bool:
        return self.rows == self.source_rows


def count_csv_rows(path: Path) -> int:
    """Count data rows with the csv module, independently of how pandas parsed the file."""
    with path.open(newline="", encoding="utf-8") as handle:
        reader = csv.reader(handle)
        next(reader, None)  # header
        return sum(1 for _ in reader)


def count_excel_rows(path: Path) -> int:
    """Count the first sheet's data rows with openpyxl, independently of pandas."""
    workbook = openpyxl.load_workbook(path, read_only=True, data_only=True)
    try:
        rows = workbook.worksheets[0].iter_rows(values_only=True)
        next(rows, None)  # header
        return sum(1 for row in rows if any(value is not None for value in row))
    finally:
        workbook.close()


def read_excel(path: Path) -> pd.DataFrame:
    return pd.read_excel(path, sheet_name=0, engine="openpyxl")


def normalize_frame(
    frame: pd.DataFrame, decimal_pattern: re.Pattern = DECIMAL_NAME_PATTERN, *, decimals_always: bool = False
) -> tuple[pd.DataFrame, tuple[str, ...]]:
    """Lower-case column names and store whole-number code columns as integers.

    With `decimals_always`, columns matching the decimal pattern are stored as decimals even
    when pandas read them as whole numbers.
    """
    frame.columns = [str(c).strip().lower() for c in frame.columns]
    converted: list[str] = []
    for column in frame.columns:
        values = frame[column]
        if decimals_always and decimal_pattern.search(column) and pd.api.types.is_numeric_dtype(values):
            frame[column] = values.astype("float64")
            continue
        if not pd.api.types.is_float_dtype(values) or decimal_pattern.search(column):
            continue
        present = values.dropna()
        if present.empty or not (present % 1 == 0).all():
            continue
        frame[column] = values.astype("Int64")
        converted.append(column)
    return frame, tuple(converted)


def create_indexes(
    conn: sqlite3.Connection,
    indexed_columns: tuple[str, ...] = INDEXED_COLUMNS,
    composite_indexes: dict[str, list[tuple[str, ...]]] | None = None,
) -> int:
    """Create the indexes the agent's joins and filters rely on. Returns how many exist."""
    composite_indexes = COMPOSITE_INDEXES if composite_indexes is None else composite_indexes
    created = 0
    tables = [
        row[0]
        for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
        )
    ]
    for table in tables:
        columns = {row[1] for row in conn.execute(f'PRAGMA table_info("{table}")')}
        wanted = [(column,) for column in indexed_columns if column in columns]
        wanted += [combo for combo in composite_indexes.get(table, []) if set(combo) <= columns]
        for combo in wanted:
            name = f"idx_{table}_{'_'.join(combo)}"
            targets = ", ".join(f'"{column}"' for column in combo)
            conn.execute(f'CREATE INDEX IF NOT EXISTS "{name}" ON "{table}" ({targets})')
            created += 1
    conn.execute("ANALYZE")
    conn.commit()
    return created


def load_database(csv_dir: Path, db_path: Path, verbose: bool = True) -> list[TableLoad]:
    """Load every CSV in csv_dir into db_path, as Synthea is. Raises LoadError if any row count disagrees."""
    csv_files = sorted(csv_dir.glob("*.csv"))
    if not csv_files:
        raise FileNotFoundError(f"No CSV files found in {csv_dir}")
    sources = [Source(path.stem.strip().lower(), path, pd.read_csv, count_csv_rows) for path in csv_files]
    return build_database(sources, db_path, verbose=verbose)


def load_um(source_dir: Path, db_path: Path, verbose: bool = True) -> list[TableLoad]:
    """Load the UM package's nine files into db_path, each into its named table."""
    missing = [name for name, _ in UM_SOURCES if not (source_dir / name).is_file()]
    if missing:
        raise FileNotFoundError(f"Missing from {source_dir}: {', '.join(missing)}")
    sources = []
    for name, table in UM_SOURCES:
        path = source_dir / name
        if path.suffix == ".csv":
            sources.append(Source(table, path, pd.read_csv, count_csv_rows))
        else:
            sources.append(Source(table, path, read_excel, count_excel_rows))
    return build_database(
        sources,
        db_path,
        decimal_pattern=UM_DECIMAL_PATTERN,
        decimals_always=True,
        indexed_columns=UM_INDEXED_COLUMNS,
        composite_indexes={},
        verbose=verbose,
    )


LOADERS: dict[str, Callable[[Path, Path, bool], list[TableLoad]]] = {"synthea": load_database, "um": load_um}


def build_database(
    sources: list[Source],
    db_path: Path,
    *,
    decimal_pattern: re.Pattern = DECIMAL_NAME_PATTERN,
    decimals_always: bool = False,
    indexed_columns: tuple[str, ...] = INDEXED_COLUMNS,
    composite_indexes: dict[str, list[tuple[str, ...]]] | None = None,
    verbose: bool = True,
) -> list[TableLoad]:
    """Load each source into its table in a staging file, check the counts, then swap it into place."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    staging_path = db_path.with_name(db_path.name + ".tmp")
    staging_path.unlink(missing_ok=True)

    try:
        engine = create_engine(f"sqlite:///{staging_path}")
        try:
            frames: dict[str, tuple[int, tuple[str, ...], Source]] = {}
            for source in sources:
                frame, integer_columns = normalize_frame(
                    source.read(source.path), decimal_pattern, decimals_always=decimals_always
                )
                frame.to_sql(source.table, engine, if_exists="replace", index=False)
                frames[source.table] = (len(frame.columns), integer_columns, source)
                if verbose:
                    print(f"  loaded {source.table:<22} {len(frame):>7,} rows")
        finally:
            engine.dispose()

        conn = sqlite3.connect(staging_path)
        try:
            index_count = create_indexes(conn, indexed_columns, composite_indexes)
            loads = [
                TableLoad(
                    name=table,
                    rows=conn.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0],
                    columns=column_count,
                    source_rows=source.count(source.path),
                    integer_columns=integer_columns,
                )
                for table, (column_count, integer_columns, source) in frames.items()
            ]
        finally:
            conn.close()

        mismatched = [load for load in loads if not load.ok]
        if mismatched:
            detail = ", ".join(f"{m.name}: {m.rows} loaded vs {m.source_rows} in the file" for m in mismatched)
            raise LoadError(f"Row counts do not match the source files ({detail})")
    except BaseException:
        staging_path.unlink(missing_ok=True)
        raise

    os.replace(staging_path, db_path)
    if verbose:
        print(f"  created {index_count} indexes")
    return loads


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--dataset", choices=DATASET_IDS, help="build this dataset instead of SQL_AGENT_DATASET")
    parser.add_argument("--source-dir", "--csv-dir", type=Path, help="folder of source files, instead of the dataset's own")
    parser.add_argument("--db", type=Path, help="database file to write")
    parser.add_argument("--quiet", action="store_true", help="only print the summary")
    args = parser.parse_args(argv)

    try:
        settings = load_settings()
    except ConfigError as exc:
        print(f"Settings error: {exc}", file=sys.stderr)
        return 1

    dataset = get_dataset(args.dataset or settings.dataset)
    source_dir = args.source_dir or dataset.source_dir(settings)
    db_path = args.db or dataset.db_path(settings)

    print(f"Loading {dataset.label} from {source_dir} into {db_path}")
    started = time.monotonic()
    try:
        loads = LOADERS[dataset.id](source_dir, db_path, not args.quiet)
    except (FileNotFoundError, LoadError) as exc:
        print(f"Load failed: {exc}", file=sys.stderr)
        return 1

    total_rows = sum(load.rows for load in loads)
    integer_columns = sum(len(load.integer_columns) for load in loads)
    size_mb = db_path.stat().st_size / 1_000_000
    print(
        f"\nLoaded {len(loads)} tables, {total_rows:,} rows in {time.monotonic() - started:.1f}s. "
        f"Row counts match the source files.\n"
        f"{integer_columns} code columns stored as integers. Database size {size_mb:.1f} MB."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
