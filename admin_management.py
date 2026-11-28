from datetime import datetime, timedelta
from flask import request, jsonify, render_template, redirect, session
from werkzeug.exceptions import HTTPException
import traceback


PERMISSIONS = {
    'dashboard': 'Обзор',
    'audit': 'Журнал действий',
    'users': 'Пользователи',
    'support': 'Поддержка',
    'catalog': 'Каталог сервисов',
    'fees': 'Комиссии',
    'announcements': 'Системные уведомления',
    'errors': 'Мониторинг ошибок',
    'registrations': 'Статистика регистрации',
    'roles': 'Управление ролями',
    'orders': 'Заказы и платежи',
}
ROLE_PERMISSIONS = {
    'superadmin': set(PERMISSIONS),
    'manager': {'dashboard', 'audit', 'users', 'catalog', 'fees', 'announcements', 'errors', 'registrations', 'orders'},
    'support': {'dashboard', 'support', 'errors', 'orders'},
    'analyst': {'dashboard', 'audit', 'errors', 'registrations'},
}
ROLE_LABELS = {
    'superadmin': 'Главный администратор',
    'manager': 'Менеджер',
    'support': 'Сотрудник поддержки',
    'analyst': 'Аналитик',
}


def register_admin_routes(app, db, current_user, configured_admin_emails):
    def is_root(user):
        return bool(user and user.get('email', '').casefold() in configured_admin_emails())

    def admin_role(user):
        if not user:
            return None
        if is_root(user):
            return 'superadmin'
        with db() as conn:
            row = conn.execute(
                'SELECT role_name FROM admin_accounts WHERE user_id=? AND is_active=1',
                (user['id'],)
            ).fetchone()
        return row['role_name'] if row and row['role_name'] in ROLE_PERMISSIONS else None

    def allowed(user, permission):
        role = admin_role(user)
        return bool(role and permission in ROLE_PERMISSIONS.get(role, set()))

    def denied(permission='dashboard'):
        return jsonify({'error': 'Недостаточно прав для выполнения этого действия.'}), 403

    def require(permission):
        user = current_user()
        if not user:
            return None, (jsonify({'error': 'Требуется авторизация.'}), 401)
        if not allowed(user, permission):
            return user, denied(permission)
        return user, None

    def audit(conn, actor, action, target_type='', target_id='', details=''):
        conn.execute(
            '''INSERT INTO admin_audit_log
               (actor_user_id,actor_email,action,target_type,target_id,details,ip_address)
               VALUES(?,?,?,?,?,?,?)''',
            (actor.get('id') if actor else None,
             (actor or {}).get('email', '')[:180], action[:100], target_type[:80],
             str(target_id)[:100], details[:2000], (request.headers.get('X-Forwarded-For', request.remote_addr) or '')[:100])
        )

    @app.get('/admin')
    def admin_dashboard_page():
        user = current_user()
        if not user:
            return redirect('/auth?next=%2Fadmin')
        if not allowed(user, 'dashboard'):
            return render_template('403.html'), 403
        role = admin_role(user)
        return render_template('admin_management.html', user=user, role=role,
                               role_label=ROLE_LABELS.get(role, 'Администратор'),
                               permissions=sorted(ROLE_PERMISSIONS.get(role, set())))

    @app.get('/api/admin/overview')
    def admin_overview():
        user, error = require('dashboard')
        if error:
            return error
        with db() as conn:
            stats = conn.execute('''SELECT
                (SELECT COUNT(*) FROM users) AS users_total,
                (SELECT COUNT(*) FROM users WHERE created_at>=datetime('now','-7 days')) AS users_week,
                (SELECT COUNT(*) FROM users WHERE date(created_at)=date('now')) AS users_today,
                (SELECT COUNT(*) FROM admin_catalog_services) AS catalog_total,
                (SELECT COUNT(*) FROM admin_error_log WHERE created_at>=datetime('now','-24 hours')) AS errors_day,
                (SELECT COUNT(*) FROM admin_audit_log WHERE created_at>=datetime('now','-24 hours')) AS actions_day,
                (SELECT COUNT(*) FROM payment_orders) AS orders_total,
                (SELECT COUNT(*) FROM payment_orders WHERE status='pending') AS orders_pending,
                (SELECT COUNT(*) FROM payment_orders WHERE status='completed') AS orders_completed''').fetchone()
        return jsonify(dict(stats))

    @app.get('/api/admin/orders/funnel')
    def admin_orders_funnel():
        user, error = require('orders')
        if error:
            return error
        with db() as conn:
            totals = conn.execute('''SELECT
                COUNT(*) AS total,
                SUM(CASE WHEN status='pending' THEN 1 ELSE 0 END) AS pending,
                SUM(CASE WHEN status='processing' THEN 1 ELSE 0 END) AS processing,
                SUM(CASE WHEN status='completed' THEN 1 ELSE 0 END) AS completed,
                SUM(CASE WHEN status='failed' THEN 1 ELSE 0 END) AS failed,
                SUM(CASE WHEN status='cancelled' THEN 1 ELSE 0 END) AS cancelled
                FROM payment_orders''').fetchone()
            stages = conn.execute('''SELECT
                COUNT(DISTINCT CASE WHEN event_name='started' THEN order_id END) AS started,
                COUNT(DISTINCT CASE WHEN event_name='processing' THEN order_id END) AS processing,
                COUNT(DISTINCT CASE WHEN event_name='completed' THEN order_id END) AS completed,
                COUNT(DISTINCT CASE WHEN event_name='failed' THEN order_id END) AS failed,
                COUNT(DISTINCT CASE WHEN event_name='cancelled' THEN order_id END) AS cancelled
                FROM payment_order_events''').fetchone()
            by_type = conn.execute('''SELECT order_type,COUNT(*) AS total,
                SUM(CASE WHEN status='completed' THEN 1 ELSE 0 END) AS completed
                FROM payment_orders GROUP BY order_type ORDER BY total DESC''').fetchall()
        stage_data = dict(stages)
        started = stage_data.get('started') or 0
        for key in ('processing', 'completed', 'failed'):
            stage_data[key + '_rate'] = round((stage_data.get(key) or 0) * 100 / started, 1) if started else 0
        return jsonify({'totals': dict(totals), 'funnel': stage_data,
                        'by_type': [dict(row) for row in by_type]})

    @app.get('/api/admin/orders')
    def admin_orders_list():
        user, error = require('orders')
        if error:
            return error
        q = (request.args.get('q') or '').strip()[:120]
        status = (request.args.get('status') or '').strip()
        where = ['1=1']
        params = []
        if status in ('pending', 'processing', 'completed', 'failed', 'cancelled'):
            where.append('o.status=?')
            params.append(status)
        if q:
            like = f'%{q}%'
            where.append('(o.public_id LIKE ? OR u.email LIKE ? OR u.username LIKE ? OR o.description LIKE ?)')
            params.extend([like, like, like, like])
        clause = ' AND '.join(where)
        with db() as conn:
            orders = conn.execute(f'''SELECT o.*,u.email,u.username,
                (SELECT COUNT(*) FROM transactions t WHERE t.payment_order_id=o.id) AS transactions_count
                FROM payment_orders o JOIN users u ON u.id=o.user_id
                WHERE {clause} ORDER BY o.id DESC LIMIT 100''', params).fetchall()
            transactions = conn.execute('''SELECT t.id,t.user_id,t.kind,t.description,t.amount,t.currency,
                t.status,t.created_at,t.payment_order_id,u.email,u.username,p.public_id AS order_number,
                p.status AS payment_status
                FROM transactions t JOIN users u ON u.id=t.user_id
                LEFT JOIN payment_orders p ON p.id=t.payment_order_id
                ORDER BY t.id DESC LIMIT 100''').fetchall()
        return jsonify({'orders': [dict(row) for row in orders],
                        'transactions': [dict(row) for row in transactions]})

    @app.patch('/api/admin/orders/<int:order_id>/status')
    def admin_order_status_update(order_id):
        user, error = require('orders')
        if error:
            return error
        data = request.get_json(silent=True) or {}
        new_status = str(data.get('status', '')).strip()
        reason = str(data.get('reason', '')).strip()[:500]
        if new_status not in ('processing', 'failed', 'cancelled'):
            return jsonify({'error': 'Можно выбрать обработку, ошибку или отмену заказа.'}), 400
        with db() as conn:
            order = conn.execute('SELECT * FROM payment_orders WHERE id=?', (order_id,)).fetchone()
            if not order:
                return jsonify({'error': 'Заказ не найден.'}), 404
            allowed_transitions = {
                'pending': {'processing', 'failed', 'cancelled'},
                'processing': {'failed', 'cancelled'},
            }
            if new_status not in allowed_transitions.get(order['status'], set()):
                return jsonify({'error': 'Переход между выбранными статусами недоступен.'}), 409
            conn.execute('''UPDATE payment_orders SET status=?,failure_reason=?,
                updated_at=CURRENT_TIMESTAMP WHERE id=?''',
                (new_status, reason if new_status == 'failed' else '', order_id))
            conn.execute('''INSERT INTO payment_order_events(order_id,user_id,event_name,details)
                VALUES(?,?,?,?)''',
                (order_id, order['user_id'], new_status,
                 reason or ('Статус изменён администратором: ' + new_status)))
            audit(conn, user, 'order.status.' + new_status, 'payment_order', order_id,
                  f"{order['public_id'] or order_id}; {reason}")
        return jsonify({'ok': True, 'status': new_status})

    @app.get('/api/admin/audit')
    def admin_audit_list():
        user, error = require('audit')
        if error:
            return error
        try:
            page = max(1, int(request.args.get('page', '1')))
        except ValueError:
            page = 1
        q = (request.args.get('q') or '').strip()[:120]
        limit = 50
        where = ' WHERE 1=1'
        params = []
        if q:
            like = f'%{q}%'
            where += ' AND (actor_email LIKE ? OR action LIKE ? OR target_type LIKE ? OR target_id LIKE ? OR details LIKE ?)'
            params.extend([like] * 5)
        with db() as conn:
            total = conn.execute('SELECT COUNT(*) FROM admin_audit_log' + where, params).fetchone()[0]
            rows = conn.execute('SELECT * FROM admin_audit_log' + where +
                                ' ORDER BY id DESC LIMIT ? OFFSET ?',
                                params + [limit, (page - 1) * limit]).fetchall()
        return jsonify({'items': [dict(x) for x in rows], 'count': total, 'page': page,
                        'pages': max(1, (total + limit - 1) // limit)})

    @app.get('/api/admin/registrations')
    def admin_registrations():
        user, error = require('registrations')
        if error:
            return error
        try:
            days = min(90, max(7, int(request.args.get('days', '30'))))
        except ValueError:
            days = 30
        with db() as conn:
            rows = conn.execute('''SELECT date(created_at) AS day, COUNT(*) AS count
                FROM users WHERE created_at>=datetime('now', ?)
                GROUP BY date(created_at) ORDER BY day''', (f'-{days} days',)).fetchall()
            totals = conn.execute('''SELECT
                COUNT(*) AS total,
                SUM(CASE WHEN created_at>=datetime('now','-1 day') THEN 1 ELSE 0 END) AS day,
                SUM(CASE WHEN created_at>=datetime('now','-7 days') THEN 1 ELSE 0 END) AS week,
                SUM(CASE WHEN created_at>=datetime('now','-30 days') THEN 1 ELSE 0 END) AS month
                FROM users''').fetchone()
        return jsonify({'items': [dict(x) for x in rows], 'totals': dict(totals), 'days': days})

    @app.get('/api/admin/catalog')
    def admin_catalog_list():
        user, error = require('catalog')
        if error:
            return error
        q = (request.args.get('q') or '').strip()[:120]
        with db() as conn:
            rows = conn.execute('''SELECT * FROM admin_catalog_services
                WHERE name LIKE ? OR category LIKE ? ORDER BY category,sort_order,name''',
                (f'%{q}%', f'%{q}%')).fetchall()
            categories = [x['category'] for x in conn.execute(
                'SELECT DISTINCT category FROM admin_catalog_services WHERE is_active=1 ORDER BY category').fetchall()]
        return jsonify({'items': [dict(x) for x in rows], 'categories': categories, 'managed': True})

    @app.post('/api/admin/catalog')
    def admin_catalog_create():
        user, error = require('catalog')
        if error:
            return error
        data = request.get_json(silent=True) or {}
        name = str(data.get('name', '')).strip()[:120]
        category = str(data.get('category', '')).strip()[:80]
        description = str(data.get('description', '')).strip()[:500]
        image_path = str(data.get('image_path', '')).strip()[:500]
        service_url = str(data.get('service_url', '')).strip()[:500]
        try:
            sort_order = int(data.get('sort_order', 0))
        except (TypeError, ValueError):
            return jsonify({'error': 'Порядок сортировки должен быть числом.'}), 400
        if not name or not category:
            return jsonify({'error': 'Укажите название и категорию сервиса.'}), 400
        if service_url and not service_url.startswith(('/', 'https://')):
            return jsonify({'error': 'Ссылка должна быть локальным путём или HTTPS-адресом.'}), 400
        with db() as conn:
            cur = conn.execute('''INSERT INTO admin_catalog_services
                (name,category,description,image_path,service_url,sort_order)
                VALUES(?,?,?,?,?,?)''',
                (name, category, description, image_path, service_url, sort_order))
            audit(conn, user, 'catalog.create', 'catalog_service', cur.lastrowid, name)
        return jsonify({'ok': True, 'id': cur.lastrowid}), 201

    @app.patch('/api/admin/catalog/<int:item_id>')
    def admin_catalog_update(item_id):
        user, error = require('catalog')
        if error:
            return error
        data = request.get_json(silent=True) or {}
        with db() as conn:
            old = conn.execute('SELECT * FROM admin_catalog_services WHERE id=?', (item_id,)).fetchone()
            if not old:
                return jsonify({'error': 'Сервис не найден.'}), 404
            values = {
                'name': str(data.get('name', old['name'])).strip()[:120],
                'category': str(data.get('category', old['category'])).strip()[:80],
                'description': str(data.get('description', old['description'])).strip()[:500],
                'image_path': str(data.get('image_path', old['image_path'])).strip()[:500],
                'service_url': str(data.get('service_url', old['service_url'])).strip()[:500],
            }
            if not values['name'] or not values['category']:
                return jsonify({'error': 'Название и категория обязательны.'}), 400
            if values['service_url'] and not values['service_url'].startswith(('/', 'https://')):
                return jsonify({'error': 'Ссылка должна быть локальным путём или HTTPS-адресом.'}), 400
            try:
                sort_order = int(data.get('sort_order', old['sort_order']))
            except (TypeError, ValueError):
                return jsonify({'error': 'Порядок сортировки должен быть числом.'}), 400
            is_active = 1 if data.get('is_active', old['is_active']) else 0
            conn.execute('''UPDATE admin_catalog_services SET name=?,category=?,description=?,
                image_path=?,service_url=?,sort_order=?,is_active=?,updated_at=CURRENT_TIMESTAMP
                WHERE id=?''', (*values.values(), sort_order, is_active, item_id))
            audit(conn, user, 'catalog.update', 'catalog_service', item_id, values['name'])
        return jsonify({'ok': True})

    @app.delete('/api/admin/catalog/<int:item_id>')
    def admin_catalog_delete(item_id):
        user, error = require('catalog')
        if error:
            return error
        with db() as conn:
            row = conn.execute('SELECT name FROM admin_catalog_services WHERE id=?', (item_id,)).fetchone()
            if not row:
                return jsonify({'error': 'Сервис не найден.'}), 404
            conn.execute('DELETE FROM admin_catalog_services WHERE id=?', (item_id,))
            audit(conn, user, 'catalog.delete', 'catalog_service', item_id, row['name'])
        return jsonify({'ok': True})

    @app.get('/api/catalog/services')
    def public_catalog_services():
        with db() as conn:
            rows = conn.execute('''SELECT id,name,category,description,image_path,service_url
                FROM admin_catalog_services WHERE is_active=1 ORDER BY category,sort_order,name''').fetchall()
        return jsonify({'items': [dict(x) for x in rows]})

    @app.get('/api/admin/fees')
    def admin_fees_get():
        user, error = require('fees')
        if error:
            return error
        defaults = {'card_issue_fee': '490', 'topup_fee_percent': '0', 'service_fee_percent': '0'}
        with db() as conn:
            for key, value in defaults.items():
                conn.execute('INSERT OR IGNORE INTO admin_settings(setting_key,setting_value) VALUES(?,?)', (key, value))
            rows = conn.execute('SELECT setting_key,setting_value FROM admin_settings').fetchall()
        return jsonify({'settings': {x['setting_key']: x['setting_value'] for x in rows}})

    @app.put('/api/admin/fees')
    def admin_fees_update():
        user, error = require('fees')
        if error:
            return error
        data = request.get_json(silent=True) or {}
        keys = ('card_issue_fee', 'topup_fee_percent', 'service_fee_percent')
        clean = {}
        for key in keys:
            try:
                value = round(float(data.get(key, 0)), 2)
            except (TypeError, ValueError):
                return jsonify({'error': 'Все значения должны быть числами.'}), 400
            if value < 0 or value > 100000:
                return jsonify({'error': 'Значение тарифа находится вне допустимого диапазона.'}), 400
            if key.endswith('_percent') and value > 100:
                return jsonify({'error': 'Комиссия в процентах не может превышать 100%.'}), 400
            clean[key] = f'{value:.2f}'
        with db() as conn:
            for key, value in clean.items():
                conn.execute('''INSERT INTO admin_settings(setting_key,setting_value,updated_by,updated_at)
                    VALUES(?,?,?,CURRENT_TIMESTAMP)
                    ON CONFLICT(setting_key) DO UPDATE SET setting_value=excluded.setting_value,
                    updated_by=excluded.updated_by,updated_at=CURRENT_TIMESTAMP''',
                    (key, value, user['id']))
            audit(conn, user, 'fees.update', 'settings', 'fees', str(clean))
        return jsonify({'ok': True, 'settings': clean, 'note': 'Тарифы сохранены как демонстрационные настройки. Они не инициируют реальные списания.'})

    @app.post('/api/admin/announcements')
    def admin_announcement_create():
        user, error = require('announcements')
        if error:
            return error
        data = request.get_json(silent=True) or {}
        title = str(data.get('title', '')).strip()[:120]
        body = str(data.get('body', '')).strip()[:3000]
        audience = data.get('audience', 'all')
        if audience not in ('all', 'active'):
            return jsonify({'error': 'Выберите допустимую аудиторию.'}), 400
        if not title or len(body) < 3:
            return jsonify({'error': 'Укажите заголовок и текст уведомления.'}), 400
        with db() as conn:
            users = conn.execute("SELECT id FROM users WHERE account_status='active'" if audience == 'active'
                                 else 'SELECT id FROM users').fetchall()
            cur = conn.execute('''INSERT INTO admin_announcements
                (title,body,audience,created_by,recipients_count) VALUES(?,?,?,?,?)''',
                (title, body, audience, user['id'], len(users)))
            conn.executemany('INSERT INTO notifications(user_id,title,body) VALUES(?,?,?)',
                             [(x['id'], title, body) for x in users])
            audit(conn, user, 'announcement.send', 'announcement', cur.lastrowid,
                  f'{title}; получателей: {len(users)}')
        return jsonify({'ok': True, 'id': cur.lastrowid, 'recipients': len(users),
                        'note': 'Уведомления созданы внутри личных кабинетов. Email-рассылка не выполнялась.'}), 201

    @app.get('/api/admin/errors')
    def admin_errors_list():
        user, error = require('errors')
        if error:
            return error
        try:
            page = max(1, int(request.args.get('page', '1')))
        except ValueError:
            page = 1
        with db() as conn:
            rows = conn.execute('''SELECT e.*,u.email AS user_email FROM admin_error_log e
                LEFT JOIN users u ON u.id=e.user_id ORDER BY e.id DESC LIMIT 50 OFFSET ?''',
                ((page - 1) * 50,)).fetchall()
            total = conn.execute('SELECT COUNT(*) FROM admin_error_log').fetchone()[0]
        return jsonify({'items': [dict(x) for x in rows], 'count': total, 'page': page})

    @app.post('/api/admin/users/<int:user_id>/status')
    def admin_user_status_update(user_id):
        user, error = require('users')
        if error:
            return error
        data = request.get_json(silent=True) or {}
        status = data.get('status')
        reason = str(data.get('reason', '')).strip()[:500]
        if status not in ('active', 'blocked'):
            return jsonify({'error': 'Недопустимый статус аккаунта.'}), 400
        if user_id == user['id'] and status == 'blocked':
            return jsonify({'error': 'Нельзя заблокировать собственный аккаунт.'}), 400
        with db() as conn:
            target = conn.execute('SELECT id,email,username,account_status FROM users WHERE id=?', (user_id,)).fetchone()
            if not target:
                return jsonify({'error': 'Пользователь не найден.'}), 404
            if is_root({'email': target['email']}) or admin_role({'id': target['id'], 'email': target['email']}):
                return jsonify({'error': 'Нельзя блокировать аккаунт администратора.'}), 403
            conn.execute('''UPDATE users SET account_status=?,blocked_at=?,
                blocked_reason=? WHERE id=?''',
                (status, datetime.utcnow().isoformat(timespec='seconds') if status == 'blocked' else None,
                 reason if status == 'blocked' else None, user_id))
            audit(conn, user, 'user.' + status, 'user', user_id,
                  f"{target['email']}; {reason}" if reason else target['email'])
        return jsonify({'ok': True, 'status': status})

    @app.get('/api/admin/roles')
    def admin_roles_list():
        user, error = require('roles')
        if error:
            return error
        with db() as conn:
            rows = conn.execute('''SELECT a.user_id,a.role_name,a.is_active,a.created_at,
                u.email,u.username FROM admin_accounts a JOIN users u ON u.id=a.user_id
                ORDER BY a.created_at DESC''').fetchall()
        return jsonify({'admins': [dict(x) for x in rows], 'roles': ROLE_LABELS,
                        'permissions': {k: sorted(v) for k, v in ROLE_PERMISSIONS.items()}})

    @app.post('/api/admin/roles')
    def admin_roles_update():
        user, error = require('roles')
        if error:
            return error
        if not is_root(user):
            return jsonify({'error': 'Назначать и отзывать административные права может только главный администратор из OPENPAY_ADMIN_EMAILS.'}), 403
        data = request.get_json(silent=True) or {}
        try:
            target_id = int(data.get('user_id'))
        except (TypeError, ValueError):
            return jsonify({'error': 'Укажите корректный ID пользователя.'}), 400
        role = data.get('role')
        active = bool(data.get('active', True))
        if role not in ROLE_PERMISSIONS or role == 'superadmin':
            return jsonify({'error': 'Выберите одну из доступных ролей.'}), 400
        with db() as conn:
            target = conn.execute('SELECT id,email FROM users WHERE id=?', (target_id,)).fetchone()
            if not target:
                return jsonify({'error': 'Пользователь не найден.'}), 404
            if target['email'].casefold() in configured_admin_emails():
                return jsonify({'error': 'Главный администратор определяется настройкой окружения.'}), 400
            conn.execute('''INSERT INTO admin_accounts(user_id,role_name,is_active,created_by)
                VALUES(?,?,?,?) ON CONFLICT(user_id) DO UPDATE SET role_name=excluded.role_name,
                is_active=excluded.is_active,updated_at=CURRENT_TIMESTAMP''',
                (target_id, role, 1 if active else 0, user['id']))
            audit(conn, user, 'admin.role.update', 'user', target_id,
                  f"{target['email']}; роль: {ROLE_LABELS[role]}; активен: {active}")
        return jsonify({'ok': True})

    @app.delete('/api/admin/roles/<int:user_id>')
    def admin_roles_delete(user_id):
        user, error = require('roles')
        if error:
            return error
        if not is_root(user):
            return jsonify({'error': 'Отзывать административные права может только главный администратор.'}), 403
        with db() as conn:
            row = conn.execute('SELECT u.email FROM admin_accounts a JOIN users u ON u.id=a.user_id WHERE a.user_id=?',
                               (user_id,)).fetchone()
            if not row:
                return jsonify({'error': 'Администратор не найден.'}), 404
            conn.execute('DELETE FROM admin_accounts WHERE user_id=?', (user_id,))
            audit(conn, user, 'admin.role.remove', 'user', user_id, row['email'])
        return jsonify({'ok': True})

    @app.errorhandler(404)
    def page_not_found(error):
        return render_template('404.html'), 404

    @app.errorhandler(403)
    def forbidden_page(error):
        return render_template('403.html'), 403

    @app.errorhandler(500)
    def internal_error(error):
        try:
            original = getattr(error, 'original_exception', None)
            message = str(original or error)[:1000]
            trace = ''.join(traceback.format_exception(type(original), original, original.__traceback__)) if original else ''
            with db() as conn:
                conn.execute('''INSERT INTO admin_error_log(error_type,message,path,method,user_id,traceback)
                    VALUES(?,?,?,?,?,?)''',
                    (type(original).__name__ if original else 'InternalServerError', message,
                     request.path[:500], request.method[:12], session.get('user_id'), trace[-12000:]))
        except Exception:
            app.logger.exception('Не удалось сохранить запись об ошибке OpenPay')
        app.logger.error('Ошибка 500 на %s %s', request.method, request.path)
        return render_template('500.html'), 500

    @app.context_processor
    def inject_admin_navigation():
        try:
            user = current_user()
        except Exception:
            return {}
        if not user:
            return {}
        role = admin_role(user)
        return {'openpay_admin_role': role,
                'openpay_admin_permissions': sorted(ROLE_PERMISSIONS.get(role, set())) if role else []}
