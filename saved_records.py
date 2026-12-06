import json
from pathlib import Path
from typing import Literal

import mysql.connector
from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import FileResponse

from atmos_mysql import run_with_schema

router = APIRouter()


@router.get('/saved-assessments', include_in_schema=False)
def saved_dashboard():
    return FileResponse(Path(__file__).with_name('saved_assessments.html'))


@router.get('/api/saved-assessments')
def list_assessments(pollutant: Literal['CO', 'NO2', 'NOx', 'Benzene'] | None = None,
                     before_id: int | None = Query(None, gt=0)):
    conditions, args = [], []
    if pollutant:
        conditions.append("COALESCE(JSON_UNQUOTE(JSON_EXTRACT(result_json, '$.pollutant')), 'CO') = %s")
        args.append(pollutant)
    if before_id is not None:
        conditions.append('id < %s')
        args.append(before_id)
    where = ' WHERE ' + ' AND '.join(conditions) if conditions else ''

    def _select(_conn, cursor):
        cursor.execute(
            'SELECT id, reading_time, result_json, readings_json, created_at FROM assessments'
            + where + ' ORDER BY id DESC LIMIT 26',
            tuple(args),
        )
        return cursor.fetchall()

    try:
        rows = run_with_schema(_select)
    except (mysql.connector.Error, KeyError, ValueError) as exc:
        raise HTTPException(503, 'Could not read MySQL records. Check connection settings and SELECT permission.') from exc
    items = []
    for record_id, reading_time, result_json, readings_json, created_at in rows[:25]:
        result = json.loads(result_json)
        items.append({'id': str(record_id), 'reading_time': reading_time.isoformat(sep=' '),
                      'created_at': created_at.isoformat(sep=' '), 'pollutant': result.get('pollutant', 'CO'),
                      'value': result.get('value'), 'unit': result.get('unit'), 'model': result.get('model'),
                      'status': result.get('status'), 'readings': json.loads(readings_json)})
    return {'items': items, 'next_before_id': items[-1]['id'] if len(rows) > 25 else None}
