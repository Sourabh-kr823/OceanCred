"""
Copy all data from the old SQLite database into PostgreSQL.

Run once, from the backend/ folder, after PostgreSQL is running:
    python scripts/sqlite_to_postgres.py sql_app.db postgresql+psycopg://seacred:seacred@localhost:5432/seacred

It creates the tables if needed, copies every row (keeping the same ids),
then moves each id counter past the highest copied id so new rows don't clash.
The target tables must be empty.
"""
import os
import sys

from sqlalchemy import create_engine, func, select, text

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from app import models  # noqa: E402  (registers all tables on Base.metadata)
from app.database import Base  # noqa: E402


def main(sqlite_path: str, postgres_url: str) -> None:
    source = create_engine(f"sqlite:///{sqlite_path}")
    target = create_engine(postgres_url)
    Base.metadata.create_all(target)

    with source.connect() as src, target.begin() as dst:
        for table in Base.metadata.sorted_tables:  # parents before children
            if dst.execute(select(func.count()).select_from(table)).scalar():
                sys.exit(f"Table '{table.name}' in PostgreSQL is not empty. Stopping.")
            source_cols = {c["name"] for c in source.dialect.get_columns(src, table.name)}
            cols = [c for c in table.columns if c.name in source_cols]
            rows = [dict(r._mapping) for r in src.execute(select(*cols))]
            if rows:
                dst.execute(table.insert(), rows)
            print(f"{table.name}: {len(rows)} rows")

            if "id" in table.c:
                # Move the id sequence past the copied ids.
                dst.execute(text(
                    f"SELECT setval(pg_get_serial_sequence('{table.name}', 'id'), "
                    f"COALESCE((SELECT MAX(id) FROM {table.name}), 0) + 1, false)"
                ))
    print("Done.")


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    main(sys.argv[1], sys.argv[2])
