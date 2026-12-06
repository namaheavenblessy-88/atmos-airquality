import json
from pathlib import Path
from typing import Literal

import mysql.connector
from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from atmos_mysql import run_with_schema
from auth_crud import ReviewStatus, require_roles

router = APIRouter()


class AssessmentReviewRequest(BaseModel):
    review_status: ReviewStatus
    reviewer_note: str | None = Field(None, max_length=240)


@router.get('/saved-assessments', include_in_schema=False)
def saved_dashboard():
    return FileResponse(Path(__file__).with_name('saved_assessments.html'))


@router.get('/api/saved-assessments')
def list_assessments(pollutant: Literal['CO', 'NO2', 'NOx', 'Benzene'] | None = None,
                     before_id: int | None = Query(None, gt=0)):
    conditions, args = [], []
    if pollutant:
        conditions.append("COALESCE(JSON_UNQUOTE(JSON_EXTRACT(a.result_json, '$.pollutant')), 'CO') = %s")
        args.append(pollutant)
    if before_id is not None:
        conditions.append('a.id < %s')
        args.append(before_id)
    where = ' WHERE ' + ' AND '.join(conditions) if conditions else ''

    def _select(_conn, cursor):
        cursor.execute(
            'SELECT a.id, a.reading_time, a.result_json, a.readings_json, a.created_at, '
            'a.review_status, a.reviewer_note, u.username, s.site_name, r.username '
            'FROM assessments a '
            'LEFT JOIN users u ON a.user_id = u.id '
            'LEFT JOIN monitoring_sites s ON a.site_id = s.id '
            'LEFT JOIN users r ON a.reviewed_by = r.id'
            + where
            + ' ORDER BY a.id DESC LIMIT 26',
            tuple(args),
        )
        return cursor.fetchall()

    try:
        rows = run_with_schema(_select)
    except (mysql.connector.Error, KeyError, ValueError) as exc:
        raise HTTPException(503, 'Could not read MySQL records. Check connection settings and SELECT permission.') from exc
    items = []
    for (
        record_id,
        reading_time,
        result_json,
        readings_json,
        created_at,
        review_status,
        reviewer_note,
        author_name,
        site_name,
        reviewer_name,
    ) in rows[:25]:
        result = json.loads(result_json)
        items.append({
            'id': str(record_id),
            'reading_time': reading_time.isoformat(sep=' '),
            'created_at': created_at.isoformat(sep=' '),
            'pollutant': result.get('pollutant', 'CO'),
            'value': result.get('value'),
            'unit': result.get('unit'),
            'model': result.get('model'),
            'status': result.get('status'),
            'review_status': review_status or 'Pending',
            'reviewer_note': reviewer_note,
            'author': author_name,
            'site_name': site_name,
            'reviewed_by': reviewer_name,
            'readings': json.loads(readings_json),
        })
    return {'items': items, 'next_before_id': items[-1]['id'] if len(rows) > 25 else None}


@router.patch('/api/saved-assessments/{assessment_id}')
def update_assessment_review(assessment_id: int, payload: AssessmentReviewRequest, request: Request):
    user = require_roles(request, 'admin')
    note = payload.reviewer_note.strip() if payload.reviewer_note else None

    def _update(conn, cursor):
        cursor.execute(
            'UPDATE assessments SET review_status = %s, reviewer_note = %s, reviewed_by = %s WHERE id = %s',
            (payload.review_status, note, user['id'], assessment_id),
        )
        updated = cursor.rowcount
        conn.commit()
        return updated

    try:
        updated = run_with_schema(_update)
    except (mysql.connector.Error, KeyError, ValueError) as exc:
        raise HTTPException(503, 'Could not update assessment in MySQL.') from exc
    if not updated:
        raise HTTPException(404, 'Saved assessment not found.')
    return {
        'updated': True,
        'id': str(assessment_id),
        'review_status': payload.review_status,
        'reviewer_note': note,
        'reviewed_by': user['username'],
    }


@router.delete('/api/saved-assessments/{assessment_id}')
def delete_assessment(assessment_id: int, request: Request):
    require_roles(request, 'admin')

    def _delete(conn, cursor):
        cursor.execute('DELETE FROM assessments WHERE id = %s', (assessment_id,))
        deleted = cursor.rowcount
        conn.commit()
        return deleted

    try:
        deleted = run_with_schema(_delete)
    except (mysql.connector.Error, KeyError, ValueError) as exc:
        raise HTTPException(503, 'Could not delete assessment from MySQL.') from exc
    if not deleted:
        raise HTTPException(404, 'Saved assessment not found.')
    return {'deleted': True, 'id': str(assessment_id)}
