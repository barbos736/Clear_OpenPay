from pathlib import Path
import sqlite3, json, re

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
        add_column(conn, 'transactions', 'payment_order_id', 'INTEGER')
        # Однократно переносим существующий статический каталог в управляемую таблицу.
        seeded = conn.execute("SELECT setting_value FROM admin_settings WHERE setting_key='catalog_seeded'").fetchone()
        if not seeded:
            index_path = BASE / 'index.html'
            if index_path.is_file():
                html = index_path.read_text(encoding='utf-8')
                match = re.search(r'(?:const|let) openpayDirectoryData\s*=\s*(\[.*?\]);', html, re.S)
                if match:
                    try:
                        items = json.loads(match.group(1))
                    except (ValueError, TypeError):
                        items = []
                    if items:
                        conn.executemany('''INSERT INTO admin_catalog_services
                            (name,category,image_path,sort_order,is_active)
                            VALUES(?,?,?,?,1)''',
                            [(str(item.get('name',''))[:120], str(item.get('cat','other'))[:80],
                              str(item.get('img',''))[:500], index)
                             for index, item in enumerate(items) if item.get('name')])
            conn.execute("INSERT OR REPLACE INTO admin_settings(setting_key,setting_value) VALUES('catalog_seeded','1')")

        add_column(conn, 'users', 'account_status', "TEXT NOT NULL DEFAULT 'active'")
        add_column(conn, 'users', 'blocked_at', 'TEXT')
        add_column(conn, 'users', 'blocked_reason', 'TEXT')
