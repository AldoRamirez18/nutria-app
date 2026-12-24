import os
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Generator

from dotenv import load_dotenv


PROJECT_ROOT = Path(__file__).resolve().parents[1]
SCHEMA_PATH = PROJECT_ROOT / "database" / "schema.sql"
load_dotenv(PROJECT_ROOT / ".env")
DATABASE_PATH = Path(
    os.environ.get("NUTRIA_DB_PATH", PROJECT_ROOT / "database" / "nutria.db")
)


@contextmanager
def get_connection() -> Generator[sqlite3.Connection, None, None]:
    DATABASE_PATH.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(DATABASE_PATH)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    try:
        yield connection
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


def init_db() -> None:
    schema = SCHEMA_PATH.read_text(encoding="utf-8")
    with get_connection() as connection:
        connection.executescript(schema)
        columns = {
            row["name"]
            for row in connection.execute("PRAGMA table_info(meal_entries)").fetchall()
        }
        if "fdc_id" not in columns:
            connection.execute("ALTER TABLE meal_entries ADD COLUMN fdc_id INTEGER")
        if "data_source" not in columns:
            connection.execute(
                "ALTER TABLE meal_entries ADD COLUMN data_source TEXT NOT NULL DEFAULT 'Manual'"
            )
        connection.execute(
            "INSERT OR IGNORE INTO user_profile (id, name) VALUES (1, 'Mi perfil')"
        )