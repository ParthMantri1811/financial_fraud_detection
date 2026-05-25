"""
database.py — SQLite connection and schema setup.

We use one database file (fraud.db) in the project folder.
All amounts in the DB are stored as INTEGER cents.
"""

import sqlite3
from pathlib import Path

# Project root = parent of helpers/
BASE_DIR = Path(__file__).resolve().parent.parent
DB_PATH = BASE_DIR / "fraud.db"
SCHEMA_PATH = BASE_DIR / "schema.sql"


def get_connection() -> sqlite3.Connection:
    """
    Open a connection to SQLite.
    row_factory lets us access columns by name: row["amount_cents"]
    """
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    # Enforce foreign keys (SQLite disables them by default).
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_db() -> None:
    """
    Create tables from schema.sql if they do not exist yet.
    Called once when the Flask app starts.
    If the older schema is detected (e.g. missing counterparty_id in transactions),
    drops existing tables and recreates them.
    """
    if not SCHEMA_PATH.exists():
        raise FileNotFoundError(f"Missing schema file: {SCHEMA_PATH}")

    schema_sql = SCHEMA_PATH.read_text(encoding="utf-8")
    with get_connection() as conn:
        # Check if transactions table exists and has counterparty_id
        table_exists = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='transactions'"
        ).fetchone()
        if table_exists:
            info = conn.execute("PRAGMA table_info(transactions)").fetchall()
            columns = [col["name"] for col in info]
            if "counterparty_id" not in columns:
                # Missing column, reset database schema
                print("Older database schema detected. Resetting database...")
                conn.execute("DROP TABLE IF EXISTS alerts")
                conn.execute("DROP TABLE IF EXISTS detection_runs")
                conn.execute("DROP TABLE IF EXISTS transactions")
                conn.execute("DROP TABLE IF EXISTS upload_batches")

        conn.executescript(schema_sql)
        conn.commit()
