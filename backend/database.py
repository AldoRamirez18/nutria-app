import os
from pathlib import Path
from typing import Generator

from dotenv import load_dotenv
from sqlalchemy import Engine, URL, create_engine, inspect, text
from sqlalchemy.orm import Session, sessionmaker

from .models import Base, User


PROJECT_ROOT = Path(__file__).resolve().parents[1]
load_dotenv(PROJECT_ROOT / ".env")
DATABASE_PATH = Path(
    os.environ.get("NUTRIA_DB_PATH", PROJECT_ROOT / "database" / "nutria.db")
)

engine: Engine | None = None
SessionLocal: sessionmaker[Session] | None = None


def _database_engine() -> Engine:
    database_url = os.environ.get("DATABASE_URL", "").strip()
    if database_url:
        if database_url.startswith("postgres://"):
            database_url = database_url.replace(
                "postgres://", "postgresql+psycopg://", 1
            )
        elif database_url.startswith("postgresql://"):
            database_url = database_url.replace(
                "postgresql://", "postgresql+psycopg://", 1
            )
        return create_engine(database_url, pool_pre_ping=True)

    DATABASE_PATH.parent.mkdir(parents=True, exist_ok=True)
    return create_engine(
        URL.create("sqlite", database=str(DATABASE_PATH)),
        connect_args={"check_same_thread": False},
    )


def _migrate_legacy_columns(database_engine: Engine) -> None:
    tables = set(inspect(database_engine).get_table_names())
    legacy_columns = {
        "weight_logs": {"user_id": "INTEGER REFERENCES users(id)"},
        "food_inventory": {"user_id": "INTEGER REFERENCES users(id)"},
        "meal_entries": {
            "fdc_id": "INTEGER",
            "data_source": "TEXT NOT NULL DEFAULT 'Manual'",
            "user_id": "INTEGER REFERENCES users(id)",
        },
    }

    with database_engine.begin() as connection:
        for table, columns_to_add in legacy_columns.items():
            if table not in tables:
                continue
            existing_columns = {
                column["name"] for column in inspect(connection).get_columns(table)
            }
            for column, definition in columns_to_add.items():
                if column not in existing_columns:
                    connection.execute(
                        text(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")
                    )
            connection.execute(
                text(
                    f"CREATE INDEX IF NOT EXISTS ix_{table}_user_id ON {table}(user_id)"
                )
            )


def _migrate_legacy_data(database_engine: Engine, admin: User) -> None:
    tables = set(inspect(database_engine).get_table_names())
    with database_engine.begin() as connection:
        if "user_profile" in tables:
            legacy_profile = connection.execute(
                text("SELECT name, height_cm FROM user_profile WHERE id = 1")
            ).mappings().first()
            if legacy_profile is not None:
                profile = connection.execute(
                    text(
                        """
                        SELECT id, name, height_cm
                        FROM user_profiles
                        WHERE user_id = :user_id
                        """
                    ),
                    {"user_id": admin.id},
                ).mappings().first()
                if profile is None:
                    connection.execute(
                        text(
                            """
                            INSERT INTO user_profiles
                                (user_id, name, height_cm, created_at, updated_at)
                            VALUES
                                (:user_id, :name, :height_cm, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)
                            """
                        ),
                        {
                            "user_id": admin.id,
                            "name": legacy_profile["name"],
                            "height_cm": legacy_profile["height_cm"],
                        },
                    )
                elif profile["name"] == admin.username and profile["height_cm"] is None:
                    connection.execute(
                        text(
                            """
                            UPDATE user_profiles
                            SET name = :name, height_cm = :height_cm
                            WHERE user_id = :user_id
                            """
                        ),
                        {
                            "user_id": admin.id,
                            "name": legacy_profile["name"],
                            "height_cm": legacy_profile["height_cm"],
                        },
                    )

        for table in ("weight_logs", "food_inventory", "meal_entries"):
            if table in tables:
                connection.execute(
                    text(f"UPDATE {table} SET user_id = :user_id WHERE user_id IS NULL"),
                    {"user_id": admin.id},
                )


def init_db() -> None:
    global engine, SessionLocal
    if engine is not None:
        engine.dispose()
    engine = _database_engine()
    if engine.dialect.name == "sqlite":
        from sqlalchemy import event

        @event.listens_for(engine, "connect")
        def enable_sqlite_foreign_keys(dbapi_connection, _) -> None:
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA foreign_keys = ON")
            cursor.close()

    Base.metadata.create_all(engine)
    _migrate_legacy_columns(engine)
    SessionLocal = sessionmaker(bind=engine, expire_on_commit=False)


def get_db() -> Generator[Session, None, None]:
    if SessionLocal is None:
        init_db()
    if SessionLocal is None:
        raise RuntimeError("La base de datos no pudo inicializarse.")
    session = SessionLocal()
    try:
        yield session
    finally:
        session.close()


def migrate_legacy_data_for_admin(admin: User) -> None:
    if engine is None:
        raise RuntimeError("La base de datos no se ha inicializado.")
    _migrate_legacy_data(engine, admin)
