from flask import Flask, request, jsonify, session, send_from_directory, render_template, redirect
from werkzeug.security import generate_password_hash, check_password_hash
from werkzeug.utils import secure_filename
from pathlib import Path
import sqlite3, os, re, secrets

BASE = Path(__file__).resolve().parent
DB_PATH = BASE / 'data' / 'openpay_test.db'
UPLOAD_DIR = BASE / 'static' / 'uploads' / 'avatars'
app = Flask(__name__, static_folder='static', template_folder='templates')
app.secret_key = os.environ.get('OPENPAY_SECRET_KEY', 'CHANGE-THIS-SECRET-BEFORE-DEPLOYMENT')
app.config.update(SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE='Lax', MAX_CONTENT_LENGTH=3 * 1024 * 1024)


def db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def add_column(conn, table, column, definition):
    columns = [row['name'] for row in conn.execute(f'PRAGMA table_info({table})')]
    if column not in columns:
        conn.execute(f'ALTER TABLE {table} ADD COLUMN {column} {definition}')


def init_db():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    with db() as conn:
        conn.execute('''CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT, email TEXT NOT NULL UNIQUE COLLATE NOCASE,
            password_hash TEXT NOT NULL, username TEXT NOT NULL,
            balance_usd REAL NOT NULL DEFAULT 0, balance_eur REAL NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)''')
        conn.execute('''CREATE TABLE IF NOT EXISTS cards (
            id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL,
            card_name TEXT NOT NULL DEFAULT 'OpenPay Subscription Card', masked_number TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'Активна', created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY(user_id) REFERENCES users(id))''')
        conn.execute('''CREATE TABLE IF NOT EXISTS transactions (
            id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL, kind TEXT NOT NULL,
            description TEXT NOT NULL, amount REAL NOT NULL DEFAULT 0, currency TEXT NOT NULL DEFAULT 'USD',
            status TEXT NOT NULL DEFAULT 'Выполнено', created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY(user_id) REFERENCES users(id))''')
        conn.execute('''CREATE TABLE IF NOT EXISTS notifications (
            id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL, title TEXT NOT NULL,
            body TEXT NOT NULL, code TEXT, is_read INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, FOREIGN KEY(user_id) REFERENCES users(id))''')
        add_column(conn, 'users', 'avatar_path', 'TEXT')
        add_column(conn, 'cards', 'balance_usd', 'REAL NOT NULL DEFAULT 0')
        add_column(conn, 'cards', 'balance_eur', 'REAL NOT NULL DEFAULT 0')
        add_column(conn, 'transactions', 'card_id', 'INTEGER')
        exists = conn.execute('SELECT id FROM users WHERE email=?', ('test@openpay.local',)).fetchone()
        if not exists:
            conn.execute('INSERT INTO users(email,password_hash,username,balance_usd,balance_eur) VALUES(?,?,?,?,?)',
                         ('test@openpay.local', generate_password_hash('OpenPayTest123!'), 'OpenPay User', 0, 0))


def current_user():
    user_id = session.get('user_id')
    if not user_id:
        return None
    with db() as conn:
        row = conn.execute('SELECT id,email,username,balance_usd,balance_eur,avatar_path FROM users WHERE id=?', (user_id,)).fetchone()
        return dict(row) if row else None


@app.get('/')
def home():
    return send_from_directory(BASE, 'index(2).html')

@app.get('/foreign-services')
def foreign_services_page():
    return send_from_directory(BASE, 'foreign-services.html')

@app.get('/neural-networks')
def neural_networks_page():
    return send_from_directory(BASE, 'neural-networks.html')

@app.get('/streamings')
def streamings_page():
    return send_from_directory(BASE, 'streamings.html')

@app.get('/apple-services')
def apple_services_page():
    return send_from_directory(BASE, 'apple-services.html')

@app.get('/google-services')
def google_services_page():
    return send_from_directory(BASE, 'google-services.html')

@app.get('/ai-developer-tools')
def ai_developer_tools_page():
    return send_from_directory(BASE, 'ai-developer-tools.html')

@app.get('/category-placeholder')
def category_placeholder():
    section_name = (request.args.get('name') or '').strip().lower()
    if 'программист' in section_name or 'разработчик' in section_name or 'developer' in section_name:
        return redirect('/ai-developer-tools', code=302)
    return send_from_directory(BASE, 'category-placeholder.html')

@app.get('/category/<slug>')
def category_page(slug):
    if slug.lower() in ('ai-developer-tools', 'ai-tools-for-developers', 'developer-tools'):
        return redirect('/ai-developer-tools', code=302)
    if slug.lower() in ('neural-networks', 'neural_networks', 'нейросети'):
        return redirect('/neural-networks', code=302)
    return send_from_directory(BASE, 'category-placeholder.html')

@app.get('/auth')
def auth_page():
    return render_template('auth.html')

@app.get('/account')
def account_page():
    user = current_user()
    if not user:
        return redirect('/auth?next=%2Faccount')
    with db() as conn:
        cards = [dict(row) for row in conn.execute('SELECT * FROM cards WHERE user_id=? ORDER BY id ASC', (user['id'],)).fetchall()]
        transactions = [dict(row) for row in conn.execute('SELECT t.*, (SELECT COUNT(*) FROM cards c2 WHERE c2.user_id=t.user_id AND c2.id<=t.card_id) AS card_number FROM transactions t WHERE t.user_id=? ORDER BY t.id DESC LIMIT 50', (user['id'],)).fetchall()]
        notifications = [dict(row) for row in conn.execute('SELECT * FROM notifications WHERE user_id=? ORDER BY id DESC LIMIT 50', (user['id'],)).fetchall()]
    return render_template('account.html', user=user, cards=cards, transactions=transactions, notifications=notifications)

@app.get('/card-order')
def card_order_page():
    user = current_user()
    if not user:
        return redirect('/auth?next=%2Fcard-order')
    return render_template('card_order.html', user=user)

@app.post('/api/cards/issue')
def issue_test_card():
    user = current_user()
    if not user:
        return jsonify({'error': 'Для оформления карты войдите в аккаунт.'}), 401
    masked = '•••• •••• •••• ' + str(secrets.randbelow(9000) + 1000)
    with db() as conn:
        cur = conn.execute('INSERT INTO cards(user_id,masked_number) VALUES(?,?)', (user['id'], masked))
        conn.execute('INSERT INTO transactions(user_id,kind,description,amount,currency,status,card_id) VALUES(?,?,?,?,?,?,?)',
                     (user['id'], 'card_issue', 'Выпуск виртуальной карты', 490, 'RUB', 'Выполнено', cur.lastrowid))
    return jsonify({'ok': True, 'card_id': cur.lastrowid, 'redirect': '/account'})

@app.post('/api/topup')
def topup():
    user = current_user()
    if not user:
        return jsonify({'error': 'Войдите в аккаунт для пополнения.'}), 401
    data = request.get_json(silent=True) or {}
    try:
        amount = round(float(data.get('amount', 0)), 2)
        card_id = int(data.get('card_id', 0))
    except (TypeError, ValueError):
        return jsonify({'error': 'Проверьте сумму и выбранную карту.'}), 400
    currency = str(data.get('currency', 'USD')).upper()
    if currency not in ('USD', 'EUR') or not (1 <= amount <= 10000):
        return jsonify({'error': 'Укажите сумму от 1 до 10 000 USD/EUR.'}), 400
    column = 'balance_usd' if currency == 'USD' else 'balance_eur'
    with db() as conn:
        card = conn.execute('SELECT id FROM cards WHERE id=? AND user_id=?', (card_id, user['id'])).fetchone()
        if not card:
            return jsonify({'error': 'Выберите карту, принадлежащую вашему аккаунту.'}), 404
        conn.execute(f'UPDATE cards SET {column}={column}+? WHERE id=?', (amount, card_id))
        conn.execute(f'UPDATE users SET {column}={column}+? WHERE id=?', (amount, user['id']))
        conn.execute('INSERT INTO transactions(user_id,kind,description,amount,currency,status,card_id) VALUES(?,?,?,?,?,?,?)',
                     (user['id'], 'topup', 'Тестовое пополнение карты', amount, currency, 'Выполнено', card_id))
    return jsonify({'ok': True, 'redirect': '/account'})

@app.post('/api/profile')
def update_profile():
    user = current_user()
    if not user:
        return jsonify({'error': 'Войдите в аккаунт.'}), 401
    username = (request.form.get('username') or '').strip()
    if not username or len(username) > 32:
        return jsonify({'error': 'Имя пользователя должно содержать от 1 до 32 символов.'}), 400
    avatar = request.files.get('avatar')
    avatar_path = None
    if avatar and avatar.filename:
        ext = Path(secure_filename(avatar.filename)).suffix.lower()
        if ext not in ('.png', '.jpg', '.jpeg', '.webp'):
            return jsonify({'error': 'Загрузите изображение PNG, JPG или WEBP.'}), 400
        UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
        filename = f'user_{user["id"]}_{secrets.token_hex(6)}{ext}'
        avatar.save(UPLOAD_DIR / filename)
        avatar_path = f'/static/uploads/avatars/{filename}'
    with db() as conn:
        if avatar_path:
            conn.execute('UPDATE users SET username=?,avatar_path=? WHERE id=?', (username, avatar_path, user['id']))
        else:
            conn.execute('UPDATE users SET username=? WHERE id=?', (username, user['id']))
    return jsonify({'ok': True})

@app.post('/api/notifications/test-code')
def test_notification_code():
    user = current_user()
    if not user:
        return jsonify({'error': 'Войдите в аккаунт.'}), 401
    code = f'{secrets.randbelow(1000000):06d}'
    with db() as conn:
        conn.execute('INSERT INTO notifications(user_id,title,body,code) VALUES(?,?,?,?)',
                     (user['id'], 'Тестовый код подтверждения', 'Демонстрационное уведомление. В реальном сервисе код будет поступать от платёжной системы.', code))
    return jsonify({'ok': True})

@app.post('/api/notifications/read')
def notifications_read():
    user = current_user()
    if not user:
        return jsonify({'error': 'Войдите в аккаунт.'}), 401
    with db() as conn:
        conn.execute('UPDATE notifications SET is_read=1 WHERE user_id=?', (user['id'],))
    return jsonify({'ok': True})

@app.get('/api/me')
def me():
    user = current_user()
    return jsonify({'authenticated': bool(user), 'user': user})

@app.post('/api/register')
def register():
    data = request.get_json(silent=True) or {}
    if data.get('consent') is not True:
        return jsonify({'error': 'Подтвердите ознакомление с документами.'}), 400
    email = str(data.get('email', '')).strip().lower()
    password = str(data.get('password', ''))
    if not re.fullmatch(r'[^\s@]+@[^\s@]+\.[^\s@]+', email):
        return jsonify({'error': 'Введите корректную электронную почту.'}), 400
    if len(password) < 8:
        return jsonify({'error': 'Пароль должен содержать не менее 8 символов.'}), 400
    username = email.split('@', 1)[0][:32]
    try:
        with db() as conn:
            cur = conn.execute('INSERT INTO users(email,password_hash,username) VALUES(?,?,?)', (email, generate_password_hash(password), username))
            session.clear(); session['user_id'] = cur.lastrowid
    except sqlite3.IntegrityError:
        return jsonify({'error': 'Аккаунт с такой почтой уже существует. Войдите в него.'}), 409
    return jsonify({'ok': True, 'redirect': request.args.get('next') or '/'})

@app.post('/api/login')
def login():
    data = request.get_json(silent=True) or {}
    if data.get('consent') is not True:
        return jsonify({'error': 'Подтвердите ознакомление с документами.'}), 400
    email = str(data.get('email', '')).strip().lower()
    password = str(data.get('password', ''))
    with db() as conn:
        user = conn.execute('SELECT id,password_hash FROM users WHERE email=?', (email,)).fetchone()
    if not user or not check_password_hash(user['password_hash'], password):
        return jsonify({'error': 'Неверная почта или пароль.'}), 401
    session.clear(); session['user_id'] = user['id']
    return jsonify({'ok': True, 'redirect': request.args.get('next') or '/'})

@app.post('/api/logout')
def logout():
    session.clear()
    return jsonify({'ok': True})

@app.get('/<path:filename>')
def static_pages(filename):
    target = (BASE / filename).resolve()
    if BASE.resolve() not in target.parents or not target.is_file():
        return ('Not found', 404)
    return send_from_directory(BASE, filename)

if __name__ == '__main__':
    init_db()
    app.run(host='127.0.0.1', port=5000, debug=True)
