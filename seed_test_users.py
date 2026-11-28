"""Создание трёх демонстрационных аккаунтов OpenPay.

Запуск: python seed_test_users.py
Пароли сохраняются в БД только в виде хешей.
Главный администратор: OPENPAY_ADMIN_EMAILS=root.admin@openpay.local
"""
from werkzeug.security import generate_password_hash
from database import db, init_db

TEST_PASSWORD = 'OpenPayDemo2026!'
TEST_USERS = (
    ('root.admin@openpay.local', 'Главный администратор OpenPay', 'superadmin'),
    ('admin.test@openpay.local', 'Администратор поддержки', 'support'),
    ('user.test@openpay.local', 'Тестовый пользователь', None),
)


def main():
    init_db()
    with db() as conn:
        # Старый тестовый адрес поддержки больше не должен иметь административную роль.
        legacy_support = conn.execute('SELECT id FROM users WHERE email=?',
                                      ('support.test@openpay.local',)).fetchone()
        if legacy_support:
            conn.execute('DELETE FROM admin_accounts WHERE user_id=?', (legacy_support['id'],))
        for email, username, role in TEST_USERS:
            existing = conn.execute('SELECT id FROM users WHERE email = ?', (email,)).fetchone()
            password_hash = generate_password_hash(TEST_PASSWORD)
            if existing:
                user_id = existing['id']
                conn.execute("UPDATE users SET password_hash=?, username=?, account_status='active' WHERE id=?",
                             (password_hash, username, user_id))
                action = 'обновлён'
            else:
                cur = conn.execute('INSERT INTO users(email,password_hash,username) VALUES(?,?,?)',
                                   (email, password_hash, username))
                user_id = cur.lastrowid
                action = 'создан'
            if role == 'support':
                conn.execute('''INSERT INTO admin_accounts(user_id,role_name,is_active)
                    VALUES(?, 'support', 1)
                    ON CONFLICT(user_id) DO UPDATE SET role_name='support',is_active=1,updated_at=CURRENT_TIMESTAMP''',
                    (user_id,))
            elif role == 'superadmin':
                conn.execute('DELETE FROM admin_accounts WHERE user_id=?', (user_id,))
            elif role is None:
                conn.execute('DELETE FROM admin_accounts WHERE user_id=?', (user_id,))
            print(f'{email}: {action}; роль: {role or "пользователь"}')
    print('Пароль для всех трёх аккаунтов:', TEST_PASSWORD)
    print('PowerShell перед запуском приложения: $env:OPENPAY_ADMIN_EMAILS="root.admin@openpay.local"')
    print('Затем: python app.py')


if __name__ == '__main__':
    main()
