import hashlib
import hmac
import json
import os
import secrets
import tempfile
from contextlib import closing
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

import mysql.connector
from fastapi import HTTPException

USERS_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS users (
    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
    username VARCHAR(60) NOT NULL,
    email VARCHAR(120) NOT NULL,
    password_hash VARCHAR(255) NOT NULL,
    role ENUM('admin', 'operator', 'viewer') NOT NULL DEFAULT 'operator',
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE KEY uq_users_username (username),
    UNIQUE KEY uq_users_email (email)
)
""".strip()

SITES_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS monitoring_sites (
    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
    site_name VARCHAR(100) NOT NULL,
    city VARCHAR(80) NOT NULL,
    latitude DECIMAL(9, 6) NULL,
    longitude DECIMAL(9, 6) NULL,
    created_by BIGINT UNSIGNED NULL,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT fk_sites_user FOREIGN KEY (created_by) REFERENCES users(id) ON DELETE SET NULL
)
""".strip()

ASSESSMENTS_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS assessments (
    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
    reading_time DATETIME NOT NULL,
    pollutant VARCHAR(16) NOT NULL DEFAULT 'CO',
    predicted_value DOUBLE NULL,
    review_status ENUM('Pending', 'Verified', 'Flagged') NOT NULL DEFAULT 'Pending',
    reviewer_note VARCHAR(240) NULL,
    user_id BIGINT UNSIGNED NULL,
    site_id BIGINT UNSIGNED NULL,
    reviewed_by BIGINT UNSIGNED NULL,
    result_json JSON NOT NULL,
    readings_json JSON NOT NULL,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    INDEX idx_reading_time (reading_time),
    INDEX idx_pollutant_time (pollutant, reading_time),
    CONSTRAINT fk_assessments_user FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE SET NULL,
    CONSTRAINT fk_assessments_site FOREIGN KEY (site_id) REFERENCES monitoring_sites(id) ON DELETE SET NULL,
    CONSTRAINT fk_assessments_reviewer FOREIGN KEY (reviewed_by) REFERENCES users(id) ON DELETE SET NULL
)
""".strip()

FIELD_NOTES_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS field_notes (
    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
    monitoring_area VARCHAR(80) NOT NULL,
    planned_action VARCHAR(180) NOT NULL,
    status ENUM('Pending', 'Verified', 'Closed') NOT NULL DEFAULT 'Pending',
    details VARCHAR(240) NULL,
    user_id BIGINT UNSIGNED NULL,
    site_id BIGINT UNSIGNED NULL,
    assessment_id BIGINT UNSIGNED NULL,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    CONSTRAINT fk_notes_user FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE SET NULL,
    CONSTRAINT fk_notes_site FOREIGN KEY (site_id) REFERENCES monitoring_sites(id) ON DELETE SET NULL,
    CONSTRAINT fk_notes_assessment FOREIGN KEY (assessment_id) REFERENCES assessments(id) ON DELETE SET NULL
)
""".strip()

_ASSESSMENTS_EXTRA_COLUMNS = [
    ('pollutant', "VARCHAR(16) NOT NULL DEFAULT 'CO'"),
    ('predicted_value', 'DOUBLE NULL'),
    ('review_status', "ENUM('Pending', 'Verified', 'Flagged') NOT NULL DEFAULT 'Pending'"),
    ('reviewer_note', 'VARCHAR(240) NULL'),
    ('user_id', 'BIGINT UNSIGNED NULL'),
    ('site_id', 'BIGINT UNSIGNED NULL'),
    ('reviewed_by', 'BIGINT UNSIGNED NULL'),
]

_ASSESSMENTS_FOREIGN_KEYS = [
    ('fk_assessments_user', 'user_id', 'users(id)'),
    ('fk_assessments_site', 'site_id', 'monitoring_sites(id)'),
    ('fk_assessments_reviewer', 'reviewed_by', 'users(id)'),
]

_SCHEMA_RETRY_ERRNOS = {1054, 1146}
_TRUTHY = {'1', 'true', 'yes', 'on'}
_FALSY = {'0', 'false', 'no', 'off'}
_schema_ready_key = None


def hash_password(password: str) -> str:
    salt = secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac('sha256', password.encode('utf-8'), salt.encode('utf-8'), 120_000).hex()
    return f'pbkdf2_sha256${salt}${digest}'


def verify_password(password: str, stored_hash: str) -> bool:
    try:
        scheme, salt, expected = stored_hash.split('$', 2)
    except ValueError:
        return False
    if scheme != 'pbkdf2_sha256':
        return False
    digest = hashlib.pbkdf2_hmac('sha256', password.encode('utf-8'), salt.encode('utf-8'), 120_000).hex()
    return hmac.compare_digest(digest, expected)


def _parse_bool(value, default):
    if value is None:
        return default
    lowered = value.strip().lower()
    if lowered in _TRUTHY:
        return True
    if lowered in _FALSY:
        return False
    return default


def _resolve_ssl_ca_from_pem(pem_text):
    normalized = pem_text.replace('\\n', '\n').strip()
    if not normalized:
        return None
    digest = hashlib.sha256(normalized.encode('utf-8')).hexdigest()[:16]
    ca_path = Path(tempfile.gettempdir()) / f'atmos_mysql_ca_{digest}.pem'
    if not ca_path.is_file() or ca_path.read_text(encoding='utf-8') != normalized + '\n':
        ca_path.write_text(normalized + '\n', encoding='utf-8')
    return str(ca_path)


def _connection_url():
    for key in ('MYSQL_URL', 'DATABASE_URL'):
        value = os.getenv(key, '').strip()
        if value:
            return value
    return None


def is_mysql_configured():
    """Return True when MySQL connection credentials appear to be configured."""
    if _connection_url():
        return True
    return bool(os.getenv('MYSQL_USER') and os.getenv('MYSQL_PASSWORD'))


def _build_connect_kwargs(timeout=5):
    url = _connection_url()
    query = {}
    if url:
        parsed = urlparse(url)
        if not parsed.scheme.startswith('mysql'):
            raise ValueError('Database URL must use the mysql:// scheme.')
        database = unquote(parsed.path.lstrip('/')) or os.getenv('MYSQL_DATABASE', 'atmos')
        if not parsed.hostname or not parsed.username or parsed.password is None:
            raise ValueError('MySQL connection URL is missing host, username, or password.')
        query = {k.lower(): v[-1] for k, v in parse_qs(parsed.query).items() if v}
        kwargs = {
            'host': parsed.hostname,
            'port': parsed.port or int(os.getenv('MYSQL_PORT', '3306')),
            'user': unquote(parsed.username),
            'password': unquote(parsed.password),
            'database': database,
            'connection_timeout': timeout,
        }
    else:
        kwargs = {
            'host': os.getenv('MYSQL_HOST', '127.0.0.1'),
            'port': int(os.getenv('MYSQL_PORT', '3306')),
            'user': os.environ['MYSQL_USER'],
            'password': os.environ['MYSQL_PASSWORD'],
            'database': os.getenv('MYSQL_DATABASE') or os.getenv('MYSQL_DB') or 'atmos',
            'connection_timeout': timeout,
        }

    ssl_disabled = _parse_bool(os.getenv('MYSQL_SSL_DISABLED'), False)
    if ssl_disabled or query.get('ssl-mode', '').upper() == 'DISABLED':
        kwargs['ssl_disabled'] = True
        return kwargs

    ssl_ca = os.getenv('MYSQL_SSL_CA') or query.get('ssl_ca') or query.get('sslca')
    ssl_ca_pem = os.getenv('MYSQL_SSL_CA_PEM')
    if ssl_ca and '-----BEGIN ' in ssl_ca:
        ssl_ca = _resolve_ssl_ca_from_pem(ssl_ca)
    elif not ssl_ca and ssl_ca_pem:
        ssl_ca = _resolve_ssl_ca_from_pem(ssl_ca_pem)

    if ssl_ca:
        verify = _parse_bool(os.getenv('MYSQL_SSL_VERIFY'), True)
        kwargs.update({
            'ssl_ca': ssl_ca,
            'ssl_verify_cert': verify,
            'ssl_verify_identity': verify,
        })
    return kwargs


def _connect(timeout=5):
    return mysql.connector.connect(**_build_connect_kwargs(timeout=timeout))


def _ensure_normalized_schema(conn, cursor):
    """Create all normalized tables, migrate missing assessment columns/FKs, and seed starter rows."""
    cursor.execute(USERS_TABLE_SQL)
    cursor.execute(SITES_TABLE_SQL)
    cursor.execute(ASSESSMENTS_TABLE_SQL)

    cursor.execute('SHOW COLUMNS FROM assessments')
    existing_cols = {row[0].lower() for row in cursor.fetchall()}
    for col_name, col_def in _ASSESSMENTS_EXTRA_COLUMNS:
        if col_name not in existing_cols:
            cursor.execute(f'ALTER TABLE assessments ADD COLUMN {col_name} {col_def}')

    cursor.execute(
        "SELECT CONSTRAINT_NAME FROM information_schema.TABLE_CONSTRAINTS "
        "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'assessments' AND CONSTRAINT_TYPE = 'FOREIGN KEY'"
    )
    existing_fks = {row[0] for row in cursor.fetchall()}
    for fk_name, col_name, target in _ASSESSMENTS_FOREIGN_KEYS:
        if fk_name not in existing_fks:
            try:
                cursor.execute(
                    f'ALTER TABLE assessments ADD CONSTRAINT {fk_name} '
                    f'FOREIGN KEY ({col_name}) REFERENCES {target} ON DELETE SET NULL'
                )
            except mysql.connector.Error:
                pass

    cursor.execute(FIELD_NOTES_TABLE_SQL)

    cursor.execute('SELECT COUNT(*) FROM users')
    if cursor.fetchone()[0] == 0:
        demo_users = [
            ('NGO Admin', 'admin@atmos.org', hash_password('AtmosAdmin#2026'), 'admin'),
            ('Field Officer', 'officer@atmos.org', hash_password('AtmosOfficer#2026'), 'operator'),
            ('Community Viewer', 'viewer@atmos.org', hash_password('AtmosViewer#2026'), 'viewer'),
        ]
        cursor.executemany(
            'INSERT IGNORE INTO users (username, email, password_hash, role) VALUES (%s, %s, %s, %s)',
            demo_users,
        )

    cursor.execute('SELECT COUNT(*) FROM monitoring_sites')
    if cursor.fetchone()[0] == 0:
        cursor.execute('SELECT id FROM users ORDER BY id ASC LIMIT 1')
        owner = cursor.fetchone()
        owner_id = owner[0] if owner else None
        cursor.executemany(
            'INSERT INTO monitoring_sites (site_name, city, latitude, longitude, created_by) VALUES (%s, %s, %s, %s, %s)',
            [
                ('Hyderabad Central Station', 'Hyderabad', 17.385044, 78.486671, owner_id),
                ('Patancheru Industrial Gate', 'Hyderabad', 17.532600, 78.264200, owner_id),
                ('School Zone Junction', 'Secunderabad', 17.439930, 78.498274, owner_id),
            ],
        )

    conn.commit()


def run_with_schema(operation):
    """Open a MySQL connection, ensure normalized schema once, and execute operation(conn, cursor)."""
    global _schema_ready_key
    kwargs = _build_connect_kwargs()
    cache_key = (kwargs.get('host'), kwargs.get('port'), kwargs.get('database'))
    with closing(mysql.connector.connect(**kwargs)) as conn, closing(conn.cursor()) as cursor:
        if _schema_ready_key != cache_key:
            try:
                _ensure_normalized_schema(conn, cursor)
                _schema_ready_key = cache_key
            except mysql.connector.Error:
                pass
        try:
            return operation(conn, cursor)
        except mysql.connector.errors.ProgrammingError as exc:
            if exc.errno not in _SCHEMA_RETRY_ERRNOS:
                raise
            _ensure_normalized_schema(conn, cursor)
            _schema_ready_key = cache_key
            return operation(conn, cursor)


def ping_mysql():
    """Check MySQL connectivity for health reporting without failing app startup."""
    global _schema_ready_key
    if not is_mysql_configured():
        return {'configured': False, 'ready': False, 'error': 'MySQL environment variables are not set.'}
    try:
        kwargs = _build_connect_kwargs(timeout=3)
        cache_key = (kwargs.get('host'), kwargs.get('port'), kwargs.get('database'))
        with closing(mysql.connector.connect(**kwargs)) as conn, closing(conn.cursor()) as cursor:
            cursor.execute('SELECT 1')
            cursor.fetchall()
            if _schema_ready_key != cache_key:
                try:
                    _ensure_normalized_schema(conn, cursor)
                    _schema_ready_key = cache_key
                except mysql.connector.Error:
                    pass
        return {'configured': True, 'ready': True, 'error': None}
    except (mysql.connector.Error, KeyError, ValueError, OSError) as exc:
        return {'configured': True, 'ready': False, 'error': str(exc)}


def save_assessment(result, readings, user_id=None, site_id=None):
    def _insert(conn, cursor):
        cursor.execute(
            'INSERT INTO assessments '
            '(reading_time, pollutant, predicted_value, review_status, user_id, site_id, result_json, readings_json) '
            'VALUES (STR_TO_DATE(%s, %s), %s, %s, %s, %s, %s, %s, %s)',
            (
                result['timestamp'],
                '%d-%m-%Y %H:%i',
                result.get('pollutant', 'CO'),
                result.get('value'),
                'Pending',
                user_id,
                site_id,
                json.dumps(result),
                json.dumps(readings),
            ),
        )
        assessment_id = cursor.lastrowid
        conn.commit()
        return assessment_id

    try:
        return run_with_schema(_insert)
    except (mysql.connector.Error, KeyError, ValueError) as exc:
        raise HTTPException(503, 'Could not save assessment to MySQL. Check database configuration.') from exc


def read_co_estimates(start, end, pollutant='CO'):
    def _select(_conn, cursor):
        cursor.execute(
            "SELECT reading_time, JSON_UNQUOTE(JSON_EXTRACT(result_json, '$.value')) "
            "FROM assessments WHERE reading_time >= %s AND reading_time < %s AND "
            "COALESCE(JSON_UNQUOTE(JSON_EXTRACT(result_json, '$.pollutant')), 'CO') = %s ORDER BY reading_time, id",
            (start, end, pollutant),
        )
        return cursor.fetchall()

    try:
        return run_with_schema(_select)
    except (mysql.connector.Error, KeyError, ValueError) as exc:
        raise HTTPException(503, 'Could not read saved estimates. Check MySQL and SELECT permission.') from exc
