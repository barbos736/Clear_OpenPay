"""Reset the local OpenPay test database. Run: python reset_test_db.py"""
from pathlib import Path

db_path = Path(__file__).resolve().parent / "data" / "openpay_test.db"
if db_path.exists():
    db_path.unlink()
    print("Тестовая база удалена. Запустите python app.py - база создастся заново.")
else:
    print("База уже чистая: файл openpay_test.db отсутствует.")
