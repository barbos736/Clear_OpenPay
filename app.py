from flask import Flask, request, jsonify, session, send_from_directory, render_template, redirect
from werkzeug.security import generate_password_hash, check_password_hash
from werkzeug.utils import secure_filename
from pathlib import Path
import sqlite3, os, re, secrets

BASE = Path(__file__).resolve().parent
DB_PATH = BASE / 'data' / 'openpay_test.db'
UPLOAD_DIR = BASE / 'static' / 'uploads' / 'avatars'
SUPPORT_UPLOAD_DIR = BASE / 'data' / 'support_uploads'
app = Flask(__name__, static_folder='static', template_folder='.')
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
        conn.execute("""CREATE TABLE IF NOT EXISTS support_tickets (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            public_id TEXT UNIQUE,
            user_id INTEGER NOT NULL,
            subject TEXT NOT NULL,
            category TEXT NOT NULL,
            priority TEXT NOT NULL DEFAULT 'Средний',
            status TEXT NOT NULL DEFAULT 'Новое',
            assigned_to INTEGER,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            resolved_at TEXT,
            FOREIGN KEY(user_id) REFERENCES users(id),
            FOREIGN KEY(assigned_to) REFERENCES users(id)
        )""")
        conn.execute("""CREATE TABLE IF NOT EXISTS support_messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ticket_id INTEGER NOT NULL,
            sender_user_id INTEGER NOT NULL,
            is_internal INTEGER NOT NULL DEFAULT 0,
            body TEXT NOT NULL DEFAULT '',
            attachment_path TEXT,
            attachment_name TEXT,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY(ticket_id) REFERENCES support_tickets(id),
            FOREIGN KEY(sender_user_id) REFERENCES users(id)
        )""")
        conn.execute("""CREATE TABLE IF NOT EXISTS support_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ticket_id INTEGER NOT NULL,
            actor_user_id INTEGER NOT NULL,
            event_type TEXT NOT NULL,
            details TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY(ticket_id) REFERENCES support_tickets(id),
            FOREIGN KEY(actor_user_id) REFERENCES users(id)
        )""")
        conn.execute('CREATE INDEX IF NOT EXISTS idx_support_tickets_user_updated ON support_tickets(user_id, updated_at)')
        conn.execute('CREATE INDEX IF NOT EXISTS idx_support_tickets_status_updated ON support_tickets(status, updated_at)')
        conn.execute('CREATE INDEX IF NOT EXISTS idx_support_messages_ticket_id ON support_messages(ticket_id, id)')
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


def configured_admin_emails():
    return {
        item.strip().casefold()
        for item in os.environ.get('OPENPAY_ADMIN_EMAILS', '').split(',')
        if item.strip()
    }


def is_admin_user(user):
    return bool(user and user.get('email', '').casefold() in configured_admin_emails())


def save_support_attachment(upload):
    if not upload or not upload.filename:
        return None, None
    original_name = secure_filename(upload.filename)
    extension = Path(original_name).suffix.lower()
    if extension not in ('.png', '.jpg', '.jpeg', '.webp', '.pdf'):
        raise ValueError('Прикрепить можно изображение PNG, JPG, WEBP или PDF.')
    SUPPORT_UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    filename = f'{secrets.token_hex(16)}{extension}'
    upload.save(SUPPORT_UPLOAD_DIR / filename)
    return f'/support/attachments/{filename}', original_name[:180]


def add_support_event(conn, ticket_id, actor_id, event_type, details=''):
    conn.execute(
        'INSERT INTO support_events(ticket_id,actor_user_id,event_type,details) VALUES(?,?,?,?)',
        (ticket_id, actor_id, event_type, details[:500])
    )


def support_messages_for(ticket_id, include_internal=False):
    sql = """SELECT m.*, u.username AS sender_name, u.email AS sender_email
             FROM support_messages m JOIN users u ON u.id=m.sender_user_id
             WHERE m.ticket_id=?"""
    if not include_internal:
        sql += ' AND m.is_internal=0'
    sql += ' ORDER BY m.id ASC'
    with db() as conn:
        return [dict(row) for row in conn.execute(sql, (ticket_id,)).fetchall()]


@app.get('/support/attachments/<path:filename>')
def support_attachment(filename):
    user = current_user()
    if not user:
        return ('Требуется авторизация.', 401)
    safe_name = secure_filename(filename)
    if safe_name != filename:
        return ('Not found', 404)
    attachment_path = f'/support/attachments/{safe_name}'
    with db() as conn:
        row = conn.execute("""SELECT t.user_id,m.is_internal,m.attachment_name
            FROM support_messages m JOIN support_tickets t ON t.id=m.ticket_id
            WHERE m.attachment_path=? LIMIT 1""", (attachment_path,)).fetchone()
    if not row:
        return ('Not found', 404)
    if not is_admin_user(user) and (row['user_id'] != user['id'] or row['is_internal']):
        return ('Доступ запрещён.', 403)
    return send_from_directory(SUPPORT_UPLOAD_DIR, safe_name, as_attachment=True,
                               download_name=row['attachment_name'] or safe_name)


@app.get('/admin/support')
def admin_support_page():
    user = current_user()
    if not user:
        return redirect('/auth?next=%2Fadmin%2Fsupport')
    if not is_admin_user(user):
        return ('<h1>Доступ запрещён</h1><p>Адрес этого аккаунта не включён в OPENPAY_ADMIN_EMAILS.</p><p><a href="/account">Вернуться в личный кабинет</a></p>', 403)
    return render_template('admin_support.html', user=user)


@app.get('/api/support/tickets')
def support_ticket_list():
    user = current_user()
    if not user:
        return jsonify({'error': 'Войдите в аккаунт.'}), 401
    with db() as conn:
        rows = conn.execute("""SELECT t.*,
            (SELECT body FROM support_messages m WHERE m.ticket_id=t.id AND m.is_internal=0 ORDER BY m.id DESC LIMIT 1) AS last_message,
            (SELECT created_at FROM support_messages m WHERE m.ticket_id=t.id AND m.is_internal=0 ORDER BY m.id DESC LIMIT 1) AS last_message_at
            FROM support_tickets t WHERE t.user_id=? ORDER BY t.updated_at DESC, t.id DESC""",
            (user['id'],)).fetchall()
    return jsonify({'tickets': [dict(row) for row in rows]})


@app.get('/api/support/tickets/<int:ticket_id>')
def support_ticket_detail(ticket_id):
    user = current_user()
    if not user:
        return jsonify({'error': 'Войдите в аккаунт.'}), 401
    with db() as conn:
        ticket = conn.execute('SELECT * FROM support_tickets WHERE id=? AND user_id=?',
                              (ticket_id, user['id'])).fetchone()
    if not ticket:
        return jsonify({'error': 'Обращение не найдено.'}), 404
    return jsonify({'ticket': dict(ticket), 'messages': support_messages_for(ticket_id, False)})


@app.post('/api/support/tickets')
def support_ticket_create():
    user = current_user()
    if not user:
        return jsonify({'error': 'Войдите в аккаунт.'}), 401
    subject = (request.form.get('subject') or '').strip()
    category = (request.form.get('category') or '').strip()
    body = (request.form.get('message') or '').strip()
    categories = ('Карты', 'Пополнение', 'Платежи', 'Аккаунт', 'Другое')
    if not 5 <= len(subject) <= 120:
        return jsonify({'error': 'Тема должна содержать от 5 до 120 символов.'}), 400
    if category not in categories:
        return jsonify({'error': 'Выберите категорию обращения.'}), 400
    if not 3 <= len(body) <= 5000:
        return jsonify({'error': 'Сообщение должно содержать от 3 до 5000 символов.'}), 400
    try:
        attachment_path, attachment_name = save_support_attachment(request.files.get('attachment'))
    except ValueError as exc:
        return jsonify({'error': str(exc)}), 400
    with db() as conn:
        cur = conn.execute('INSERT INTO support_tickets(user_id,subject,category) VALUES(?,?,?)',
                           (user['id'], subject, category))
        ticket_id = cur.lastrowid
        public_id = f'OP-{ticket_id:06d}'
        conn.execute('UPDATE support_tickets SET public_id=? WHERE id=?', (public_id, ticket_id))
        conn.execute('''INSERT INTO support_messages
            (ticket_id,sender_user_id,is_internal,body,attachment_path,attachment_name)
            VALUES(?,?,0,?,?,?)''',
            (ticket_id, user['id'], body, attachment_path, attachment_name))
        add_support_event(conn, ticket_id, user['id'], 'created', 'Пользователь создал обращение')
    return jsonify({'ok': True, 'ticket_id': ticket_id, 'public_id': public_id}), 201


@app.post('/api/support/tickets/<int:ticket_id>/messages')
def support_ticket_reply(ticket_id):
    user = current_user()
    if not user:
        return jsonify({'error': 'Войдите в аккаунт.'}), 401
    body = (request.form.get('message') or '').strip()
    if not body and not (request.files.get('attachment') and request.files['attachment'].filename):
        return jsonify({'error': 'Напишите сообщение или прикрепите файл.'}), 400
    if len(body) > 5000:
        return jsonify({'error': 'Сообщение не должно превышать 5000 символов.'}), 400
    try:
        attachment_path, attachment_name = save_support_attachment(request.files.get('attachment'))
    except ValueError as exc:
        return jsonify({'error': str(exc)}), 400
    with db() as conn:
        ticket = conn.execute('SELECT id,status FROM support_tickets WHERE id=? AND user_id=?',
                              (ticket_id, user['id'])).fetchone()
        if not ticket:
            return jsonify({'error': 'Обращение не найдено.'}), 404
        conn.execute('''INSERT INTO support_messages
            (ticket_id,sender_user_id,is_internal,body,attachment_path,attachment_name)
            VALUES(?,?,0,?,?,?)''',
            (ticket_id, user['id'], body, attachment_path, attachment_name))
        conn.execute("""UPDATE support_tickets SET status='Ожидает ответа поддержки',
            updated_at=CURRENT_TIMESTAMP,resolved_at=NULL WHERE id=?""", (ticket_id,))
        add_support_event(conn, ticket_id, user['id'], 'user_reply', 'Пользователь ответил')
    return jsonify({'ok': True})


@app.get('/api/admin/support/summary')
def admin_support_summary():
    user = current_user()
    if not user or not is_admin_user(user):
        return jsonify({'error': 'Недостаточно прав.'}), 403
    with db() as conn:
        total = conn.execute("SELECT COUNT(*) FROM support_tickets WHERE status NOT IN ('Решено','Закрыто')").fetchone()[0]
        new = conn.execute("SELECT COUNT(*) FROM support_tickets WHERE status='Новое'").fetchone()[0]
        waiting = conn.execute("SELECT COUNT(*) FROM support_tickets WHERE status='Ожидает ответа поддержки'").fetchone()[0]
        solved_today = conn.execute("SELECT COUNT(*) FROM support_tickets WHERE status='Решено' AND date(resolved_at)=date('now','localtime')").fetchone()[0]
    return jsonify({'open': total, 'new': new, 'waiting_support': waiting, 'solved_today': solved_today})


@app.get('/api/admin/support/meta')
def admin_support_meta():
    user = current_user()
    if not user or not is_admin_user(user):
        return jsonify({'error': 'Недостаточно прав.'}), 403
    emails = sorted(configured_admin_emails())
    admins = []
    if emails:
        placeholders = ','.join('?' for _ in emails)
        with db() as conn:
            admins = [dict(row) for row in conn.execute(
                f'SELECT id,username,email FROM users WHERE lower(email) IN ({placeholders}) ORDER BY username',
                emails).fetchall()]
    return jsonify({'admins': admins, 'current_admin_id': user['id']})


@app.get('/api/admin/support/tickets')
def admin_support_ticket_list():
    user = current_user()
    if not user or not is_admin_user(user):
        return jsonify({'error': 'Недостаточно прав.'}), 403
    status = (request.args.get('status') or '').strip()
    search = (request.args.get('q') or '').strip()[:120]
    allowed_statuses = ('Новое', 'В работе', 'Ожидает ответа пользователя',
                        'Ожидает ответа поддержки', 'Решено', 'Закрыто')
    sql = """SELECT t.*, u.username AS user_name, u.email AS user_email,
             a.username AS assigned_name,
             (SELECT body FROM support_messages m WHERE m.ticket_id=t.id AND m.is_internal=0 ORDER BY m.id DESC LIMIT 1) AS last_message,
             (SELECT created_at FROM support_messages m WHERE m.ticket_id=t.id ORDER BY m.id DESC LIMIT 1) AS last_message_at
             FROM support_tickets t JOIN users u ON u.id=t.user_id
             LEFT JOIN users a ON a.id=t.assigned_to WHERE 1=1"""
    params = []
    if status in allowed_statuses:
        sql += ' AND t.status=?'; params.append(status)
    if search:
        sql += ' AND (t.public_id LIKE ? OR t.subject LIKE ? OR u.username LIKE ? OR u.email LIKE ?)'
        like = f'%{search}%'; params.extend([like, like, like, like])
    sql += """ ORDER BY CASE t.status WHEN 'Новое' THEN 0
               WHEN 'Ожидает ответа поддержки' THEN 1 WHEN 'В работе' THEN 2
               WHEN 'Ожидает ответа пользователя' THEN 3 ELSE 4 END,
               t.updated_at DESC,t.id DESC LIMIT 250"""
    with db() as conn:
        rows = conn.execute(sql, params).fetchall()
    return jsonify({'tickets': [dict(row) for row in rows]})


@app.get('/api/admin/support/tickets/<int:ticket_id>')
def admin_support_ticket_detail(ticket_id):
    user = current_user()
    if not user or not is_admin_user(user):
        return jsonify({'error': 'Недостаточно прав.'}), 403
    with db() as conn:
        row = conn.execute("""SELECT t.*,u.username AS user_name,u.email AS user_email,
            u.created_at AS user_created_at,u.id AS customer_id,
            a.username AS assigned_name
            FROM support_tickets t JOIN users u ON u.id=t.user_id
            LEFT JOIN users a ON a.id=t.assigned_to WHERE t.id=?""", (ticket_id,)).fetchone()
        if not row:
            return jsonify({'error': 'Обращение не найдено.'}), 404
        customer_id = row['customer_id']
        card_count = conn.execute('SELECT COUNT(*) FROM cards WHERE user_id=?', (customer_id,)).fetchone()[0]
        ticket_count = conn.execute('SELECT COUNT(*) FROM support_tickets WHERE user_id=?', (customer_id,)).fetchone()[0]
        events = [dict(item) for item in conn.execute("""SELECT e.*,u.username AS actor_name
            FROM support_events e JOIN users u ON u.id=e.actor_user_id
            WHERE e.ticket_id=? ORDER BY e.id DESC LIMIT 25""", (ticket_id,)).fetchall()]
    return jsonify({'ticket': dict(row), 'messages': support_messages_for(ticket_id, True),
                    'events': events,
                    'customer': {'id': customer_id, 'cards': card_count, 'tickets': ticket_count,
                                 'created_at': row['user_created_at']}})


@app.post('/api/admin/support/tickets/<int:ticket_id>/messages')
def admin_support_reply(ticket_id):
    user = current_user()
    if not user or not is_admin_user(user):
        return jsonify({'error': 'Недостаточно прав.'}), 403
    body = (request.form.get('message') or '').strip()
    internal = request.form.get('internal') == 'true'
    if not body and not (request.files.get('attachment') and request.files['attachment'].filename):
        return jsonify({'error': 'Напишите сообщение или прикрепите файл.'}), 400
    if len(body) > 5000:
        return jsonify({'error': 'Сообщение не должно превышать 5000 символов.'}), 400
    try:
        attachment_path, attachment_name = save_support_attachment(request.files.get('attachment'))
    except ValueError as exc:
        return jsonify({'error': str(exc)}), 400
    with db() as conn:
        ticket = conn.execute('SELECT id,user_id FROM support_tickets WHERE id=?', (ticket_id,)).fetchone()
        if not ticket:
            return jsonify({'error': 'Обращение не найдено.'}), 404
        conn.execute('''INSERT INTO support_messages
            (ticket_id,sender_user_id,is_internal,body,attachment_path,attachment_name)
            VALUES(?,?,?,?,?,?)''',
            (ticket_id, user['id'], 1 if internal else 0, body, attachment_path, attachment_name))
        conn.execute('UPDATE support_tickets SET updated_at=CURRENT_TIMESTAMP WHERE id=?', (ticket_id,))
        if not internal:
            conn.execute("""UPDATE support_tickets SET status='Ожидает ответа пользователя',
                resolved_at=NULL WHERE id=?""", (ticket_id,))
            preview = body[:220] if body else 'В обращении появился новый файл.'
            conn.execute('INSERT INTO notifications(user_id,title,body) VALUES(?,?,?)',
                         (ticket['user_id'], 'Ответ поддержки OpenPay', preview))
            add_support_event(conn, ticket_id, user['id'], 'admin_reply', 'Администратор отправил ответ')
        else:
            add_support_event(conn, ticket_id, user['id'], 'internal_note', 'Добавлена внутренняя заметка')
    return jsonify({'ok': True})


@app.post('/api/admin/support/tickets/<int:ticket_id>/manage')
def admin_support_manage_ticket(ticket_id):
    user = current_user()
    if not user or not is_admin_user(user):
        return jsonify({'error': 'Недостаточно прав.'}), 403
    data = request.get_json(silent=True) or {}
    allowed_statuses = ('Новое', 'В работе', 'Ожидает ответа пользователя',
                        'Ожидает ответа поддержки', 'Решено', 'Закрыто')
    allowed_priorities = ('Низкий', 'Средний', 'Высокий', 'Критический')
    status = data.get('status')
    priority = data.get('priority')
    assigned_raw = data.get('assigned_to', None)
    if status not in allowed_statuses or priority not in allowed_priorities:
        return jsonify({'error': 'Некорректный статус или приоритет.'}), 400
    assigned_to = None
    if assigned_raw not in (None, '', 'none'):
        try:
            assigned_to = int(assigned_raw)
        except (TypeError, ValueError):
            return jsonify({'error': 'Некорректный ответственный.'}), 400
        with db() as conn:
            assigned = conn.execute('SELECT email FROM users WHERE id=?', (assigned_to,)).fetchone()
        if not assigned or assigned['email'].casefold() not in configured_admin_emails():
            return jsonify({'error': 'Ответственный должен быть администратором OpenPay.'}), 400
    with db() as conn:
        old = conn.execute('SELECT status,priority,assigned_to,user_id FROM support_tickets WHERE id=?',
                           (ticket_id,)).fetchone()
        if not old:
            return jsonify({'error': 'Обращение не найдено.'}), 404
        resolved_at = 'CURRENT_TIMESTAMP' if status == 'Решено' else 'NULL'
        conn.execute(f"""UPDATE support_tickets SET status=?,priority=?,assigned_to=?,
            updated_at=CURRENT_TIMESTAMP,resolved_at={resolved_at} WHERE id=?""",
            (status, priority, assigned_to, ticket_id))
        if old['status'] != status:
            add_support_event(conn, ticket_id, user['id'], 'status_changed', f"{old['status']} → {status}")
        if old['priority'] != priority:
            add_support_event(conn, ticket_id, user['id'], 'priority_changed', f"{old['priority']} → {priority}")
        if old['assigned_to'] != assigned_to:
            add_support_event(conn, ticket_id, user['id'], 'assigned', f'Ответственный ID: {assigned_to or "не назначен"}')
        if status == 'Решено' and old['status'] != 'Решено':
            conn.execute('INSERT INTO notifications(user_id,title,body) VALUES(?,?,?)',
                         (old['user_id'], 'Обращение решено', f'Обращение OP-{ticket_id:06d} отмечено как решённое.'))
    return jsonify({'ok': True})


@app.get('/')
def home():
    return send_from_directory(BASE, 'index.html')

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
    return render_template('account.html', user=user, cards=cards, transactions=transactions, notifications=notifications, is_admin=is_admin_user(user))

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
    try:
        relative = target.relative_to(BASE.resolve())
    except ValueError:
        return ('Not found', 404)
    public_extensions = {
        '.html', '.css', '.js', '.png', '.jpg', '.jpeg', '.webp', '.avif',
        '.gif', '.svg', '.ico', '.woff', '.woff2', '.ttf'
    }
    blocked_parts = {'.git', 'data', '__pycache__', 'venv', '.venv', 'node_modules'}
    private_templates = {'account.html', 'auth.html', 'card_order.html', 'admin_support.html'}
    if (not target.is_file()
            or target.suffix.lower() not in public_extensions
            or any(part in blocked_parts for part in relative.parts)
            or (len(relative.parts) == 1 and relative.name in private_templates)
            or any(part.startswith('.') for part in relative.parts)):
        return ('Not found', 404)
    return send_from_directory(BASE, relative.as_posix())

if __name__ == '__main__':
    init_db()
    app.run(host='127.0.0.1', port=5000, debug=True)
