import os
import json
from contextlib import closing

import mysql.connector
from fastapi import HTTPException


def save_assessment(result, readings):
    try:
        with closing(mysql.connector.connect(
            host=os.getenv('MYSQL_HOST', '127.0.0.1'),
            port=int(os.getenv('MYSQL_PORT', '3306')),
            user=os.environ['MYSQL_USER'],
            password=os.environ['MYSQL_PASSWORD'],
            database=os.getenv('MYSQL_DATABASE', 'atmos'),
            connection_timeout=5,
        )) as conn, closing(conn.cursor()) as cursor:
            cursor.execute(
                'INSERT INTO assessments (reading_time, result_json, readings_json) VALUES (STR_TO_DATE(%s, %s), %s, %s)',
                (result['timestamp'], '%d-%m-%Y %H:%i', json.dumps(result), json.dumps(readings)),
            )
            assessment_id = cursor.lastrowid
            conn.commit()
            return assessment_id
    except (mysql.connector.Error, KeyError, ValueError) as exc:
        raise HTTPException(503, 'Could not save assessment to MySQL. Check database configuration.') from exc


def read_co_estimates(start, end, pollutant='CO'):
    try:
        with closing(mysql.connector.connect(
            host=os.getenv('MYSQL_HOST', '127.0.0.1'),
            port=int(os.getenv('MYSQL_PORT', '3306')),
            user=os.environ['MYSQL_USER'],
            password=os.environ['MYSQL_PASSWORD'],
            database=os.getenv('MYSQL_DATABASE', 'atmos'),
            connection_timeout=5,
        )) as conn, closing(conn.cursor()) as cursor:
            cursor.execute(
                "SELECT reading_time, JSON_UNQUOTE(JSON_EXTRACT(result_json, '$.value')) "
                "FROM assessments WHERE reading_time >= %s AND reading_time < %s AND "
                "COALESCE(JSON_UNQUOTE(JSON_EXTRACT(result_json, '$.pollutant')), 'CO') = %s ORDER BY reading_time, id",
                (start, end, pollutant),
            )
            return cursor.fetchall()
    except (mysql.connector.Error, KeyError, ValueError) as exc:
        raise HTTPException(503, 'Could not read saved estimates. Check MySQL and SELECT permission.') from exc
