"""End-to-end checks for the updated Atmos app. Run from the project folder: python3 test_app.py"""
import json
import sys

import numpy as np
from fastapi import HTTPException
from fastapi.testclient import TestClient

import app as application

client = TestClient(application.app)
CO = {'PT08.S1(CO)': 1730, 'PT08.S2(NMHC)': 1150, 'PT08.S3(NOx)': 630,
      'PT08.S4(NO2)': 1350, 'PT08.S5(O3)': 1350, 'T': 24, 'RH': 48, 'AH': 1.2}
passed, failed = 0, []


def check(name, condition, detail=''):
    global passed
    if condition:
        passed += 1
    else:
        failed.append(f'{name}: {detail}')
        print('FAIL', name, detail)


def predict(payload):
    return client.post('/predict', json=payload)


# 1. Static files and health.
for path in ['/', '/style.css', '/script.js', '/saved-assessments']:
    check(f'GET {path}', client.get(path).status_code == 200)
health = client.get('/health').json()
check('health ready', health['model_ready'] is True and not health['missing'], health)

# 2. Feature metadata per pollutant.
for pollutant in ['CO', 'NO2', 'NOx', 'Benzene']:
    d = client.get('/features', params={'pollutant': pollutant}).json()
    check(f'features {pollutant}', d['required_sensor'] in d['sensor_inputs'] and d['error_band'] > 0
          and d['test_mae'] is not None and d['test_rmse'] is not None, d)
    check(f'features {pollutant} time flag', isinstance(d['time_features'], list), d)
co_features = client.get('/features', params={'pollutant': 'CO'}).json()
check('CO has no calibration note', co_features['note'] is None, co_features['note'])
benzene_features = client.get('/features', params={'pollutant': 'Benzene'}).json()
check('Benzene has calibration note', bool(benzene_features['note']), benzene_features['note'])

# 3. Prediction survives a MySQL outage (no MYSQL_USER is set here).
r = predict({'pollutant': 'CO', 'timestamp': '05-12-2026 09:30', 'features': CO})
body = r.json()
check('predict returns 200 when MySQL is down', r.status_code == 200, r.text)
check('predict reports unsaved', body.get('saved') is False and body.get('assessment_id') is None and body.get('save_error'), body)
check('predict value is a number', isinstance(body.get('value'), (int, float)) and body['value'] >= 0, body)
check('predict status', body.get('status') in {'Above reference', 'Near reference', 'At or below reference'}, body)
check('predict error band', isinstance(body.get('error_band'), float) and body['error_band'] > 0, body)
check('predict no missing inputs', body.get('missing_optional_inputs') == [], body)

# 4. Saved path stores the cleaned readings only.
captured = {}


def fake_save(result, readings):
    captured['result'], captured['readings'] = result, readings
    return 42


original_save = application.save_assessment
application.save_assessment = fake_save
payload = {'pollutant': 'NO2', 'timestamp': '05-12-2026 09:30',
           'features': {'PT08.S4(NO2)': 1350, 'PT08.S3(NOx)': -5, 'T': 24}}
r = predict(payload)
body = r.json()
check('predict saved', r.status_code == 200 and body['saved'] is True and body['assessment_id'] == 42, body)
check('cleaned readings stored', captured['readings'].get('PT08.S3(NOx)') is None
      and set(captured['readings']) == set(application.pollutant_models['NO2']['sensor_inputs']), captured.get('readings'))
check('missing optional listed', 'PT08.S3(NOx)' in body['missing_optional_inputs'] and 'T' not in body['missing_optional_inputs'], body)
check('non-CO has no status reference', body['status'] == 'Provisional estimate' and body['reference_mg_m3'] is None, body)
application.save_assessment = original_save

# 5. Validation errors.
base = {'pollutant': 'CO', 'timestamp': '05-12-2026 09:30'}
cases = {
    'missing primary': {'features': {k: v for k, v in CO.items() if k != 'PT08.S1(CO)'}},
    'primary out of range': {'features': {**CO, 'PT08.S1(CO)': 99999}},
    'unknown feature': {'features': {**CO, 'foo': 1}},
    'bad RH': {'features': {**CO, 'RH': 150}},
    'bad AH': {'features': {**CO, 'AH': -1}},
    'sentinel -200': {'features': {**CO, 'T': -200}},
    'bad timestamp': {'timestamp': '2026-12-05', 'features': CO},
}
for name, extra in cases.items():
    r = predict({**base, **extra})
    check(f'422 {name}', r.status_code == 422, r.text)
r = client.post('/predict', content=b'{"pollutant":"CO","features":{"PT08.S1(CO)":NaN}}', headers={'Content-Type': 'application/json'})
check('422 NaN input', r.status_code == 422, r.text)

# 6. Three-level CO screening uses the model error band.
class Stub:
    def __init__(self, value):
        self.value = value

    def predict(self, frame):
        return np.array([self.value])


real_model = application.pollutant_models['CO']['model']
band = application.pollutant_models['CO']['error_band']
limit = application.CO_LIMIT
for value, expected in [(limit + band + 0.5, 'Above reference'), (limit + band / 2, 'Near reference'),
                        (limit - band / 2, 'Near reference'), (limit - band - 0.5, 'At or below reference')]:
    application.pollutant_models['CO']['model'] = Stub(value)
    body = predict({**base, 'features': CO}).json()
    check(f'status for {value:.2f}', body['status'] == expected, body['status'])
application.pollutant_models['CO']['model'] = real_model

# 7. PDFs.
r = client.post('/reports/assessment.pdf', json={**base, 'features': CO})
check('assessment pdf', r.status_code == 200 and r.headers['content-type'] == 'application/pdf' and r.content[:4] == b'%PDF', r.status_code)
r = client.post('/reports/assessment.pdf', json={'pollutant': 'Benzene', 'timestamp': '05-12-2026 09:30', 'features': {'PT08.S2(NMHC)': 1150}})
check('benzene pdf with note', r.status_code == 200 and r.content[:4] == b'%PDF', r.status_code)
r = client.get('/reports/brief.pdf')
check('brief pdf', r.status_code == 200 and r.content[:4] == b'%PDF', r.status_code)
r = client.get('/reports/multi-pollutant-training.pdf')
check('multi report pdf', r.status_code == 200 and r.content[:4] == b'%PDF', r.status_code)

# 8. Monitoring endpoints, including the previously missing historical-estimate route.
r = client.get('/monitoring/historical-estimate', params={'pollutant': 'CO', 'day': '2026-12-05', 'resolution': 'hourly'})
d = r.json()
check('historical estimate', r.status_code == 200 and len(d['points']) == 24 and any(p['value'] is not None for p in d['points']) and d['method'], d)
r = client.get('/monitoring/historical-estimate', params={'pollutant': 'NO2'})
check('historical estimate default day', r.status_code == 200 and len(r.json()['points']) == 24, r.text)
check('summary', client.get('/monitoring/summary').status_code == 200)
check('trends daily', client.get('/monitoring/trends', params={'pollutant': 'CO', 'resolution': 'daily'}).status_code == 200)
check('trends hourly', client.get('/monitoring/trends', params={'pollutant': 'CO', 'resolution': 'hourly', 'day': '2005-04-04'}).status_code == 200)
check('trends bad day', client.get('/monitoring/trends', params={'pollutant': 'CO', 'day': '2026-12-05'}).status_code == 422)
check('profile', client.post('/monitoring/profile', json={'timestamp': '05-12-2026 09:30'}).status_code == 200)
check('forecast', client.get('/monitoring/forecast', params={'pollutant': 'CO'}).status_code == 200)
check('analytics', client.get('/analytics').status_code == 200)
check('saved trends without MySQL', client.get('/monitoring/saved-co-trends').status_code == 503)
check('saved records without MySQL', client.get('/api/saved-assessments').status_code == 503)

# 9. Metrics for every pollutant.
for pollutant in ['CO', 'NO2', 'NOx', 'Benzene']:
    d = client.get('/metrics', params={'pollutant': pollutant}).json()
    names = [m['name'] for m in d['models']]
    check(f'metrics {pollutant}', len(names) == 4 and d['selected'] in names and d['models'][0]['name'] == d['selected']
          and 'single_sensor_r2' in d and 'note' in d, d)
    check(f'metrics {pollutant} json safe', json.dumps(d, allow_nan=False) is not None)

print(f'\n{passed} checks passed, {len(failed)} failed')
sys.exit(1 if failed else 0)
