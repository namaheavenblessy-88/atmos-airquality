import base64
import hashlib
import hmac
import json
import os
import secrets
import time
from typing import Literal

import mysql.connector
from fastapi import APIRouter, HTTPException, Query, Request, Response
from pydantic import BaseModel, Field

from atmos_mysql import hash_password, run_with_schema, verify_password

router = APIRouter()

COOKIE_NAME = 'atmos_session'
TOKEN_TTL_SECONDS = 60 * 60 * 24 * 7
_RUNTIME_SECRET = secrets.token_hex(32)

Role = Literal['admin', 'operator', 'viewer']
ReviewStatus = Literal['Pending', 'Verified', 'Flagged']
NoteStatus = Literal['Pending', 'Verified', 'Closed']


class RegisterRequest(BaseModel):
    username: str = Field(..., min_length=2, max_length=60)
    email: str = Field(..., min_length=5, max_length=120)
    password: str = Field(..., min_length=6, max_length=128)
    role: Role = 'operator'


class LoginRequest(BaseModel):
    identifier: str = Field(..., min_length=2, max_length=120)
    password: str = Field(..., min_length=1, max_length=128)


class SiteCreateRequest(BaseModel):
    site_name: str = Field(..., min_length=2, max_length=100)
    city: str = Field(..., min_length=2, max_length=80)
    latitude: float | None = Field(None, ge=-90, le=90)
    longitude: float | None = Field(None, ge=-180, le=180)


class FieldNoteCreateRequest(BaseModel):
    monitoring_area: str = Field(..., min_length=2, max_length=80)
    planned_action: str = Field(..., min_length=2, max_length=180)
    status: NoteStatus = 'Pending'
    details: str | None = Field(None, max_length=240)
    site_id: int | None = Field(None, gt=0)
    assessment_id: int | None = Field(None, gt=0)


class FieldNoteUpdateRequest(BaseModel):
    status: NoteStatus | None = None
    details: str | None = Field(None, max_length=240)
    planned_action: str | None = Field(None, min_length=2, max_length=180)


def _signing_key() -> bytes:
    secret = os.getenv('ATMOS_AUTH_SECRET') or os.getenv('MYSQL_PASSWORD') or _RUNTIME_SECRET
    return hashlib.sha256(f'atmos-auth:{secret}'.encode('utf-8')).digest()


def create_session_token(user: dict) -> str:
    payload = {
        'id': user['id'],
        'username': user['username'],
        'email': user['email'],
        'role': user['role'],
        'exp': int(time.time()) + TOKEN_TTL_SECONDS,
    }
    raw = base64.urlsafe_b64encode(json.dumps(payload, separators=(',', ':')).encode('utf-8')).decode('ascii')
    sig = hmac.new(_signing_key(), raw.encode('ascii'), hashlib.sha256).hexdigest()
    return f'{raw}.{sig}'


def decode_session_token(token: str | None) -> dict | None:
    if not token or '.' not in token:
        return None
    raw, sig = token.rsplit('.', 1)
    expected = hmac.new(_signing_key(), raw.encode('ascii'), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(sig, expected):
        return None
    try:
        padded = raw + '=' * (-len(raw) % 4)
        payload = json.loads(base64.urlsafe_b64decode(padded).decode('utf-8'))
        if int(payload.get('exp', 0)) < int(time.time()):
            return None
        return {
            'id': int(payload['id']),
            'username': str(payload['username']),
            'email': str(payload['email']),
            'role': str(payload['role']),
        }
    except (ValueError, KeyError, TypeError):
        return None


def get_optional_user(request: Request) -> dict | None:
    auth_header = request.headers.get('Authorization', '')
    token = None
    if auth_header.lower().startswith('bearer '):
        token = auth_header[7:].strip()
    if not token:
        token = request.cookies.get(COOKIE_NAME)
    return decode_session_token(token)


def require_roles(request: Request, *allowed_roles: str) -> dict:
    user = get_optional_user(request)
    if not user:
        raise HTTPException(401, 'Sign in required for this action.')
    if allowed_roles and user['role'] not in allowed_roles:
        raise HTTPException(403, f"Role '{user['role']}' is not authorized. Required: {', '.join(allowed_roles)}.")
    return user


def _set_auth_cookie(response: Response, token: str):
    response.set_cookie(
        key=COOKIE_NAME,
        value=token,
        max_age=TOKEN_TTL_SECONDS,
        httponly=True,
        samesite='lax',
        path='/',
    )


@router.get('/api/auth/me')
def auth_me(request: Request):
    return {'user': get_optional_user(request)}


@router.post('/api/auth/register')
def auth_register(payload: RegisterRequest, response: Response):
    username = payload.username.strip()
    email = payload.email.strip().lower()
    if '@' not in email:
        raise HTTPException(422, 'Enter a valid email address.')
    pw_hash = hash_password(payload.password)

    def _create(conn, cursor):
        cursor.execute(
            'INSERT INTO users (username, email, password_hash, role) VALUES (%s, %s, %s, %s)',
            (username, email, pw_hash, payload.role),
        )
        user_id = cursor.lastrowid
        conn.commit()
        return {'id': user_id, 'username': username, 'email': email, 'role': payload.role}

    try:
        user = run_with_schema(_create)
    except mysql.connector.IntegrityError as exc:
        raise HTTPException(409, 'Username or email is already registered.') from exc
    except (mysql.connector.Error, KeyError, ValueError) as exc:
        raise HTTPException(503, 'Could not register user in MySQL.') from exc

    token = create_session_token(user)
    _set_auth_cookie(response, token)
    return {'user': user, 'token': token}


@router.post('/api/auth/login')
def auth_login(payload: LoginRequest, response: Response):
    ident = payload.identifier.strip()

    def _lookup(_conn, cursor):
        cursor.execute(
            'SELECT id, username, email, password_hash, role FROM users '
            'WHERE LOWER(email) = LOWER(%s) OR LOWER(username) = LOWER(%s) LIMIT 1',
            (ident, ident),
        )
        return cursor.fetchone()

    try:
        row = run_with_schema(_lookup)
    except (mysql.connector.Error, KeyError, ValueError) as exc:
        raise HTTPException(503, 'Could not verify credentials against MySQL.') from exc

    if not row or not verify_password(payload.password, row[3]):
        raise HTTPException(401, 'Invalid email/username or password.')

    user = {'id': int(row[0]), 'username': row[1], 'email': row[2], 'role': row[4]}
    token = create_session_token(user)
    _set_auth_cookie(response, token)
    return {'user': user, 'token': token}


@router.post('/api/auth/logout')
def auth_logout(response: Response):
    response.delete_cookie(COOKIE_NAME, path='/')
    return {'ok': True}


@router.get('/api/sites')
def list_sites():
    def _select(_conn, cursor):
        cursor.execute(
            'SELECT s.id, s.site_name, s.city, s.latitude, s.longitude, s.created_at, u.username '
            'FROM monitoring_sites s LEFT JOIN users u ON s.created_by = u.id ORDER BY s.id ASC'
        )
        return cursor.fetchall()

    try:
        rows = run_with_schema(_select)
    except (mysql.connector.Error, KeyError, ValueError) as exc:
        raise HTTPException(503, 'Could not read monitoring sites from MySQL.') from exc

    return {
        'items': [
            {
                'id': r[0],
                'site_name': r[1],
                'city': r[2],
                'latitude': float(r[3]) if r[3] is not None else None,
                'longitude': float(r[4]) if r[4] is not None else None,
                'created_at': r[5].isoformat(sep=' ') if r[5] else None,
                'created_by': r[6],
            }
            for r in rows
        ]
    }


@router.post('/api/sites')
def create_site(payload: SiteCreateRequest, request: Request):
    user = require_roles(request, 'admin', 'operator')

    def _insert(conn, cursor):
        cursor.execute(
            'INSERT INTO monitoring_sites (site_name, city, latitude, longitude, created_by) VALUES (%s, %s, %s, %s, %s)',
            (payload.site_name.strip(), payload.city.strip(), payload.latitude, payload.longitude, user['id']),
        )
        site_id = cursor.lastrowid
        conn.commit()
        return {
            'id': site_id,
            'site_name': payload.site_name.strip(),
            'city': payload.city.strip(),
            'latitude': payload.latitude,
            'longitude': payload.longitude,
            'created_by': user['username'],
        }

    try:
        return run_with_schema(_insert)
    except (mysql.connector.Error, KeyError, ValueError) as exc:
        raise HTTPException(503, 'Could not save monitoring site to MySQL.') from exc


@router.delete('/api/sites/{site_id}')
def delete_site(site_id: int, request: Request):
    require_roles(request, 'admin')

    def _delete(conn, cursor):
        cursor.execute('DELETE FROM monitoring_sites WHERE id = %s', (site_id,))
        deleted = cursor.rowcount
        conn.commit()
        return deleted

    try:
        deleted = run_with_schema(_delete)
    except (mysql.connector.Error, KeyError, ValueError) as exc:
        raise HTTPException(503, 'Could not delete monitoring site from MySQL.') from exc
    if not deleted:
        raise HTTPException(404, 'Monitoring site not found.')
    return {'deleted': True, 'id': site_id}


@router.get('/api/field-notes')
def list_field_notes(status: NoteStatus | None = None):
    where = ' WHERE n.status = %s' if status else ''
    args = (status,) if status else ()

    def _select(_conn, cursor):
        cursor.execute(
            'SELECT n.id, n.monitoring_area, n.planned_action, n.status, n.details, '
            'n.user_id, u.username, s.site_name, n.assessment_id, n.created_at, n.updated_at '
            'FROM field_notes n '
            'LEFT JOIN users u ON n.user_id = u.id '
            'LEFT JOIN monitoring_sites s ON n.site_id = s.id'
            + where
            + ' ORDER BY n.id DESC LIMIT 100',
            args,
        )
        return cursor.fetchall()

    try:
        rows = run_with_schema(_select)
    except (mysql.connector.Error, KeyError, ValueError) as exc:
        raise HTTPException(503, 'Could not load field notes from MySQL.') from exc

    return {
        'items': [
            {
                'id': r[0],
                'monitoring_area': r[1],
                'planned_action': r[2],
                'status': r[3],
                'details': r[4],
                'user_id': r[5],
                'author': r[6],
                'site_name': r[7],
                'assessment_id': r[8],
                'created_at': r[9].isoformat(sep=' ') if r[9] else None,
                'updated_at': r[10].isoformat(sep=' ') if r[10] else None,
            }
            for r in rows
        ]
    }


@router.post('/api/field-notes')
def create_field_note(payload: FieldNoteCreateRequest, request: Request):
    user = require_roles(request, 'admin', 'operator')
    area = payload.monitoring_area.strip()
    action = payload.planned_action.strip()
    details = payload.details.strip() if payload.details else None

    def _insert(conn, cursor):
        cursor.execute(
            'INSERT INTO field_notes (monitoring_area, planned_action, status, details, user_id, site_id, assessment_id) '
            'VALUES (%s, %s, %s, %s, %s, %s, %s)',
            (area, action, payload.status, details, user['id'], payload.site_id, payload.assessment_id),
        )
        note_id = cursor.lastrowid
        conn.commit()
        return note_id

    try:
        note_id = run_with_schema(_insert)
    except mysql.connector.IntegrityError as exc:
        raise HTTPException(422, 'Referenced monitoring site or assessment does not exist.') from exc
    except (mysql.connector.Error, KeyError, ValueError) as exc:
        raise HTTPException(503, 'Could not save field note to MySQL.') from exc

    return {
        'id': note_id,
        'monitoring_area': area,
        'planned_action': action,
        'status': payload.status,
        'details': details,
        'author': user['username'],
    }


@router.patch('/api/field-notes/{note_id}')
def update_field_note(note_id: int, payload: FieldNoteUpdateRequest, request: Request):
    user = require_roles(request, 'admin', 'operator')

    def _update(conn, cursor):
        cursor.execute('SELECT user_id FROM field_notes WHERE id = %s', (note_id,))
        row = cursor.fetchone()
        if not row:
            return 'not_found'
        owner_id = row[0]
        if user['role'] != 'admin' and owner_id != user['id']:
            return 'forbidden'
        updates, params = [], []
        if payload.status is not None:
            updates.append('status = %s')
            params.append(payload.status)
        if payload.details is not None:
            updates.append('details = %s')
            params.append(payload.details.strip() or None)
        if payload.planned_action is not None:
            updates.append('planned_action = %s')
            params.append(payload.planned_action.strip())
        if not updates:
            return 'no_changes'
        params.append(note_id)
        cursor.execute('UPDATE field_notes SET ' + ', '.join(updates) + ' WHERE id = %s', tuple(params))
        conn.commit()
        return 'ok'

    try:
        outcome = run_with_schema(_update)
    except (mysql.connector.Error, KeyError, ValueError) as exc:
        raise HTTPException(503, 'Could not update field note in MySQL.') from exc

    if outcome == 'not_found':
        raise HTTPException(404, 'Field note not found.')
    if outcome == 'forbidden':
        raise HTTPException(403, 'Only an Admin or the note creator can update this note.')
    if outcome == 'no_changes':
        raise HTTPException(422, 'Provide at least one field to update.')
    return {'updated': True, 'id': note_id}


@router.delete('/api/field-notes/{note_id}')
def delete_field_note(note_id: int, request: Request):
    user = require_roles(request, 'admin', 'operator')

    def _delete(conn, cursor):
        cursor.execute('SELECT user_id FROM field_notes WHERE id = %s', (note_id,))
        row = cursor.fetchone()
        if not row:
            return 'not_found'
        if user['role'] != 'admin' and row[0] != user['id']:
            return 'forbidden'
        cursor.execute('DELETE FROM field_notes WHERE id = %s', (note_id,))
        conn.commit()
        return 'ok'

    try:
        outcome = run_with_schema(_delete)
    except (mysql.connector.Error, KeyError, ValueError) as exc:
        raise HTTPException(503, 'Could not delete field note from MySQL.') from exc

    if outcome == 'not_found':
        raise HTTPException(404, 'Field note not found.')
    if outcome == 'forbidden':
        raise HTTPException(403, 'Only an Admin or the note creator can delete this note.')
    return {'deleted': True, 'id': note_id}
