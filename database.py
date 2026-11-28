from pathlib import Path
import sqlite3

BASE = Path(__file__).resolve().parent
DB_PATH = BASE / 'data' / 'openpay_test.db'
SCHEMA_PATH = BASE / 'schema.sql'


def db():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute('PRAGMA foreign_keys = ON')
    return conn


def add_column(conn, table, column, definition):
    columns = [row['name'] for row in conn.execute(f'PRAGMA table_info({table})')]
    if column not in columns:
        conn.execute(f'ALTER TABLE {table} ADD COLUMN {column} {definition}')


def init_db():
    if not SCHEMA_PATH.is_file():
        raise FileNotFoundError(f'Не найден SQL-файл схемы: {SCHEMA_PATH}')
    with db() as conn:
        conn.executescript(SCHEMA_PATH.read_text(encoding='utf-8'))
        # Совместимость с базами, созданными предыдущими версиями приложения.
        add_column(conn, 'users', 'avatar_path', 'TEXT')
        add_column(conn, 'cards', 'balance_usd', 'REAL NOT NULL DEFAULT 0')
        add_column(conn, 'cards', 'balance_eur', 'REAL NOT NULL DEFAULT 0')
        add_column(conn, 'transactions', 'card_id', 'INTEGER')
        add_column(conn, 'users', 'account_status', "TEXT NOT NULL DEFAULT 'active'")
        add_column(conn, 'users', 'blocked_at', 'TEXT')
        add_column(conn, 'users', 'blocked_reason', 'TEXT')
