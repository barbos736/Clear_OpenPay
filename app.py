from flask import Flask, request, jsonify, session, send_from_directory, render_template, redirect
from werkzeug.security import generate_password_hash, check_password_hash
from werkzeug.utils import secure_filename
from pathlib import Path
import sqlite3, os, re, secrets

BASE = Path(__file__).resolve().parent
UPLOAD_DIR = BASE / 'static' / 'uploads' / 'avatars'
SUPPORT_UPLOAD_DIR = BASE / 'data' / 'support_uploads'
from database import db, init_db
from admin_management import register_admin_routes

app = Flask(__name__, static_folder='static', template_folder='.')
app.secret_key = os.environ.get('OPENPAY_SECRET_KEY', 'CHANGE-THIS-SECRET-BEFORE-DEPLOYMENT')
app.config.update(SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE='Lax', MAX_CONTENT_LENGTH=3 * 1024 * 1024)

@app.after_request
def inject_cookie_manager(response):
    content_type = response.headers.get('Content-Type', '')
    if response.status_code == 200 and 'text/html' in content_type:
        response.direct_passthrough = False
        html = response.get_data(as_text=True)
        if '</head>' in html and '/static/js/cookie-consent.js' not in html:
            html = html.replace(
                '</head>',
                '<link rel="stylesheet" href="/static/css/cookie-consent.css?v=1">'
                '</head>',
                1
            )
        if '</body>' in html and '/static/js/cookie-consent.js' not in html:
            html = html.replace(
                '</body>',
                '<script defer src="/static/js/cookie-consent.js?v=1"></script>'
                '</body>',
                1
            )
        response.set_data(html)

    # Персональные и API-ответы не должны попадать в общий или браузерный кэш.
    private_paths = (
        '/api/', '/account', '/admin', '/auth', '/card-order',
        '/support/attachments/'
    )
    if request.path.startswith(private_paths):
        response.headers['Cache-Control'] = 'private, no-store, max-age=0'
        response.headers['Pragma'] = 'no-cache'
        response.headers['Expires'] = '0'
    elif response.status_code in (200, 304) and (
        request.path.startswith('/static/') or Path(request.path).suffix.lower() in {
        '.css', '.js', '.png', '.jpg', '.jpeg', '.webp', '.avif',
        '.gif', '.svg', '.ico', '.woff', '.woff2', '.ttf'
        }
    ):
        # Имена ресурсов пока не везде содержат хэш версии, поэтому не ставим годовой TTL.
        response.headers['Cache-Control'] = 'public, max-age=3600, stale-while-revalidate=86400'
    elif 'text/html' in response.headers.get('Content-Type', ''):
        # HTML хранится браузером, но перед повторным использованием проверяется на сервере.
        response.headers['Cache-Control'] = 'no-cache, must-revalidate'

    return response


def current_user():
    user_id = session.get('user_id')
    if not user_id:
        return None
    with db() as conn:
        row = conn.execute('SELECT id,email,username,balance_usd,balance_eur,avatar_path,account_status FROM users WHERE id=?', (user_id,)).fetchone()
        if row and row['account_status'] == 'blocked':
            session.clear()
            return None
        return dict(row) if row else None


def configured_admin_emails():
    return {
        item.strip().casefold()
        for item in os.environ.get('OPENPAY_ADMIN_EMAILS', '').split(',')
        if item.strip()
    }


def is_admin_user(user):
    if not user:
        return False
    if user.get('email', '').casefold() in configured_admin_emails():
        return True
    try:
        with db() as conn:
            row = conn.execute('SELECT 1 FROM admin_accounts WHERE user_id=? AND is_active=1',
                               (user['id'],)).fetchone()
            return bool(row)
    except sqlite3.Error:
        return False


def has_admin_permission(user, permission):
    if not is_admin_user(user):
        return False
    if user.get('email', '').casefold() in configured_admin_emails():
        return True
    role_permissions = {
        'manager': {'dashboard', 'audit', 'users', 'catalog', 'fees', 'announcements', 'errors', 'registrations'},
        'support': {'dashboard', 'users', 'support', 'errors'},
        'analyst': {'dashboard', 'audit', 'errors', 'registrations'},
    }
    with db() as conn:
        row = conn.execute('SELECT role_name FROM admin_accounts WHERE user_id=? AND is_active=1',
                           (user['id'],)).fetchone()
    return bool(row and permission in role_permissions.get(row['role_name'], set()))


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
    if event_type in ('admin_reply', 'internal_note', 'status_changed', 'priority_changed', 'assigned'):
        actor = conn.execute('SELECT email FROM users WHERE id=?', (actor_id,)).fetchone()
        if actor:
            conn.execute('''INSERT INTO admin_audit_log
                (actor_user_id,actor_email,action,target_type,target_id,details)
                VALUES(?,?,?,?,?,?)''',
                (actor_id, actor['email'], 'support.' + event_type, 'support_ticket',
                 str(ticket_id), details[:2000]))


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
    if not has_admin_permission(user, 'support') and (row['user_id'] != user['id'] or row['is_internal']):
        return ('Доступ запрещён.', 403)
    return send_from_directory(SUPPORT_UPLOAD_DIR, safe_name, as_attachment=True,
                               download_name=row['attachment_name'] or safe_name)


@app.get('/admin/users')
def admin_users_page():
    user = current_user()
    if not user:
        return redirect('/auth?next=%2Fadmin%2Fusers')
    if not has_admin_permission(user, 'users'):
        return render_template('403.html'), 403
    return render_template('admin_users.html', user=user)


@app.get('/api/admin/users/summary')
def admin_users_summary():
    user = current_user()
    if not user or not has_admin_permission(user, 'users'):
        return jsonify({'error': 'Недостаточно прав.'}), 403
    with db() as conn:
        stats = conn.execute("""SELECT
            (SELECT COUNT(*) FROM users) AS users_total,
            (SELECT COUNT(*) FROM users WHERE created_at >= datetime('now','-7 days')) AS users_new_week,
            (SELECT COUNT(*) FROM cards) AS cards_total,
            (SELECT COUNT(*) FROM transactions) AS transactions_total,
            (SELECT COALESCE(SUM(balance_usd),0) FROM users) AS balance_usd,
            (SELECT COALESCE(SUM(balance_eur),0) FROM users) AS balance_eur,
            (SELECT COUNT(*) FROM users u WHERE EXISTS
                (SELECT 1 FROM transactions t WHERE t.user_id=u.id AND t.created_at >= datetime('now','-30 days'))) AS active_month""").fetchone()
    return jsonify(dict(stats))


@app.get('/api/admin/users')
def admin_users_list():
    user = current_user()
    if not user or not has_admin_permission(user, 'users'):
        return jsonify({'error': 'Недостаточно прав.'}), 403
    search = (request.args.get('q') or '').strip()[:120]
    sort = request.args.get('sort', 'newest')
    try:
        page = max(1, int(request.args.get('page', '1')))
    except ValueError:
        page = 1
    page_size = 50
    order = 'u.created_at ASC,u.id ASC' if sort == 'oldest' else 'u.created_at DESC,u.id DESC'
    where = " FROM users u WHERE 1=1"
    params = []
    if search:
        where += " AND (CAST(u.id AS TEXT)=? OR u.email LIKE ? OR u.username LIKE ?)"
        like = f'%{search}%'
        params.extend([search, like, like])
    with db() as conn:
        total = conn.execute('SELECT COUNT(*)' + where, params).fetchone()[0]
        sql = f"""SELECT u.id,u.email,u.username,u.balance_usd,u.balance_eur,u.avatar_path,u.created_at,u.account_status,
            (SELECT COUNT(*) FROM cards c WHERE c.user_id=u.id) AS cards_count,
            (SELECT COUNT(*) FROM transactions t WHERE t.user_id=u.id) AS transactions_count,
            (SELECT COUNT(*) FROM support_tickets st WHERE st.user_id=u.id) AS tickets_count,
            (SELECT MAX(t.created_at) FROM transactions t WHERE t.user_id=u.id) AS last_activity
            {where} ORDER BY {order} LIMIT ? OFFSET ?"""
        rows = [dict(row) for row in conn.execute(sql, params + [page_size, (page - 1) * page_size]).fetchall()]
    return jsonify({'users': rows, 'count': total, 'page': page, 'page_size': page_size,
                    'pages': (total + page_size - 1) // page_size})


@app.get('/api/admin/users/<int:user_id>')
def admin_user_detail(user_id):
    admin = current_user()
    if not admin or not has_admin_permission(admin, 'users'):
        return jsonify({'error': 'Недостаточно прав.'}), 403
    with db() as conn:
        row = conn.execute("""SELECT id,email,username,balance_usd,balance_eur,avatar_path,created_at
            FROM users WHERE id=?""", (user_id,)).fetchone()
        if not row:
            return jsonify({'error': 'Пользователь не найден.'}), 404
        customer = dict(row)
        cards = [dict(item) for item in conn.execute("""SELECT id,user_id,card_name,masked_number,status,
            balance_usd,balance_eur,created_at FROM cards WHERE user_id=? ORDER BY id DESC""",
            (user_id,)).fetchall()]
        transactions = [dict(item) for item in conn.execute("""SELECT id,user_id,kind,description,amount,
            currency,status,card_id,created_at FROM transactions WHERE user_id=? ORDER BY id DESC""",
            (user_id,)).fetchall()]
        notifications = [dict(item) for item in conn.execute("""SELECT id,title,body,is_read,created_at
            FROM notifications WHERE user_id=? ORDER BY id DESC""", (user_id,)).fetchall()]
        tickets = [dict(item) for item in conn.execute("""SELECT id,public_id,subject,category,priority,status,
            assigned_to,created_at,updated_at,resolved_at FROM support_tickets
            WHERE user_id=? ORDER BY updated_at DESC""", (user_id,)).fetchall()]
        messages = [dict(item) for item in conn.execute("""SELECT m.id,m.ticket_id,m.sender_user_id,m.is_internal,
            m.body,m.attachment_name,m.created_at,t.public_id,t.subject,u.username AS sender_name
            FROM support_messages m JOIN support_tickets t ON t.id=m.ticket_id
            JOIN users u ON u.id=m.sender_user_id WHERE t.user_id=? ORDER BY m.id DESC""",
            (user_id,)).fetchall()]
        events = [dict(item) for item in conn.execute("""SELECT e.id,e.ticket_id,e.event_type,e.details,e.created_at,
            t.public_id,t.subject,u.username AS actor_name FROM support_events e
            JOIN support_tickets t ON t.id=e.ticket_id JOIN users u ON u.id=e.actor_user_id
            WHERE t.user_id=? ORDER BY e.id DESC""", (user_id,)).fetchall()]
    history = []
    for item in transactions:
        history.append({'type': 'transaction', 'created_at': item['created_at'],
                        'title': item['description'], 'details': f"{item['kind']} · {item['amount']} {item['currency']} · {item['status']}"})
    for item in notifications:
        history.append({'type': 'notification', 'created_at': item['created_at'],
                        'title': item['title'], 'details': item['body']})
    for item in tickets:
        history.append({'type': 'ticket', 'created_at': item['created_at'],
                        'title': f"{item['public_id'] or ('OP-'+str(item['id']))} · {item['subject']}",
                        'details': f"{item['category']} · {item['status']} · приоритет: {item['priority']}"})
    for item in messages:
        history.append({'type': 'message', 'created_at': item['created_at'],
                        'title': f"{item['public_id'] or ('OP-'+str(item['ticket_id']))} · {item['sender_name']}",
                        'details': ('Внутренняя заметка: ' if item['is_internal'] else '') + (item['body'] or item['attachment_name'] or 'Сообщение без текста')})
    for item in events:
        history.append({'type': 'support_event', 'created_at': item['created_at'],
                        'title': f"{item['public_id'] or ('OP-'+str(item['ticket_id']))} · {item['actor_name']}",
                        'details': item['details'] or item['event_type']})
    history.sort(key=lambda item: item['created_at'] or '', reverse=True)
    return jsonify({'user': customer, 'cards': cards, 'transactions': transactions,
                    'notifications': notifications, 'tickets': tickets,
                    'messages': messages, 'events': events, 'history': history})


@app.get('/admin/support')
def admin_support_page():
    user = current_user()
    if not user:
        return redirect('/auth?next=%2Fadmin%2Fsupport')
    if not has_admin_permission(user, 'support'):
        return render_template('403.html'), 403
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
    with db() as conn:
        ticket = conn.execute('SELECT id,status FROM support_tickets WHERE id=? AND user_id=?',
                              (ticket_id, user['id'])).fetchone()
        if not ticket:
            return jsonify({'error': 'Обращение не найдено.'}), 404
        if ticket['status'] == 'Закрыто':
            return jsonify({'error': 'Обращение закрыто. Отправка сообщений недоступна, пока поддержка не возобновит его.'}), 409
        try:
            attachment_path, attachment_name = save_support_attachment(request.files.get('attachment'))
        except ValueError as exc:
            return jsonify({'error': str(exc)}), 400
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
    if not user or not has_admin_permission(user, 'support'):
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
    if not user or not has_admin_permission(user, 'support'):
        return jsonify({'error': 'Недостаточно прав.'}), 403
    emails = sorted(configured_admin_emails())
    conditions = ['u.id IN (SELECT user_id FROM admin_accounts WHERE is_active=1)']
    params = []
    if emails:
        conditions.append('lower(u.email) IN (' + ','.join('?' for _ in emails) + ')')
        params.extend(emails)
    with db() as conn:
        admins = [dict(row) for row in conn.execute(
            'SELECT u.id,u.username,u.email FROM users u WHERE ' + ' OR '.join(conditions) + ' ORDER BY u.username',
            params).fetchall()]
    return jsonify({'admins': admins, 'current_admin_id': user['id']})

def admin_support_ticket_list():
    user = current_user()
    if not user or not has_admin_permission(user, 'support'):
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
    if not user or not has_admin_permission(user, 'support'):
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
    if not user or not has_admin_permission(user, 'support'):
        return jsonify({'error': 'Недостаточно прав.'}), 403
    body = (request.form.get('message') or '').strip()
    internal = request.form.get('internal') == 'true'
    if not body and not (request.files.get('attachment') and request.files['attachment'].filename):
        return jsonify({'error': 'Напишите сообщение или прикрепите файл.'}), 400
    if len(body) > 5000:
        return jsonify({'error': 'Сообщение не должно превышать 5000 символов.'}), 400
    with db() as conn:
        ticket = conn.execute('SELECT id,user_id,status FROM support_tickets WHERE id=?', (ticket_id,)).fetchone()
        if not ticket:
            return jsonify({'error': 'Обращение не найдено.'}), 404
        if ticket['status'] == 'Закрыто':
            return jsonify({'error': 'Обращение закрыто. Смените его статус, чтобы возобновить переписку.'}), 409
        try:
            attachment_path, attachment_name = save_support_attachment(request.files.get('attachment'))
        except ValueError as exc:
            return jsonify({'error': str(exc)}), 400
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
    if not user or not has_admin_permission(user, 'support'):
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
            assigned = conn.execute('SELECT id,email FROM users WHERE id=?', (assigned_to,)).fetchone()
        if not assigned or not is_admin_user(dict(assigned)):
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
            conn.execute('INSERT INTO notifications(user_id,title,body) VALUES(?,?,?)',
                         (old['user_id'], 'Изменён статус обращения',
                          f"Обращение OP-{ticket_id:06d}: статус изменён с «{old['status']}» на «{status}»."))
        if old['priority'] != priority:
            add_support_event(conn, ticket_id, user['id'], 'priority_changed', f"{old['priority']} → {priority}")
        if old['assigned_to'] != assigned_to:
            add_support_event(conn, ticket_id, user['id'], 'assigned', f'Ответственный ID: {assigned_to or "не назначен"}')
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
    return jsonify({
        'authenticated': bool(user),
        'is_admin': is_admin_user(user),
        'user': user
    })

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
    email = str(data.get('email', '')).strip().lower()
    password = str(data.get('password', ''))
    with db() as conn:
        user = conn.execute('SELECT id,password_hash,account_status FROM users WHERE email=?', (email,)).fetchone()
    if not user or not check_password_hash(user['password_hash'], password):
        return jsonify({'error': 'Неверная почта или пароль.'}), 401
    if user['account_status'] == 'blocked':
        return jsonify({'error': 'Аккаунт заблокирован. Обратитесь в службу поддержки OpenPay.'}), 403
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
        return render_template('404.html'), 404
    public_extensions = {
        '.html', '.css', '.js', '.png', '.jpg', '.jpeg', '.webp', '.avif',
        '.gif', '.svg', '.ico', '.woff', '.woff2', '.ttf'
    }
    blocked_parts = {'.git', 'data', '__pycache__', 'venv', '.venv', 'node_modules'}
    private_templates = {'account.html', 'auth.html', 'card_order.html', 'admin_support.html', 'admin_users.html', 'admin_management.html'}
    if (not target.is_file()
            or target.suffix.lower() not in public_extensions
            or any(part in blocked_parts for part in relative.parts)
            or (len(relative.parts) == 1 and relative.name in private_templates)
            or any(part.startswith('.') for part in relative.parts)):
        return ('Not found', 404)
    return send_from_directory(BASE, relative.as_posix())

register_admin_routes(app, db, current_user, configured_admin_emails)

if __name__ == '__main__':
    init_db()
    app.run(host='127.0.0.1', port=5000, debug=os.environ.get('OPENPAY_DEBUG', '0') == '1')
def inject_cookie_manager(response):
    content_type = response.headers.get('Content-Type', '')
    if response.status_code == 200 and 'text/html' in content_type:
        response.direct_passthrough = False
        html = response.get_data(as_text=True)
        if '</head>' in html and '/static/js/cookie-consent.js' not in html:
            html = html.replace(
                '</head>',
                '<link rel="stylesheet" href="/static/css/cookie-consent.css?v=1">'
                '</head>',
                1
            )
        if '</body>' in html and '/static/js/cookie-consent.js' not in html:
            html = html.replace(
                '</body>',
                '<script defer src="/static/js/cookie-consent.js?v=1"></script>'
                '</body>',
                1
            )
        response.set_data(html)

    # Персональные и API-ответы не должны попадать в общий или браузерный кэш.
    private_paths = (
        '/api/', '/account', '/admin', '/auth', '/card-order',
        '/support/attachments/'
    )
    if request.path.startswith(private_paths):
        response.headers['Cache-Control'] = 'private, no-store, max-age=0'
        response.headers['Pragma'] = 'no-cache'
        response.headers['Expires'] = '0'
    elif response.status_code in (200, 304) and (
        request.path.startswith('/static/') or Path(request.path).suffix.lower() in {
        '.css', '.js', '.png', '.jpg', '.jpeg', '.webp', '.avif',
        '.gif', '.svg', '.ico', '.woff', '.woff2', '.ttf'
        }
    ):
        # Имена ресурсов пока не везде содержат хэш версии, поэтому не ставим годовой TTL.
        response.headers['Cache-Control'] = 'public, max-age=3600, stale-while-revalidate=86400'
    elif 'text/html' in response.headers.get('Content-Type', ''):
        # HTML хранится браузером, но перед повторным использованием проверяется на сервере.
        response.headers['Cache-Control'] = 'no-cache, must-revalidate'

    return response


def current_user():
    user_id = session.get('user_id')
    if not user_id:
        return None
    with db() as conn:
        row = conn.execute('SELECT id,email,username,balance_usd,balance_eur,avatar_path,account_status FROM users WHERE id=?', (user_id,)).fetchone()
        if row and row['account_status'] == 'blocked':
            session.clear()
            return None
        return dict(row) if row else None


def configured_admin_emails():
    return {
        item.strip().casefold()
        for item in os.environ.get('OPENPAY_ADMIN_EMAILS', '').split(',')
        if item.strip()
    }


def is_admin_user(user):
    if not user:
        return False
    if user.get('email', '').casefold() in configured_admin_emails():
        return True
    try:
        with db() as conn:
            row = conn.execute('SELECT 1 FROM admin_accounts WHERE user_id=? AND is_active=1',
                               (user['id'],)).fetchone()
            return bool(row)
    except sqlite3.Error:
        return False


def has_admin_permission(user, permission):
    if not is_admin_user(user):
        return False
    if user.get('email', '').casefold() in configured_admin_emails():
        return True
    role_permissions = {
        'manager': {'dashboard', 'audit', 'users', 'catalog', 'fees', 'announcements', 'errors', 'registrations'},
        'support': {'dashboard', 'users', 'support', 'errors'},
        'analyst': {'dashboard', 'audit', 'errors', 'registrations'},
    }
    with db() as conn:
        row = conn.execute('SELECT role_name FROM admin_accounts WHERE user_id=? AND is_active=1',
                           (user['id'],)).fetchone()
    return bool(row and permission in role_permissions.get(row['role_name'], set()))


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
    if event_type in ('admin_reply', 'internal_note', 'status_changed', 'priority_changed', 'assigned'):
        actor = conn.execute('SELECT email FROM users WHERE id=?', (actor_id,)).fetchone()
        if actor:
            conn.execute('''INSERT INTO admin_audit_log
                (actor_user_id,actor_email,action,target_type,target_id,details)
                VALUES(?,?,?,?,?,?)''',
                (actor_id, actor['email'], 'support.' + event_type, 'support_ticket',
                 str(ticket_id), details[:2000]))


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
    if not has_admin_permission(user, 'support') and (row['user_id'] != user['id'] or row['is_internal']):
        return ('Доступ запрещён.', 403)
    return send_from_directory(SUPPORT_UPLOAD_DIR, safe_name, as_attachment=True,
                               download_name=row['attachment_name'] or safe_name)


@app.get('/admin/users')
def admin_users_page():
    user = current_user()
    if not user:
        return redirect('/auth?next=%2Fadmin%2Fusers')
    if not has_admin_permission(user, 'users'):
        return render_template('403.html'), 403
    return render_template('admin_users.html', user=user)


@app.get('/api/admin/users/summary')
def admin_users_summary():
    user = current_user()
    if not user or not has_admin_permission(user, 'users'):
        return jsonify({'error': 'Недостаточно прав.'}), 403
    with db() as conn:
        stats = conn.execute("""SELECT
            (SELECT COUNT(*) FROM users) AS users_total,
            (SELECT COUNT(*) FROM users WHERE created_at >= datetime('now','-7 days')) AS users_new_week,
            (SELECT COUNT(*) FROM cards) AS cards_total,
            (SELECT COUNT(*) FROM transactions) AS transactions_total,
            (SELECT COALESCE(SUM(balance_usd),0) FROM users) AS balance_usd,
            (SELECT COALESCE(SUM(balance_eur),0) FROM users) AS balance_eur,
            (SELECT COUNT(*) FROM users u WHERE EXISTS
                (SELECT 1 FROM transactions t WHERE t.user_id=u.id AND t.created_at >= datetime('now','-30 days'))) AS active_month""").fetchone()
    return jsonify(dict(stats))


@app.get('/api/admin/users')
def admin_users_list():
    user = current_user()
    if not user or not has_admin_permission(user, 'users'):
        return jsonify({'error': 'Недостаточно прав.'}), 403
    search = (request.args.get('q') or '').strip()[:120]
    sort = request.args.get('sort', 'newest')
    try:
        page = max(1, int(request.args.get('page', '1')))
    except ValueError:
        page = 1
    page_size = 50
    order = 'u.created_at ASC,u.id ASC' if sort == 'oldest' else 'u.created_at DESC,u.id DESC'
    where = " FROM users u WHERE 1=1"
    params = []
    if search:
        where += " AND (CAST(u.id AS TEXT)=? OR u.email LIKE ? OR u.username LIKE ?)"
        like = f'%{search}%'
        params.extend([search, like, like])
    with db() as conn:
        total = conn.execute('SELECT COUNT(*)' + where, params).fetchone()[0]
        sql = f"""SELECT u.id,u.email,u.username,u.balance_usd,u.balance_eur,u.avatar_path,u.created_at,u.account_status,
            (SELECT COUNT(*) FROM cards c WHERE c.user_id=u.id) AS cards_count,
            (SELECT COUNT(*) FROM transactions t WHERE t.user_id=u.id) AS transactions_count,
            (SELECT COUNT(*) FROM support_tickets st WHERE st.user_id=u.id) AS tickets_count,
            (SELECT MAX(t.created_at) FROM transactions t WHERE t.user_id=u.id) AS last_activity
            {where} ORDER BY {order} LIMIT ? OFFSET ?"""
        rows = [dict(row) for row in conn.execute(sql, params + [page_size, (page - 1) * page_size]).fetchall()]
    return jsonify({'users': rows, 'count': total, 'page': page, 'page_size': page_size,
                    'pages': (total + page_size - 1) // page_size})


@app.get('/api/admin/users/<int:user_id>')
def admin_user_detail(user_id):
    admin = current_user()
    if not admin or not has_admin_permission(admin, 'users'):
        return jsonify({'error': 'Недостаточно прав.'}), 403
    with db() as conn:
        row = conn.execute("""SELECT id,email,username,balance_usd,balance_eur,avatar_path,created_at
            FROM users WHERE id=?""", (user_id,)).fetchone()
        if not row:
            return jsonify({'error': 'Пользователь не найден.'}), 404
        customer = dict(row)
        cards = [dict(item) for item in conn.execute("""SELECT id,user_id,card_name,masked_number,status,
            balance_usd,balance_eur,created_at FROM cards WHERE user_id=? ORDER BY id DESC""",
            (user_id,)).fetchall()]
        transactions = [dict(item) for item in conn.execute("""SELECT id,user_id,kind,description,amount,
            currency,status,card_id,created_at FROM transactions WHERE user_id=? ORDER BY id DESC""",
            (user_id,)).fetchall()]
        notifications = [dict(item) for item in conn.execute("""SELECT id,title,body,is_read,created_at
            FROM notifications WHERE user_id=? ORDER BY id DESC""", (user_id,)).fetchall()]
        tickets = [dict(item) for item in conn.execute("""SELECT id,public_id,subject,category,priority,status,
            assigned_to,created_at,updated_at,resolved_at FROM support_tickets
            WHERE user_id=? ORDER BY updated_at DESC""", (user_id,)).fetchall()]
        messages = [dict(item) for item in conn.execute("""SELECT m.id,m.ticket_id,m.sender_user_id,m.is_internal,
            m.body,m.attachment_name,m.created_at,t.public_id,t.subject,u.username AS sender_name
            FROM support_messages m JOIN support_tickets t ON t.id=m.ticket_id
            JOIN users u ON u.id=m.sender_user_id WHERE t.user_id=? ORDER BY m.id DESC""",
            (user_id,)).fetchall()]
        events = [dict(item) for item in conn.execute("""SELECT e.id,e.ticket_id,e.event_type,e.details,e.created_at,
            t.public_id,t.subject,u.username AS actor_name FROM support_events e
            JOIN support_tickets t ON t.id=e.ticket_id JOIN users u ON u.id=e.actor_user_id
            WHERE t.user_id=? ORDER BY e.id DESC""", (user_id,)).fetchall()]
    history = []
    for item in transactions:
        history.append({'type': 'transaction', 'created_at': item['created_at'],
                        'title': item['description'], 'details': f"{item['kind']} · {item['amount']} {item['currency']} · {item['status']}"})
    for item in notifications:
        history.append({'type': 'notification', 'created_at': item['created_at'],
                        'title': item['title'], 'details': item['body']})
    for item in tickets:
        history.append({'type': 'ticket', 'created_at': item['created_at'],
                        'title': f"{item['public_id'] or ('OP-'+str(item['id']))} · {item['subject']}",
                        'details': f"{item['category']} · {item['status']} · приоритет: {item['priority']}"})
    for item in messages:
        history.append({'type': 'message', 'created_at': item['created_at'],
                        'title': f"{item['public_id'] or ('OP-'+str(item['ticket_id']))} · {item['sender_name']}",
                        'details': ('Внутренняя заметка: ' if item['is_internal'] else '') + (item['body'] or item['attachment_name'] or 'Сообщение без текста')})
    for item in events:
        history.append({'type': 'support_event', 'created_at': item['created_at'],
                        'title': f"{item['public_id'] or ('OP-'+str(item['ticket_id']))} · {item['actor_name']}",
                        'details': item['details'] or item['event_type']})
    history.sort(key=lambda item: item['created_at'] or '', reverse=True)
    return jsonify({'user': customer, 'cards': cards, 'transactions': transactions,
                    'notifications': notifications, 'tickets': tickets,
                    'messages': messages, 'events': events, 'history': history})


@app.get('/admin/support')
def admin_support_page():
    user = current_user()
    if not user:
        return redirect('/auth?next=%2Fadmin%2Fsupport')
    if not has_admin_permission(user, 'support'):
        return render_template('403.html'), 403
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
    with db() as conn:
        ticket = conn.execute('SELECT id,status FROM support_tickets WHERE id=? AND user_id=?',
                              (ticket_id, user['id'])).fetchone()
        if not ticket:
            return jsonify({'error': 'Обращение не найдено.'}), 404
        if ticket['status'] == 'Закрыто':
            return jsonify({'error': 'Обращение закрыто. Отправка сообщений недоступна, пока поддержка не возобновит его.'}), 409
        try:
            attachment_path, attachment_name = save_support_attachment(request.files.get('attachment'))
        except ValueError as exc:
            return jsonify({'error': str(exc)}), 400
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
    if not user or not has_admin_permission(user, 'support'):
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
    if not user or not has_admin_permission(user, 'support'):
        return jsonify({'error': 'Недостаточно прав.'}), 403
    emails = sorted(configured_admin_emails())
    conditions = ['u.id IN (SELECT user_id FROM admin_accounts WHERE is_active=1)']
    params = []
    if emails:
        conditions.append('lower(u.email) IN (' + ','.join('?' for _ in emails) + ')')
        params.extend(emails)
    with db() as conn:
        admins = [dict(row) for row in conn.execute(
            'SELECT u.id,u.username,u.email FROM users u WHERE ' + ' OR '.join(conditions) + ' ORDER BY u.username',
            params).fetchall()]
    return jsonify({'admins': admins, 'current_admin_id': user['id']})

def admin_support_ticket_list():
    user = current_user()
    if not user or not has_admin_permission(user, 'support'):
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
    if not user or not has_admin_permission(user, 'support'):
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
    if not user or not has_admin_permission(user, 'support'):
        return jsonify({'error': 'Недостаточно прав.'}), 403
    body = (request.form.get('message') or '').strip()
    internal = request.form.get('internal') == 'true'
    if not body and not (request.files.get('attachment') and request.files['attachment'].filename):
        return jsonify({'error': 'Напишите сообщение или прикрепите файл.'}), 400
    if len(body) > 5000:
        return jsonify({'error': 'Сообщение не должно превышать 5000 символов.'}), 400
    with db() as conn:
        ticket = conn.execute('SELECT id,user_id,status FROM support_tickets WHERE id=?', (ticket_id,)).fetchone()
        if not ticket:
            return jsonify({'error': 'Обращение не найдено.'}), 404
        if ticket['status'] == 'Закрыто':
            return jsonify({'error': 'Обращение закрыто. Смените его статус, чтобы возобновить переписку.'}), 409
        try:
            attachment_path, attachment_name = save_support_attachment(request.files.get('attachment'))
        except ValueError as exc:
            return jsonify({'error': str(exc)}), 400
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
    if not user or not has_admin_permission(user, 'support'):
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
            assigned = conn.execute('SELECT id,email FROM users WHERE id=?', (assigned_to,)).fetchone()
        if not assigned or not is_admin_user(dict(assigned)):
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
            conn.execute('INSERT INTO notifications(user_id,title,body) VALUES(?,?,?)',
                         (old['user_id'], 'Изменён статус обращения',
                          f"Обращение OP-{ticket_id:06d}: статус изменён с «{old['status']}» на «{status}»."))
        if old['priority'] != priority:
            add_support_event(conn, ticket_id, user['id'], 'priority_changed', f"{old['priority']} → {priority}")
        if old['assigned_to'] != assigned_to:
            add_support_event(conn, ticket_id, user['id'], 'assigned', f'Ответственный ID: {assigned_to or "не назначен"}')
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
    return jsonify({
        'authenticated': bool(user),
        'is_admin': is_admin_user(user),
        'user': user
    })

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
    email = str(data.get('email', '')).strip().lower()
    password = str(data.get('password', ''))
    with db() as conn:
        user = conn.execute('SELECT id,password_hash,account_status FROM users WHERE email=?', (email,)).fetchone()
    if not user or not check_password_hash(user['password_hash'], password):
        return jsonify({'error': 'Неверная почта или пароль.'}), 401
    if user['account_status'] == 'blocked':
        return jsonify({'error': 'Аккаунт заблокирован. Обратитесь в службу поддержки OpenPay.'}), 403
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
        return render_template('404.html'), 404
    public_extensions = {
        '.html', '.css', '.js', '.png', '.jpg', '.jpeg', '.webp', '.avif',
        '.gif', '.svg', '.ico', '.woff', '.woff2', '.ttf'
    }
    blocked_parts = {'.git', 'data', '__pycache__', 'venv', '.venv', 'node_modules'}
    private_templates = {'account.html', 'auth.html', 'card_order.html', 'admin_support.html', 'admin_users.html', 'admin_management.html'}
    if (not target.is_file()
            or target.suffix.lower() not in public_extensions
            or any(part in blocked_parts for part in relative.parts)
            or (len(relative.parts) == 1 and relative.name in private_templates)
            or any(part.startswith('.') for part in relative.parts)):
        return ('Not found', 404)
    return send_from_directory(BASE, relative.as_posix())

register_admin_routes(app, db, current_user, configured_admin_emails)

if __name__ == '__main__':
    init_db()
    app.run(host='127.0.0.1', port=5000, debug=os.environ.get('OPENPAY_DEBUG', '0') == '1')
