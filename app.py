"""
Utilities Network Web Interface

Run: python app.py        (development)
Run: python serve.py      (production via Waitress / IIS HttpPlatformHandler)
"""
import logging
import hashlib
import hmac
import os
import io
import csv
import json
from datetime import datetime, timezone
from contextlib import contextmanager
from functools import wraps

import pyodbc
from flask import Flask, render_template, request, jsonify, redirect, url_for, session, flash, Response, g
from werkzeug.security import generate_password_hash, check_password_hash

from config import Config
import ad_auth

logging.basicConfig(level=logging.INFO, format='%(asctime)s [%(levelname)s] %(name)s: %(message)s')
log = logging.getLogger('assetdb')

app = Flask(__name__)
app.config.from_object(Config)

# UTC Timestamp
def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)

if app.config.get('BEHIND_PROXY'):
    from werkzeug.middleware.proxy_fix import ProxyFix
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1, x_prefix=1)
    # Behind IIS HTTPS termination: harden session cookies.
    app.config.update(
        SESSION_COOKIE_SECURE=True,    # only send the cookie over HTTPS
        SESSION_COOKIE_HTTPONLY=True,  # not readable from JavaScript
        SESSION_COOKIE_SAMESITE='Lax', # mitigates CSRF on top-level navigations
    )

# CSRF protection for all POST routes. Off by default so this file is a drop-in;
# flip CSRF_ENABLED = True in config.py AFTER adding this inside every <form method="post">:
#     <input type="hidden" name="csrf_token" value="{{ csrf_token() }}">
if app.config.get('CSRF_ENABLED'):
    from flask_wtf import CSRFProtect
    CSRFProtect(app)


# -------- Database (MSSQL via pyodbc) --------

def _connection_string() -> str:
    # Create an ODBC connection string from config.
    c = app.config
    parts = [
        f"DRIVER={{{c['DB_DRIVER']}}}",
        f"SERVER={c['DB_SERVER']},{c['DB_PORT']}",
        f"DATABASE={c['DB_DATABASE']}",
        f"Encrypt={c['DB_ENCRYPT']}",
        f"TrustServerCertificate={c['DB_TRUST_SERVER_CERT']}",
    ]
    if c['DB_AUTH'] == 'windows':
        parts.append("Trusted_Connection=yes")
    else:
        parts.append(f"UID={c['DB_USERNAME']}")
        parts.append(f"PWD={c['DB_PASSWORD']}")
    return ";".join(parts) + ";"


@contextmanager
def get_db():
    #Yields a pyodbc connection. Commits on clean exit, rolls back on error.
    conn = pyodbc.connect(_connection_string(), timeout=10)
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def _clean(v):
    """Strip trailing padding from nchar columns; leave other types alone."""
    return v.rstrip() if isinstance(v, str) else v


def _rows_to_dicts(cursor):
    cols = [d[0] for d in cursor.description]
    return [dict(zip(cols, (_clean(v) for v in row))) for row in cursor.fetchall()]


def _row_to_dict(cursor):
    row = cursor.fetchone()
    if row is None:
        return None
    cols = [d[0] for d in cursor.description]
    return dict(zip(cols, (_clean(v) for v in row)))


# Bracket-quoted table names from config (never from user input).
def T_NET():  return f"[{app.config['TABLE_NETWORKS']}]"
def T_SUB():  return f"[{app.config['TABLE_SUBNETS']}]"
def T_DEV():  return f"[{app.config['TABLE_DEVICES']}]"


# ---------- Column definitions ----------
# Each level's columns: (db_column, Display Label). These drive the
# table headers, the inline edit form, the INSERT/UPDATE statements, and search.

NETWORK_KEY = 'NETWORK_NAME'
NETWORK_COLUMNS = [
    ('NETWORK_NAME', 'Network Name'),
    ('IP',           'IP Address'),
    ('SUBNET',       'Subnet Mask'),
    ('DNS_PRIMARY',  'DNS Primary'),
    ('DNS_BACKUP',   'DNS Backup'),
    ('DHCP_PRIMARY', 'DHCP Primary'),
    ('DHCP_BACKUP',  'DHCP Backup'),
    ('WINS_PRIMARY', 'WINS Primary'),
    ('WINS_BACKUP',  'WINS Backup'),
]

SUBNET_KEY = 'Subnet'          # smallint — the subnet number
SUBNET_PARENT = 'Network_Name' # links a subnet row to its network (not on the form)
SUBNET_COLUMNS = [
    ('Subnet',                  'Subnet #'),
    ('Name',                    'Subnet Name'),
    ('VLAN',                    'VLAN'),
    ('ID',                      'ID'),
    ('Subnet_Mask',             'Subnet Mask'),
    ('Subnet_Broadcast',        'Subnet Broadcast'),
    ('Host_Range_Low',          'Host Range Low'),
    ('Host_Range_High',         'Host Range High'),
    ('Maximum_Hosts',           'Maximum Hosts'),
    ('DHCP_Exclusion_Low',      'DHCP Exclusion Low'),
    ('DHCP_Exclusion_High',     'DHCP Exclusion High'),
    ('DHCP_Primary_Scope_Low',  'DHCP Primary Scope Low'),
    ('DHCP_Primary_Scope_High', 'DHCP Primary Scope High'),
    ('DHCP_Backup_Scope_Low',   'DHCP Backup Scope Low'),
    ('DHCP_Backup_Scope_High',  'DHCP Backup Scope High'),
    ('Redundancy_Manager',      'Redundancy Manager'),
    ('Primary_Coupling_Switch', 'Primary Coupling Switch'),
    ('Standby_Coupling_Switch', 'Standby Coupling Switch'),
    ('Default_Gateway',         'Default Gateway'),
]
# smallint NOT NULL, must arrive as whole numbers.
SUBNET_INT_FIELDS = {'Subnet': True, 'VLAN': True, 'Maximum_Hosts': True}  # field -> required

DEVICE_KEY = 'IP'
DEVICE_PARENT = 'VLAN'          # devices link to their subnet by matching VLAN number
DEVICE_COLUMNS = [
    ('IP',          'IP Address'),
    ('Device',      'Device'),
    ('Description', 'Description'),
    ('Location',    'Location'),
    ('VLAN',        'VLAN'),
]
DEVICE_INT_FIELDS = {'VLAN': False}  # smallint, nullable

# Just the db column names per level
NETWORK_FIELDS = [c for c, _ in NETWORK_COLUMNS]
SUBNET_FIELDS  = [c for c, _ in SUBNET_COLUMNS]
DEVICE_FIELDS  = [c for c, _ in DEVICE_COLUMNS]


def init_db():
    """
    Create ONLY the app-owned tables (users, audit_log) if missing, and seed the
    backdoor admin.
    """
    with get_db() as conn:
        cur = conn.cursor()

        cur.execute("""
        IF NOT EXISTS (SELECT * FROM sysobjects WHERE name='users' AND xtype='U')
        CREATE TABLE users (
            id            INT IDENTITY(1,1) PRIMARY KEY,
            username      NVARCHAR(256) NOT NULL UNIQUE,
            email         NVARCHAR(256),
            display_name  NVARCHAR(256),
            password_hash NVARCHAR(128),
            auth_source   NVARCHAR(10)  NOT NULL,
            role          NVARCHAR(10)  NOT NULL DEFAULT 'user',
            is_active     BIT           NOT NULL DEFAULT 1,
            created_at    DATETIME2     NOT NULL,
            last_login_at DATETIME2
        );
        """)

        cur.execute("""
        IF NOT EXISTS (SELECT * FROM sysobjects WHERE name='audit_log' AND xtype='U')
        CREATE TABLE audit_log (
            id           INT IDENTITY(1,1) PRIMARY KEY,
            occurred_at  DATETIME2     NOT NULL,
            user_id      INT,
            username     NVARCHAR(256),
            action       NVARCHAR(20)  NOT NULL,
            entity_type  NVARCHAR(20)  NOT NULL,
            entity_key   NVARCHAR(128),
            entity_label NVARCHAR(256),
            changes      NVARCHAR(MAX)
        );
        """)
        cur.execute("""
        IF NOT EXISTS (SELECT * FROM sys.indexes WHERE name='idx_audit_occurred')
            CREATE INDEX idx_audit_occurred ON audit_log(occurred_at DESC);
        """)

        # Seed backdoor admin
        backdoor = app.config['BACKDOOR_USERNAME']
        cur.execute("SELECT id FROM users WHERE username = ?", (backdoor,))
        if cur.fetchone() is None:
            cur.execute(
                """INSERT INTO users (username, email, display_name, password_hash, auth_source, role, created_at)
                   VALUES (?, ?, ?, ?, 'local', 'admin', ?)""",
                (backdoor, '', 'Local Administrator',
                 hash_password(app.config['BACKDOOR_DEFAULT_PASSWORD']), utcnow())
            )
            log.warning("Created backdoor admin '%s' with default password. CHANGE IT IMMEDIATELY.", backdoor)


# ---------- Auth helpers ----------

def hash_password(pw: str) -> str:
    return generate_password_hash(pw, method='pbkdf2:sha256:600000')


def _legacy_hash(pw: str) -> str:
    salt = b'assetdb-static-salt'
    return hashlib.sha256(salt + pw.encode()).hexdigest()


def verify_password(pw: str, stored_hash: str) -> tuple:
    """
    Returns (ok, needs_rehash). Accepts both the new werkzeug format and the
    legacy static-salt SHA-256 format; legacy hashes are flagged for rehash so
    they get upgraded on the next successful login / password check.
    """
    if not stored_hash:
        return False, False
    if '$' in stored_hash:  # werkzeug format: method$salt$hash
        return check_password_hash(stored_hash, pw), False
    # Legacy: bare 64-char hex digest
    return hmac.compare_digest(stored_hash, _legacy_hash(pw)), True


def current_user():
    """Load the logged-in user, cached per request on flask.g (one DB hit per request)."""
    if 'user' not in g:
        g.user = None
        uid = session.get('user_id')
        if uid:
            with get_db() as conn:
                cur = conn.cursor()
                cur.execute("SELECT * FROM users WHERE id = ? AND is_active = 1", (uid,))
                g.user = _row_to_dict(cur)
    return g.user


@app.context_processor
def inject_user():
    return {'user': current_user()}


def login_required(view):
    @wraps(view)
    def wrapper(*args, **kwargs):
        if not current_user():
            return redirect(url_for('login'))
        return view(*args, **kwargs)
    return wrapper


def role_required(*roles):
    def decorator(view):
        @wraps(view)
        def wrapper(*args, **kwargs):
            u = current_user()
            if not u or u['role'] not in roles:
                flash('You do not have permission to do that.', 'error')
                return redirect(url_for('dashboard'))
            return view(*args, **kwargs)
        return wrapper
    return decorator


# ---------- AD group -> role mapping ----------

_ROLE_RANK = {'user': 0, 'agent': 1, 'admin': 2}

def _group_cn(dn: str) -> str:
    """
    Pull the CN (common name) out of a group's distinguished name, e.g.
    'CN=Domain Admins,CN=Users,DC=utilities,DC=uiowa,DC=edu' -> 'Domain Admins'.
    Falls back to the raw value if it isn't a DN-shaped string.
    """
    if not dn:
        return ''
    first_component = dn.split(',')[0]
    if '=' in first_component:
        return first_component.split('=', 1)[1].strip()
    return first_component.strip()


def _is_member_of(groups, group_name) -> bool:
    """True if any of the user's AD group DNs match group_name by CN (case-insensitive)."""
    target = (group_name or '').strip().lower()
    if not target:
        return False
    return any(_group_cn(g).lower() == target for g in groups)


def _role_from_ad_groups(groups) -> str | None:
    """
    Map AD group membership to an app role. Checked highest-privilege first,
    so someone in both groups gets 'admin'. Returns None if in neither group
    (meaning: don't auto-assign a role, leave as-is / default to 'user').
      - AD_ADMIN_ROLE_GROUP (e.g. "xx-IPDatabase-Admins") -> 'admin'
      - AD_AGENT_ROLE_GROUP (e.g. "Domain Admins")         -> 'agent'
    """
    if _is_member_of(groups, app.config.get('AD_ADMIN_ROLE_GROUP')):
        return 'admin'
    if _is_member_of(groups, app.config.get('AD_AGENT_ROLE_GROUP')):
        return 'agent'
    return None


# Create or update a local record for an authenticated AD user. Returns user id.
def upsert_ad_user(ad_info: dict) -> int:
    now = utcnow()
    username = ad_info['username'].lower()
    mapped_role = _role_from_ad_groups(ad_info.get('groups', []))

    with get_db() as conn:
        cur = conn.cursor()
        cur.execute("SELECT id, role FROM users WHERE username = ?", (username,))
        row = cur.fetchone()
        if row:
            user_id, current_role = row[0], row[1]
            # Only ever promote automatically based on group membership — never
            # silently demote someone who was manually granted a higher role but
            # isn't (or is no longer) in the mapped AD group.
            should_promote = mapped_role is not None and _ROLE_RANK[mapped_role] > _ROLE_RANK.get(current_role, 0)
            new_role = mapped_role if should_promote else current_role
            cur.execute(
                """UPDATE users SET display_name = ?, email = ?, last_login_at = ?, is_active = 1, role = ?
                   WHERE id = ?""",
                (ad_info['display_name'], ad_info['email'], now, new_role, user_id)
            )
            if should_promote:
                log.info("Promoted AD user '%s' to %s based on AD group membership", username, new_role)
            return user_id

        role = mapped_role or 'user'
        cur.execute(
            """INSERT INTO users (username, email, display_name, auth_source, role, created_at, last_login_at)
               OUTPUT INSERTED.id
               VALUES (?, ?, ?, 'ad', ?, ?, ?)""",
            (username, ad_info['email'], ad_info['display_name'], role, now, now)
        )
        new_id = cur.fetchone()[0]
        log.info("Auto-provisioned new AD user: %s (role: %s)", username, role)
        return new_id

# Write one audit row in the SAME transaction as the change it describes
def record_audit(conn, action, entity_type, entity_key, entity_label, changes=None):
    u = current_user()
    cur = conn.cursor()
    cur.execute(
        """INSERT INTO audit_log
           (occurred_at, user_id, username, action, entity_type, entity_key, entity_label, changes)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
        (utcnow(),
         u['id'] if u else None,
         u['username'] if u else 'system',
         action, entity_type, str(entity_key), entity_label,
         json.dumps(changes) if changes else None)
    )


def _collect(form, fields):
    """Pull a dict of {field: stripped value} from a form for the given fields."""
    return {f: (form.get(f, '') or '').strip() for f in fields}


def _coerce_ints(data: dict, int_fields: dict):
    """
    Convert the smallint columns from form strings to ints, in place.
    int_fields maps field name -> required (True/False). Raises ValueError with
    a user-facing message on bad input.
    """
    for field, required in int_fields.items():
        raw = data.get(field, '')
        raw = '' if raw is None else str(raw).strip()
        if raw == '':
            if required:
                raise ValueError(f'{field} is required and must be a whole number.')
            data[field] = None
            continue
        try:
            data[field] = int(raw)
        except ValueError:
            raise ValueError(f'{field} must be a whole number (got "{raw}").')


def _diff(before: dict, after: dict, fields) -> dict:
    """Return {field:[old,new]} for fields whose value changed."""
    changes = {}
    for f in fields:
        old = '' if before.get(f) is None else str(before.get(f))
        new = '' if after.get(f) is None else str(after.get(f))
        if old != new:
            changes[f] = [old, new]
    return changes


def _subnet_vlan(subnet_row: dict):
    """The VLAN number devices match against to belong to this subnet."""
    return subnet_row.get('VLAN')


# ---------- Routes: Auth ----------

@app.route('/login', methods=['GET', 'POST'])
def login():
    if current_user():
        return redirect(url_for('dashboard'))

    if request.method == 'POST':
        username = request.form.get('username', '').strip().lower()
        password = request.form.get('password', '')

        if not username or not password:
            flash('Username and password are required.', 'error')
            return render_template('login.html', ad_enabled=app.config['AD_ENABLED'])

        user_id = None
        backdoor = app.config['BACKDOOR_USERNAME'].lower()

        if username == backdoor:
            with get_db() as conn:
                cur = conn.cursor()
                cur.execute(
                    "SELECT * FROM users WHERE username = ? AND auth_source = 'local' AND is_active = 1",
                    (backdoor,)
                )
                row = _row_to_dict(cur)
            ok, needs_rehash = verify_password(password, row['password_hash']) if row else (False, False)
            if ok:
                user_id = row['id']
                with get_db() as conn:
                    cur = conn.cursor()
                    cur.execute("UPDATE users SET last_login_at = ? WHERE id = ?",
                                (utcnow(), row['id']))
                    if needs_rehash:
                        # Transparently upgrade a legacy static-salt hash to PBKDF2.
                        cur.execute("UPDATE users SET password_hash = ? WHERE id = ?",
                                    (hash_password(password), row['id']))
                        log.info("Upgraded legacy password hash for '%s'", backdoor)
                log.info("Backdoor admin '%s' logged in", backdoor)
            else:
                flash('Invalid username or password.', 'error')
                return render_template('login.html', ad_enabled=app.config['AD_ENABLED'])

        elif app.config['AD_ENABLED']:
            try:
                ad_info = ad_auth.authenticate(username, password, app.config)
            except ad_auth.ADUnavailableError as e:
                log.error("AD unavailable during login attempt by '%s': %s", username, e)
                flash('Cannot reach the directory server right now. '
                      'If you are an administrator, sign in with your local account.', 'error')
                return render_template('login.html', ad_enabled=app.config['AD_ENABLED'])

            if not ad_info:
                flash('Invalid username or password.', 'error')
                return render_template('login.html', ad_enabled=app.config['AD_ENABLED'])

            user_id = upsert_ad_user(ad_info)
        else:
            flash('Active Directory authentication is disabled and you are not the backdoor admin.', 'error')
            return render_template('login.html', ad_enabled=app.config['AD_ENABLED'])

        session.clear()
        session['user_id'] = user_id
        session.permanent = True
        with get_db() as conn:
            cur = conn.cursor()
            cur.execute("SELECT username, display_name FROM users WHERE id = ?", (user_id,))
            u = _row_to_dict(cur)
        flash(f'Welcome, {u["display_name"] or u["username"]}!', 'success')
        return redirect(url_for('dashboard'))

    return render_template('login.html', ad_enabled=app.config['AD_ENABLED'])


@app.route('/logout')
def logout():
    session.clear()
    flash('You have been logged out.', 'success')
    return redirect(url_for('login'))


# ---------- Level 1: Networks ----------
# Key: NETWORK_NAME. Route param `network_id` carries the network NAME.

@app.route('/')
@login_required
def dashboard():
    with get_db() as conn:
        cur = conn.cursor()
        cur.execute(f"SELECT * FROM {T_NET()} ORDER BY NETWORK_NAME ASC")
        networks = _rows_to_dicts(cur)
        # subnet counts per network for a small badge
        cur.execute(f"SELECT Network_Name, COUNT(*) AS c FROM {T_SUB()} GROUP BY Network_Name")
        counts = {(r['Network_Name'] or ''): r['c'] for r in _rows_to_dicts(cur)}
    for n in networks:
        n['subnet_count'] = counts.get(n['NETWORK_NAME'], 0)
    return render_template('networks.html', networks=networks,
                           columns=NETWORK_COLUMNS, fields=NETWORK_FIELDS,
                           key=NETWORK_KEY)


@app.route('/networks/add', methods=['POST'])
@login_required
@role_required('agent', 'admin')
def add_network():
    data = _collect(request.form, NETWORK_FIELDS)
    if not data[NETWORK_KEY]:
        flash('Network Name is required.', 'error')
        return redirect(url_for('dashboard'))
    with get_db() as conn:
        cur = conn.cursor()
        cur.execute(f"SELECT 1 FROM {T_NET()} WHERE NETWORK_NAME = ?", (data[NETWORK_KEY],))
        if cur.fetchone():
            flash(f'A network named "{data[NETWORK_KEY]}" already exists.', 'error')
            return redirect(url_for('dashboard'))
        cols = NETWORK_FIELDS
        placeholders = ', '.join('?' for _ in cols)
        cur.execute(
            f"INSERT INTO {T_NET()} ({', '.join(cols)}) VALUES ({placeholders})",
            [data[c] for c in cols]
        )
        record_audit(conn, 'create', 'network', data[NETWORK_KEY], data[NETWORK_KEY])
    flash(f'Network "{data[NETWORK_KEY]}" added.', 'success')
    return redirect(url_for('dashboard'))


@app.route('/networks/<network_id>/update', methods=['POST'])
@login_required
@role_required('agent', 'admin')
def update_network(network_id):
    data = _collect(request.form, NETWORK_FIELDS)
    if not data[NETWORK_KEY]:
        flash('Network Name is required.', 'error')
        return redirect(url_for('dashboard'))
    with get_db() as conn:
        cur = conn.cursor()
        cur.execute(f"SELECT * FROM {T_NET()} WHERE NETWORK_NAME = ?", (network_id,))
        before = _row_to_dict(cur)
        if not before:
            flash('Network not found.', 'error')
            return redirect(url_for('dashboard'))
        changes = _diff(before, data, NETWORK_FIELDS)
        set_clause = ', '.join(f"{c} = ?" for c in NETWORK_FIELDS)
        cur.execute(
            f"UPDATE {T_NET()} SET {set_clause} WHERE NETWORK_NAME = ?",
            [data[c] for c in NETWORK_FIELDS] + [network_id]
        )
        # No FK in the legacy schema: if the network was renamed, re-point its subnets.
        if data[NETWORK_KEY] != network_id:
            cur.execute(f"UPDATE {T_SUB()} SET Network_Name = ? WHERE Network_Name = ?",
                        (data[NETWORK_KEY], network_id))
        if changes:
            record_audit(conn, 'update', 'network', data[NETWORK_KEY], data[NETWORK_KEY], changes)
    flash('Network updated.', 'success')
    return redirect(url_for('dashboard'))


@app.route('/networks/<network_id>/delete', methods=['POST'])
@login_required
@role_required('admin')
def delete_network(network_id):
    with get_db() as conn:
        cur = conn.cursor()
        cur.execute(f"SELECT * FROM {T_NET()} WHERE NETWORK_NAME = ?", (network_id,))
        if not _row_to_dict(cur):
            flash('Network not found.', 'error')
            return redirect(url_for('dashboard'))
        # Manual cascade (legacy schema has no foreign keys):
        # devices of each subnet -> subnets -> network, all in one transaction.
        cur.execute(f"SELECT * FROM {T_SUB()} WHERE Network_Name = ?", (network_id,))
        subnets = _rows_to_dicts(cur)
        for s in subnets:
            if s['VLAN'] is not None:
                cur.execute(f"DELETE FROM {T_DEV()} WHERE VLAN = ?", (s['VLAN'],))
        cur.execute(f"DELETE FROM {T_SUB()} WHERE Network_Name = ?", (network_id,))
        cur.execute(f"DELETE FROM {T_NET()} WHERE NETWORK_NAME = ?", (network_id,))
        record_audit(conn, 'delete', 'network', network_id, network_id)
    flash(f'Network "{network_id}" and all its subnets/devices deleted.', 'success')
    return redirect(url_for('dashboard'))


# ---------- Level 2: Subnets ----------
# Key: Subnet (smallint). Route param `subnet_id` carries the subnet NUMBER.

@app.route('/networks/<network_id>')
@login_required
def view_network(network_id):
    with get_db() as conn:
        cur = conn.cursor()
        cur.execute(f"SELECT * FROM {T_NET()} WHERE NETWORK_NAME = ?", (network_id,))
        network = _row_to_dict(cur)
        if not network:
            flash('Network not found.', 'error')
            return redirect(url_for('dashboard'))
        cur.execute(f"SELECT * FROM {T_SUB()} WHERE Network_Name = ? ORDER BY Subnet ASC", (network_id,))
        subnets = _rows_to_dicts(cur)
        cur.execute(f"SELECT VLAN, COUNT(*) AS c FROM {T_DEV()} WHERE VLAN IS NOT NULL GROUP BY VLAN")
        counts = {r['VLAN']: r['c'] for r in _rows_to_dicts(cur)}
    for s in subnets:
        s['device_count'] = counts.get(s['VLAN'], 0)
    return render_template('subnets.html', network=network, subnets=subnets,
                           columns=SUBNET_COLUMNS, fields=SUBNET_FIELDS,
                           key=SUBNET_KEY)


@app.route('/networks/<network_id>/subnets/add', methods=['POST'])
@login_required
@role_required('agent', 'admin')
def add_subnet(network_id):
    data = _collect(request.form, SUBNET_FIELDS)
    if not data['Name']:
        flash('Subnet Name is required.', 'error')
        return redirect(url_for('view_network', network_id=network_id))
    try:
        _coerce_ints(data, SUBNET_INT_FIELDS)
    except ValueError as e:
        flash(str(e), 'error')
        return redirect(url_for('view_network', network_id=network_id))
    with get_db() as conn:
        cur = conn.cursor()
        cur.execute(f"SELECT 1 FROM {T_SUB()} WHERE Subnet = ?", (data[SUBNET_KEY],))
        if cur.fetchone():
            flash(f'Subnet #{data[SUBNET_KEY]} already exists.', 'error')
            return redirect(url_for('view_network', network_id=network_id))
        cols = SUBNET_FIELDS + [SUBNET_PARENT]
        placeholders = ', '.join('?' for _ in cols)
        cur.execute(
            f"INSERT INTO {T_SUB()} ({', '.join(cols)}) VALUES ({placeholders})",
            [data[c] for c in SUBNET_FIELDS] + [network_id]
        )
        record_audit(conn, 'create', 'subnet', data[SUBNET_KEY], data['Name'])
    flash(f'Subnet "{data["Name"]}" added.', 'success')
    return redirect(url_for('view_network', network_id=network_id))


@app.route('/subnets/<int:subnet_id>/update', methods=['POST'])
@login_required
@role_required('agent', 'admin')
def update_subnet(subnet_id):
    data = _collect(request.form, SUBNET_FIELDS)
    with get_db() as conn:
        cur = conn.cursor()
        cur.execute(f"SELECT * FROM {T_SUB()} WHERE Subnet = ?", (subnet_id,))
        before = _row_to_dict(cur)
        if not before:
            flash('Subnet not found.', 'error')
            return redirect(url_for('dashboard'))
        network_id = before[SUBNET_PARENT]
        if not data['Name']:
            flash('Subnet Name is required.', 'error')
            return redirect(url_for('view_network', network_id=network_id))
        try:
            _coerce_ints(data, SUBNET_INT_FIELDS)
        except ValueError as e:
            flash(str(e), 'error')
            return redirect(url_for('view_network', network_id=network_id))
        old_vlan = before['VLAN']
        changes = _diff(before, data, SUBNET_FIELDS)
        set_clause = ', '.join(f"{c} = ?" for c in SUBNET_FIELDS)
        cur.execute(
            f"UPDATE {T_SUB()} SET {set_clause} WHERE Subnet = ?",
            [data[c] for c in SUBNET_FIELDS] + [subnet_id]
        )
        # Devices link to a subnet by VLAN
        new_vlan = data['VLAN']
        if new_vlan != old_vlan and old_vlan is not None:
            cur.execute(f"UPDATE {T_DEV()} SET VLAN = ? WHERE VLAN = ?", (new_vlan, old_vlan))
        if changes:
            record_audit(conn, 'update', 'subnet', data[SUBNET_KEY], data['Name'], changes)
    flash('Subnet updated.', 'success')
    return redirect(url_for('view_network', network_id=network_id))


@app.route('/subnets/<int:subnet_id>/delete', methods=['POST'])
@login_required
@role_required('admin')
def delete_subnet(subnet_id):
    with get_db() as conn:
        cur = conn.cursor()
        cur.execute(f"SELECT * FROM {T_SUB()} WHERE Subnet = ?", (subnet_id,))
        row = _row_to_dict(cur)
        if not row:
            flash('Subnet not found.', 'error')
            return redirect(url_for('dashboard'))
        label, network_id = row['Name'], row[SUBNET_PARENT]
        if row['VLAN'] is not None:
            cur.execute(f"DELETE FROM {T_DEV()} WHERE VLAN = ?", (row['VLAN'],))
        cur.execute(f"DELETE FROM {T_SUB()} WHERE Subnet = ?", (subnet_id,))
        record_audit(conn, 'delete', 'subnet', subnet_id, label)
    flash(f'Subnet "{label}" and its devices deleted.', 'success')
    return redirect(url_for('view_network', network_id=network_id))


# ---------- Level 3: Devices ----------
# Key: IP (varchar). Route param `device_id` carries the device IP.

@app.route('/subnets/<int:subnet_id>')
@login_required
def view_subnet(subnet_id):
    with get_db() as conn:
        cur = conn.cursor()
        cur.execute(f"SELECT * FROM {T_SUB()} WHERE Subnet = ?", (subnet_id,))
        subnet = _row_to_dict(cur)
        if not subnet:
            flash('Subnet not found.', 'error')
            return redirect(url_for('dashboard'))
        cur.execute(f"SELECT * FROM {T_NET()} WHERE NETWORK_NAME = ?", (subnet[SUBNET_PARENT],))
        network = _row_to_dict(cur)
        cur.execute(f"SELECT * FROM {T_DEV()} WHERE VLAN = ? ORDER BY IP ASC",
                    (subnet['VLAN'],))
        devices = _rows_to_dicts(cur)
    return render_template('devices.html', network=network, subnet=subnet, devices=devices,
                           columns=DEVICE_COLUMNS, fields=DEVICE_FIELDS,
                           key=DEVICE_KEY)


@app.route('/subnets/<int:subnet_id>/devices/add', methods=['POST'])
@login_required
@role_required('agent', 'admin')
def add_device(subnet_id):
    data = _collect(request.form, DEVICE_FIELDS)
    if not data[DEVICE_KEY]:
        flash('IP Address is required.', 'error')
        return redirect(url_for('view_subnet', subnet_id=subnet_id))
    try:
        _coerce_ints(data, DEVICE_INT_FIELDS)
    except ValueError as e:
        flash(str(e), 'error')
        return redirect(url_for('view_subnet', subnet_id=subnet_id))
    with get_db() as conn:
        cur = conn.cursor()
        cur.execute(f"SELECT * FROM {T_SUB()} WHERE Subnet = ?", (subnet_id,))
        subnet = _row_to_dict(cur)
        if not subnet:
            flash('Subnet not found.', 'error')
            return redirect(url_for('dashboard'))
        cur.execute(f"SELECT 1 FROM {T_DEV()} WHERE IP = ?", (data[DEVICE_KEY],))
        if cur.fetchone():
            flash(f'A device with IP {data[DEVICE_KEY]} already exists.', 'error')
            return redirect(url_for('view_subnet', subnet_id=subnet_id))
        # VLAN is how a device is linked to its subnet. Default it to this
        # subnet's VLAN if the form left it blank; respect an explicit value
        # if the person deliberately typed a different one.
        if data.get('VLAN') is None:
            data['VLAN'] = subnet['VLAN']
        cols = DEVICE_FIELDS
        placeholders = ', '.join('?' for _ in cols)
        cur.execute(
            f"INSERT INTO {T_DEV()} ({', '.join(cols)}) VALUES ({placeholders})",
            [data[c] for c in DEVICE_FIELDS]
        )
        record_audit(conn, 'create', 'device', data[DEVICE_KEY],
                     data['Device'] or data[DEVICE_KEY])
    flash(f'Device "{data["Device"] or data[DEVICE_KEY]}" added.', 'success')
    return redirect(url_for('view_subnet', subnet_id=subnet_id))


def _subnet_number_for_device(conn, device_row):
    """Resolve the Subnet NUMBER (for redirects) from a device's VLAN."""
    if device_row.get('VLAN') is None:
        return None
    cur = conn.cursor()
    cur.execute(f"SELECT Subnet FROM {T_SUB()} WHERE VLAN = ?", (device_row['VLAN'],))
    row = cur.fetchone()
    return row[0] if row else None


@app.route('/devices/<device_id>/update', methods=['POST'])
@login_required
@role_required('agent', 'admin')
def update_device(device_id):
    data = _collect(request.form, DEVICE_FIELDS)
    with get_db() as conn:
        cur = conn.cursor()
        cur.execute(f"SELECT * FROM {T_DEV()} WHERE IP = ?", (device_id,))
        before = _row_to_dict(cur)
        if not before:
            flash('Device not found.', 'error')
            return redirect(url_for('dashboard'))
        subnet_no = _subnet_number_for_device(conn, before)
        if not data[DEVICE_KEY]:
            flash('IP Address is required.', 'error')
            return redirect(url_for('view_subnet', subnet_id=subnet_no) if subnet_no
                            else url_for('dashboard'))
        try:
            _coerce_ints(data, DEVICE_INT_FIELDS)
        except ValueError as e:
            flash(str(e), 'error')
            return redirect(url_for('view_subnet', subnet_id=subnet_no) if subnet_no
                            else url_for('dashboard'))
        changes = _diff(before, data, DEVICE_FIELDS)
        set_clause = ', '.join(f"{c} = ?" for c in DEVICE_FIELDS)
        cur.execute(
            f"UPDATE {T_DEV()} SET {set_clause} WHERE IP = ?",
            [data[c] for c in DEVICE_FIELDS] + [device_id]
        )
        if changes:
            record_audit(conn, 'update', 'device', data[DEVICE_KEY],
                         data['Device'] or data[DEVICE_KEY], changes)
    flash('Device updated.', 'success')
    return redirect(url_for('view_subnet', subnet_id=subnet_no) if subnet_no
                    else url_for('dashboard'))


@app.route('/devices/<device_id>/delete', methods=['POST'])
@login_required
@role_required('admin')
def delete_device(device_id):
    with get_db() as conn:
        cur = conn.cursor()
        cur.execute(f"SELECT * FROM {T_DEV()} WHERE IP = ?", (device_id,))
        row = _row_to_dict(cur)
        if not row:
            flash('Device not found.', 'error')
            return redirect(url_for('dashboard'))
        subnet_no = _subnet_number_for_device(conn, row)
        label = row['Device'] or row['IP']
        cur.execute(f"DELETE FROM {T_DEV()} WHERE IP = ?", (device_id,))
        record_audit(conn, 'delete', 'device', device_id, label)
    flash(f'Device "{label}" deleted.', 'success')
    return redirect(url_for('view_subnet', subnet_id=subnet_no) if subnet_no
                    else url_for('dashboard'))


# ---------- Global search ----------

def _searchable(alias_dot_col, col, int_cols):
    if col in int_cols:
        return f"CAST({alias_dot_col} AS NVARCHAR(32)) LIKE ?"
    return f"{alias_dot_col} LIKE ?"


@app.route('/search')
@login_required
def search():
    q = request.args.get('q', '').strip()
    results = {'networks': [], 'subnets': [], 'devices': []}
    if q:
        # Escape SQL Server LIKE wildcards so a search for "%" or "_" matches
        # literally instead of matching everything. '[' must be escaped first.
        escaped = q.replace('[', '[[]').replace('%', '[%]').replace('_', '[_]')
        like = f'%{escaped}%'
        subnet_ints = set(SUBNET_INT_FIELDS)
        device_ints = set(DEVICE_INT_FIELDS)
        with get_db() as conn:
            cur = conn.cursor()

            net_search = ' OR '.join(f"{c} LIKE ?" for c in NETWORK_FIELDS)
            cur.execute(f"SELECT * FROM {T_NET()} WHERE {net_search} ORDER BY NETWORK_NAME",
                        [like] * len(NETWORK_FIELDS))
            results['networks'] = _rows_to_dicts(cur)

            sub_search = ' OR '.join(_searchable(f"s.{c}", c, subnet_ints) for c in SUBNET_FIELDS)
            cur.execute(
                f"""SELECT s.*, s.Network_Name AS network_name FROM {T_SUB()} s
                    WHERE {sub_search} ORDER BY s.Subnet""",
                [like] * len(SUBNET_FIELDS))
            results['subnets'] = _rows_to_dicts(cur)

            dev_search = ' OR '.join(_searchable(f"d.{c}", c, device_ints) for c in DEVICE_FIELDS)
            cur.execute(
                f"""SELECT d.*, s.Name AS subnet_name, s.Subnet AS subnet_number,
                           s.Network_Name AS network_name
                    FROM {T_DEV()} d
                    LEFT JOIN {T_SUB()} s ON s.VLAN = d.VLAN
                    WHERE {dev_search} ORDER BY d.IP""",
                [like] * len(DEVICE_FIELDS))
            results['devices'] = _rows_to_dicts(cur)

    total = len(results['networks']) + len(results['subnets']) + len(results['devices'])
    return render_template('search.html', q=q, results=results, total=total,
                           network_columns=NETWORK_COLUMNS,
                           subnet_columns=SUBNET_COLUMNS,
                           device_columns=DEVICE_COLUMNS)


# ---------- Admin ----------

@app.route('/admin/users')
@login_required
@role_required('admin')
def admin_users():
    with get_db() as conn:
        cur = conn.cursor()
        cur.execute(
            """SELECT id, username, email, display_name, role, auth_source,
                      is_active, created_at, last_login_at
               FROM users ORDER BY last_login_at DESC, created_at DESC"""
        )
        users = _rows_to_dicts(cur)
    return render_template('admin_users.html', users=users)


@app.route('/admin/users/<int:user_id>/role', methods=['POST'])
@login_required
@role_required('admin')
def change_role(user_id):
    new_role = request.form.get('role')
    if new_role not in ('user', 'agent', 'admin'):
        flash('Invalid role.', 'error')
        return redirect(url_for('admin_users'))
    if user_id == current_user()['id']:
        flash("You can't change your own role.", 'error')
        return redirect(url_for('admin_users'))
    with get_db() as conn:
        cur = conn.cursor()
        cur.execute("SELECT username, role FROM users WHERE id = ?", (user_id,))
        row = cur.fetchone()
        old_role = row[1] if row else None
        target = row[0] if row else f'#{user_id}'
        cur.execute("UPDATE users SET role = ? WHERE id = ?", (new_role, user_id))
        record_audit(conn, 'update', 'user', user_id, target, {'role': [old_role, new_role]})
    flash('Role updated.', 'success')
    return redirect(url_for('admin_users'))


@app.route('/admin/users/<int:user_id>/toggle-active', methods=['POST'])
@login_required
@role_required('admin')
def toggle_active(user_id):
    if user_id == current_user()['id']:
        flash("You can't deactivate your own account.", 'error')
        return redirect(url_for('admin_users'))
    with get_db() as conn:
        cur = conn.cursor()
        cur.execute("SELECT username, is_active FROM users WHERE id = ?", (user_id,))
        row = cur.fetchone()
        if row:
            new_active = 0 if row[1] else 1
            cur.execute("UPDATE users SET is_active = ? WHERE id = ?", (new_active, user_id))
            record_audit(conn, 'update', 'user', user_id, row[0],
                         {'is_active': [str(bool(row[1])), str(bool(new_active))]})
    flash('User status updated.', 'success')
    return redirect(url_for('admin_users'))


@app.route('/admin/change-password', methods=['GET', 'POST'])
@login_required
def change_password():
    u = current_user()
    if u['auth_source'] != 'local':
        flash('AD users must change their password in Active Directory, not in this app.', 'error')
        return redirect(url_for('dashboard'))

    if request.method == 'POST':
        current = request.form.get('current_password', '')
        new = request.form.get('new_password', '')
        confirm = request.form.get('confirm_password', '')

        ok, _ = verify_password(current, u['password_hash'])
        if not ok:
            flash('Current password is incorrect.', 'error')
        elif len(new) < 8:
            flash('New password must be at least 8 characters.', 'error')
        elif new != confirm:
            flash('New passwords do not match.', 'error')
        else:
            with get_db() as conn:
                conn.cursor().execute("UPDATE users SET password_hash = ? WHERE id = ?",
                                      (hash_password(new), u['id']))
            flash('Password changed successfully.', 'success')
            return redirect(url_for('dashboard'))

    return render_template('change_password.html')


# ---------- Export (devices, the leaf records) ----------

EXPORT_COLUMNS = [
    ('network_name', 'Network'), ('subnet_name', 'Subnet'), ('subnet_number', 'Subnet #'),
    ('IP', 'IP Address'), ('Device', 'Device'), ('Description', 'Description'),
    ('Location', 'Location'), ('VLAN', 'VLAN'),
]


def _safe_cell(val):
    """
    Neutralize spreadsheet formula injection: a user-entered value starting with
    = + - @ (or tab/CR) executes as a formula when the export opens in Excel.
    Prefixing a single quote makes Excel treat it as literal text.
    """
    if isinstance(val, str) and val and val[0] in ('=', '+', '-', '@', '\t', '\r'):
        return "'" + val
    return val


def _fetch_devices_for_export():
    with get_db() as conn:
        cur = conn.cursor()
        cur.execute(f"""
            SELECT d.*, s.Name AS subnet_name, s.Subnet AS subnet_number,
                   s.Network_Name AS network_name
            FROM {T_DEV()} d
            LEFT JOIN {T_SUB()} s ON s.VLAN = d.VLAN
            ORDER BY s.Network_Name, s.Subnet, d.IP
        """)
        return _rows_to_dicts(cur)


@app.route('/export/csv')
@login_required
def export_csv():
    rows = _fetch_devices_for_export()
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow([label for _, label in EXPORT_COLUMNS])
    for a in rows:
        writer.writerow([_safe_cell(a.get(key, '')) for key, _ in EXPORT_COLUMNS])
    stamp = utcnow().strftime('%Y%m%d-%H%M')
    return Response(buf.getvalue(), mimetype='text/csv',
                    headers={'Content-Disposition': f'attachment; filename=network-inventory-{stamp}.csv'})


@app.route('/export/xlsx')
@login_required
def export_xlsx():
    try:
        from openpyxl import Workbook
        from openpyxl.styles import Font, PatternFill, Alignment
    except ImportError:
        flash('Excel export requires the openpyxl package. Run: pip install openpyxl', 'error')
        return redirect(url_for('dashboard'))

    rows = _fetch_devices_for_export()
    wb = Workbook()
    ws = wb.active
    ws.title = 'Network Inventory'
    header_fill = PatternFill('solid', fgColor='000000')
    header_font = Font(bold=True, color='FFCD00')
    for col_idx, (_, label) in enumerate(EXPORT_COLUMNS, start=1):
        cell = ws.cell(row=1, column=col_idx, value=label)
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = Alignment(horizontal='left')
    for row_idx, a in enumerate(rows, start=2):
        for col_idx, (key, _) in enumerate(EXPORT_COLUMNS, start=1):
            val = a.get(key, '')
            if isinstance(val, datetime):
                val = val.strftime('%Y-%m-%d %H:%M')
            # openpyxl also interprets strings starting with '=' as formulas
            ws.cell(row=row_idx, column=col_idx, value=_safe_cell(val))
    for col_idx, (key, label) in enumerate(EXPORT_COLUMNS, start=1):
        width = max(len(label) + 2, 14)
        if key in ('Description', 'Location', 'Device'):
            width = 28
        ws.column_dimensions[ws.cell(row=1, column=col_idx).column_letter].width = width
    ws.freeze_panes = 'A2'
    out = io.BytesIO()
    wb.save(out)
    out.seek(0)
    stamp = utcnow().strftime('%Y%m%d-%H%M')
    return Response(out.getvalue(),
                    mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
                    headers={'Content-Disposition': f'attachment; filename=network-inventory-{stamp}.xlsx'})


# ---------- Audit log ----------

@app.route('/admin/audit')
@login_required
@role_required('admin')
def audit_log():
    action_filter = request.args.get('action', '')
    entity_filter = request.args.get('entity', '')

    query = "SELECT TOP 500 * FROM audit_log WHERE 1=1"
    params = []
    if action_filter in ('create', 'update', 'delete'):
        query += " AND action = ?"
        params.append(action_filter)
    if entity_filter in ('network', 'subnet', 'device', 'user'):
        query += " AND entity_type = ?"
        params.append(entity_filter)
    query += " ORDER BY occurred_at DESC"

    with get_db() as conn:
        cur = conn.cursor()
        cur.execute(query, params)
        rows = _rows_to_dicts(cur)
    for r in rows:
        r['parsed_changes'] = json.loads(r['changes']) if r.get('changes') else None
    return render_template('audit_log.html', entries=rows,
                           action_filter=action_filter, entity_filter=entity_filter)


# ---------- API ----------

@app.route('/api/networks')
@login_required
def api_networks():
    with get_db() as conn:
        cur = conn.cursor()
        cur.execute(f"SELECT * FROM {T_NET()} ORDER BY NETWORK_NAME")
        rows = _rows_to_dicts(cur)
    return jsonify(rows)


# ---------- Filters ----------

@app.template_filter('humantime')
def humantime(dt):
    if not dt:
        return '—'
    if isinstance(dt, str):
        try:
            dt = datetime.fromisoformat(dt)
        except (ValueError, TypeError):
            return dt
    delta = utcnow() - dt
    s = delta.total_seconds()
    if s < 60: return 'just now'
    if s < 3600: return f'{int(s // 60)}m ago'
    if s < 86400: return f'{int(s // 3600)}h ago'
    if s < 604800: return f'{int(s // 86400)}d ago'
    return dt.strftime('%b %d, %Y')


if __name__ == '__main__':
    init_db()
    print("\n" + "=" * 60)
    print("  Utilities Network Web Interface (dev) at http://localhost:5000")
    print(f"  DB: {app.config['DB_SERVER']}/{app.config['DB_DATABASE']}")
    print(f"  Tables: {app.config['TABLE_NETWORKS']} / {app.config['TABLE_SUBNETS']} / {app.config['TABLE_DEVICES']}")
    print(f"  AD enabled: {app.config['AD_ENABLED']}")
    print("=" * 60 + "\n")
    app.run(host='127.0.0.1', port=5000, debug=True)
