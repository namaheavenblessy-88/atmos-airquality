import hashlib
import json
import os
import tempfile
from contextlib import closing
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

import mysql.connector
from fastapi import HTTPException

ASSESSMENTS_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS assessments (
    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
    reading_time DATETIME NOT NULL,
    result_json JSON NOT NULL,
    readings_json JSON NOT NULL,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    INDEX idx_reading_time (reading_time)
)
""".strip()

_ER_NO_SUCH_TABLE = 1146
_TRUTHY = {'1', 'true', 'yes', 'on'}
_FALSY = {'0', 'false', 'no', 'off'}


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


def run_with_schema(operation):
    """Open a MySQL connection, run operation(conn, cursor), and create the table on demand if missing."""
    with closing(_connect()) as conn, closing(conn.cursor()) as cursor:
        try:
            return operation(conn, cursor)
        except mysql.connector.errors.ProgrammingError as exc:
            if exc.errno != _ER_NO_SUCH_TABLE:
                raise
            cursor.execute(ASSESSMENTS_TABLE_SQL)
            conn.commit()
            return operation(conn, cursor)


def ping_mysql():
    """Check MySQL connectivity for health reporting without failing app startup."""
    if not is_mysql_configured():
        return {'configured': False, 'ready': False, 'error': 'MySQL environment variables are not set.'}
    try:
        with closing(_connect(timeout=3)) as conn, closing(conn.cursor()) as cursor:
            cursor.execute('SELECT 1')
            cursor.fetchall()
            cursor.execute("SHOW TABLES LIKE 'assessments'")
            if not cursor.fetchall():
                try:
                    cursor.execute(ASSESSMENTS_TABLE_SQL)
                    conn.commit()
                except mysql.connector.Error:
                    pass
        return {'configured': True, 'ready': True, 'error': None}
    except (mysql.connector.Error, KeyError, ValueError, OSError) as exc:
        return {'configured': True, 'ready': False, 'error': str(exc)}


def save_assessment(result, readings):
    def _insert(conn, cursor):
        cursor.execute(
            'INSERT INTO assessments (reading_time, result_json, readings_json) VALUES (STR_TO_DATE(%s, %s), %s, %s)',
            (result['timestamp'], '%d-%m-%Y %H:%i', json.dumps(result), json.dumps(readings)),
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
