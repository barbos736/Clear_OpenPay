"""Создание двух демонстрационных аккаунтов OpenPay.

Запуск: python seed_test_users.py
Оба аккаунта получают один пароль; в БД сохраняется только его хеш.
"""
from werkzeug.security import generate_password_hash
from database import db, init_db

TEST_PASSWORD = 'OpenPayDemo2026!'
TEST_USERS = (
    ('user.test@openpay.local', 'OpenPay Test User'),
    ('admin.test@openpay.local', 'OpenPay Test Admin'),
)


def main():
    init_db()
    with db() as conn:
        for email, username in TEST_USERS:
            existing = conn.execute(
                'SELECT id FROM users WHERE email = ?', (email,)
            ).fetchone()
            password_hash = generate_password_hash(TEST_PASSWORD)
            if existing:
                conn.execute(
                    'UPDATE users SET password_hash = ?, username = ? WHERE id = ?',
                    (password_hash, username, existing['id'])
                )
                action = 'обновлён'
            else:
                conn.execute(
                    'INSERT INTO users(email, password_hash, username) VALUES (?, ?, ?)',
                    (email, password_hash, username)
                )
                action = 'создан'
            print(f'{email}: {action}')
    print('Готово. Пароль для обоих аккаунтов:', TEST_PASSWORD)
    print('Для администратора добавьте admin.test@openpay.local в OPENPAY_ADMIN_EMAILS.')


if __name__ == '__main__':
    main()
