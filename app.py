import csv
import io
import json
import math
from datetime import date, datetime
from functools import lru_cache
from io import BytesIO
from pathlib import Path
from textwrap import wrap
from threading import Lock
from typing import Literal

import joblib
import pandas as pd
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, Field

from atmos_mysql import ping_mysql, read_co_estimates, save_assessment
from auth_crud import get_optional_user, router as auth_router
from saved_records import router as saved_records_router

ROOT = Path(__file__).resolve().parent
MODEL_PATH = ROOT / 'air_quality_model.joblib'
MULTI_MODEL_PATH = ROOT / 'atmos_pollutant_models.joblib'
DATA_PATH = ROOT / 'AirQualityUCI_Standard.csv'
FMT = '%d-%m-%Y %H:%M'
CO_SENSOR = 'PT08.S1(CO)'
CO_LIMIT = 4.0
TIME_FEATURES = {'hour', 'day', 'month', 'dayofweek'}
EXAMPLES = dict(zip([CO_SENSOR, 'PT08.S2(NMHC)', 'PT08.S3(NOx)', 'PT08.S4(NO2)', 'PT08.S5(O3)', 'T', 'RH', 'AH'], [1730, 1150, 630, 1350, 1350, 24, 48, 1.2]))
POLLUTANTS = {
    'CO': ('CO(GT)', 'Carbon monoxide', 'mg/m³'),
    'NO2': ('NO2(GT)', 'Nitrogen dioxide', 'µg/m³'),
    'NOx': ('NOx(GT)', 'Nitrogen oxides', 'ppb'),
    'Benzene': ('C6H6(GT)', 'Benzene', 'µg/m³'),
}
Pollutant = Literal['CO', 'NO2', 'NOx', 'Benzene']
TRAIN_HINT = 'Run train_extra_pollutants.py and restart app.py.'

app = FastAPI(title='Atmos NGO Air Quality', version='2.5')
app.include_router(saved_records_router)
app.include_router(auth_router)
pdf_lock = Lock()
bundle = None
model_error = None
try:
    # Only load model files you created or trust.
    loaded = joblib.load(MODEL_PATH)
    keys = {'model', 'features', 'model_name', 'target', 'sensor_inputs', 'primary_min', 'primary_max'}
    if not isinstance(loaded, dict) or not keys.issubset(loaded):
        raise ValueError('Incompatible model.')
    sensors = set(loaded['sensor_inputs'])
    if CO_SENSOR not in sensors or set(loaded['features']) != sensors | TIME_FEATURES:
        raise ValueError('Incompatible feature names.')
    bundle = loaded
except FileNotFoundError:
    model_error = 'Model not found. Run the training code and restart app.py.'
except Exception:
    model_error = 'Could not load this model. Run the latest training code and restart app.py.'


pollutant_models = {'CO': bundle} if bundle is not None else {}
try:
    trained = joblib.load(MULTI_MODEL_PATH)
    pollutant_models.update({key: model for key, model in trained.items() if key in POLLUTANTS})
except FileNotFoundError:
    pass
except Exception:
    model_error = 'Could not load pollutant models. ' + TRAIN_HINT


class TimeRequest(BaseModel):
    timestamp: str | None = None


class PredictionRequest(TimeRequest):
    features: dict[str, float | None]
    pollutant: Pollutant = 'CO'
    site_id: int | None = Field(None, gt=0)
    dry_run: bool = False


class BatchPredictionRequest(BaseModel):
    pollutant: Pollutant = 'CO'
    csv_text: str = Field(..., min_length=1, max_length=200_000)
    save_to_db: bool = False
    site_id: int | None = Field(None, gt=0)


def require_model(pollutant='CO'):
    if pollutant not in pollutant_models:
        raise HTTPException(503, f'{pollutant} model unavailable. ' + TRAIN_HINT)
    return pollutant_models[pollutant]


def static_file(filename):
    path = ROOT / filename
    if not path.is_file():
        raise HTTPException(404, f'{filename} not found.')
    return FileResponse(path)


@app.get('/')
def home():
    return static_file('index.html')


@app.get('/style.css')
def css():
    return static_file('style.css')


@app.get('/script.js')
def javascript():
    return static_file('script.js')


@app.get('/health')
def health():
    missing = [key for key in POLLUTANTS if key not in pollutant_models]
    mysql = ping_mysql()
    return {'model_ready': not missing,
            'available': [key for key in POLLUTANTS if key in pollutant_models],
            'missing': missing,
            'error': model_error if missing else None,
            'mysql_configured': mysql['configured'],
            'mysql_ready': mysql['ready'],
            'mysql_error': mysql['error']}


@app.get('/features')
def features(pollutant: Pollutant = 'CO'):
    model = require_model(pollutant)
    keys = ('model_name', 'target', 'features', 'sensor_inputs', 'error_band', 'test_mae', 'test_rmse', 'note', 'time_features')
    return {**{key: model.get(key) for key in keys},
            'required_sensor': model.get('required_sensor', CO_SENSOR),
            'unit': POLLUTANTS[pollutant][2], 'examples': EXAMPLES}


@app.get('/metrics')
def metrics(pollutant: Pollutant = 'CO'):
    multi = ROOT / 'pollutant_metrics.json'
    if multi.is_file():
        try:
            return json.loads(multi.read_text(encoding='utf-8')).get(pollutant, {'models': [], 'message': 'No metrics for this pollutant.'})
        except (OSError, ValueError) as error:
            raise HTTPException(500, 'Could not read pollutant metrics.') from error
    if pollutant != 'CO':
        return {'models': [], 'message': 'Run train_extra_pollutants.py first.'}
    path = ROOT / 'metrics.json'
    if not path.is_file():
        return {'models': [], 'message': 'Run the training code to generate metrics.json.'}
    try:
        return json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError) as error:
        raise HTTPException(500, 'Could not read metrics.json.') from error


def parse_time(value):
    if value is None:
        return datetime.now()
    try:
        return datetime.strptime(value, FMT)
    except ValueError as error:
        raise HTTPException(422, 'Timestamp format: DD-MM-YYYY HH:MM.') from error


def clean_readings(request, model):
    """Validate the submitted values and return only what the model is allowed to use."""
    primary = model.get('required_sensor', CO_SENSOR)
    unknown = sorted(set(request.features) - set(model['sensor_inputs']))
    if unknown:
        raise HTTPException(422, {'unknown_features': unknown})
    readings = {}
    for name in model['sensor_inputs']:
        value = request.features.get(name)
        if value is not None:
            if not math.isfinite(value) or value == -200:
                raise HTTPException(422, f'{name}: use a finite number or leave it blank.')
            if name.startswith('PT08.') and value <= 0:
                value = None
        readings[name] = value
    sensor = readings[primary]
    if sensor is None:
        raise HTTPException(422, f'Enter a valid positive {primary} sensor signal.')
    if not model['primary_min'] <= sensor <= model['primary_max']:
        raise HTTPException(422, "Primary sensor is outside the model's training range.")
    if readings.get('RH') is not None and not 0 <= readings['RH'] <= 100:
        raise HTTPException(422, 'RH must be between 0 and 100 percent.')
    if readings.get('AH') is not None and readings['AH'] < 0:
        raise HTTPException(422, 'AH cannot be negative.')
    return readings


def _extract_top_drivers(model, readings):
    """Return top sensor/weather drivers from estimator importances or coefficients."""
    estimator = model.get('model')
    if hasattr(estimator, 'steps') and estimator.steps:
        estimator = estimator.steps[-1][1]
    weights = getattr(estimator, 'feature_importances_', None)
    if weights is None:
        coef = getattr(estimator, 'coef_', None)
        if coef is not None:
            weights = [abs(float(x)) for x in (coef[0] if hasattr(coef[0], '__len__') else coef)]
    if weights is None:
        return []
    expected = list(model.get('features') or [])
    if len(weights) != len(expected):
        return []
    total = sum(float(w) for w in weights) or 1.0
    drivers = []
    for name, weight in zip(expected, weights):
        if name in TIME_FEATURES:
            continue
        drivers.append({
            'feature': name,
            'importance_pct': round(float(weight) * 100.0 / total, 1),
            'value': readings.get(name),
        })
    drivers.sort(key=lambda item: item['importance_pct'], reverse=True)
    return drivers[:5]


def _assess(request):
    """Return the assessment result and the cleaned sensor readings that produced it."""
    pollutant = request.pollutant
    model = require_model(pollutant)
    readings = clean_readings(request, model)
    missing = [name for name, value in readings.items() if value is None]
    stamp = parse_time(request.timestamp)
    readings.update(hour=stamp.hour, day=stamp.day, month=stamp.month, dayofweek=stamp.weekday())
    expected = list(model['features'])
    frame = pd.DataFrame([[readings[name] for name in expected]], columns=expected, dtype=float)
    try:
        value = float(model['model'].predict(frame)[0])
    except Exception as error:
        raise HTTPException(500, 'Prediction failed. Check the saved model.') from error
    if not math.isfinite(value):
        raise HTTPException(500, 'The model returned an invalid prediction.')
    value = max(0.0, value)
    band = float(model.get('error_band') or 0.0)
    if pollutant != 'CO':
        status = 'Provisional estimate'
        advice = 'Verify with a local reference measurement before acting.'
    elif value > CO_LIMIT + band:
        status = 'Above reference'
        advice = 'Prioritize a reference CO measurement. Do not issue a public alert from the estimate alone.'
    elif band > 0 and value >= CO_LIMIT - band:
        status = 'Near reference'
        advice = 'The estimate is within the model error of the reference. Verify with a reference measurement before deciding.'
    else:
        status = 'At or below reference'
        advice = 'Continue monitoring. This estimate is not a safety clearance.'
    result = {
        'value': round(value, 3), 'unit': POLLUTANTS[pollutant][2], 'target': model['target'], 'pollutant': pollutant,
        'model': model['model_name'], 'timestamp': stamp.strftime(FMT),
        'status': status, 'reference_mg_m3': CO_LIMIT if pollutant == 'CO' else None,
        'error_band': round(band, 3) if pollutant == 'CO' else None,
        'test_mae': model.get('test_mae'), 'test_rmse': model.get('test_rmse'),
        'ngo_recommendation': advice,
        'missing_optional_inputs': missing,
        'note': model.get('note'),
        'top_drivers': _extract_top_drivers(model, readings),
    }
    return result, {name: readings[name] for name in model['sensor_inputs']}


def compute_prediction(request):
    return _assess(request)[0]


@app.post('/predict')
def predict(request: PredictionRequest, http_request: Request):
    result, readings = _assess(request)
    if request.dry_run:
        return {**result, 'assessment_id': None, 'saved': False, 'save_error': 'What-if simulation preview (not saved).'}
    user = get_optional_user(http_request)
    if user and user.get('role') == 'viewer':
        return {**result, 'assessment_id': None, 'saved': False,
                'save_error': 'Viewer role is read-only. Sign in as Operator or Admin to save to MySQL.'}
    save_kwargs = {}
    if user and user.get('id'):
        save_kwargs['user_id'] = user['id']
    if request.site_id is not None:
        save_kwargs['site_id'] = request.site_id
    try:
        assessment_id = save_assessment(result, readings, **save_kwargs)
    except HTTPException as error:
        # The estimate is still valid, so return it and report the storage failure instead of discarding it.
        return {**result, 'assessment_id': None, 'saved': False, 'save_error': str(error.detail)}
    return {**result, 'assessment_id': assessment_id, 'saved': True, 'save_error': None}


@app.post('/predict/batch')
def predict_batch(payload: BatchPredictionRequest, http_request: Request):
    model = require_model(payload.pollutant)
    reader = csv.DictReader(io.StringIO(payload.csv_text.strip()))
    if not reader.fieldnames:
        raise HTTPException(422, 'CSV file must include a header row.')
    raw_rows = list(reader)
    if not raw_rows:
        raise HTTPException(422, 'CSV file contains no data rows.')
    if len(raw_rows) > 100:
        raise HTTPException(422, 'Batch screening supports up to 100 rows per upload.')

    user = get_optional_user(http_request)
    can_save = payload.save_to_db and not (user and user.get('role') == 'viewer')
    allowed_sensors = set(model['sensor_inputs'])
    results, values = [], []
    saved_count, error_count, above_count = 0, 0, 0

    for idx, row in enumerate(raw_rows, start=1):
        features_map = {}
        for col, raw_val in row.items():
            if col is None:
                continue
            key = col.strip()
            if key in allowed_sensors and raw_val is not None and raw_val.strip() != '':
                try:
                    features_map[key] = float(raw_val.strip())
                except ValueError:
                    features_map[key] = float('nan')
        stamp_raw = (row.get('timestamp') or row.get('Timestamp') or '').strip() or None
        try:
            req = PredictionRequest(
                pollutant=payload.pollutant,
                timestamp=stamp_raw,
                features=features_map,
                site_id=payload.site_id,
            )
            result, readings = _assess(req)
            values.append(result['value'])
            if result['status'] == 'Above reference':
                above_count += 1
            assessment_id = None
            if can_save:
                try:
                    save_kwargs = {}
                    if user and user.get('id'):
                        save_kwargs['user_id'] = user['id']
                    if payload.site_id is not None:
                        save_kwargs['site_id'] = payload.site_id
                    assessment_id = save_assessment(result, readings, **save_kwargs)
                    saved_count += 1
                except HTTPException:
                    pass
            results.append({
                'row': idx,
                'timestamp': result['timestamp'],
                'value': result['value'],
                'status': result['status'],
                'assessment_id': assessment_id,
                'error': None,
            })
        except HTTPException as exc:
            error_count += 1
            results.append({
                'row': idx,
                'timestamp': stamp_raw,
                'value': None,
                'status': 'Validation error',
                'assessment_id': None,
                'error': str(exc.detail),
            })

    return {
        'pollutant': payload.pollutant,
        'unit': POLLUTANTS[payload.pollutant][2],
        'total_rows': len(raw_rows),
        'valid_rows': len(values),
        'error_rows': error_count,
        'saved_count': saved_count,
        'above_reference_count': above_count,
        'avg_value': round(sum(values) / len(values), 3) if values else None,
        'max_value': round(max(values), 3) if values else None,
        'rows': results,
    }


@lru_cache(maxsize=1)
def load_history(_file_version):
    df = pd.read_csv(DATA_PATH)
    if not {'Date', 'Time'}.issubset(df.columns):
        raise ValueError('Date and Time columns are required.')
    dates = df['Date'].astype(str).str.strip().str.replace('/', '-', regex=False)
    times = df['Time'].astype(str).str.strip().str.replace('.', ':', regex=False)
    text = dates + ' ' + times
    stamp = pd.to_datetime(text, format='%d-%m-%Y %H:%M:%S', errors='coerce')
    stamp = stamp.fillna(pd.to_datetime(text, format='%Y-%m-%d %H:%M:%S', errors='coerce'))
    result = pd.DataFrame({'timestamp': stamp})
    for key, (column, _, _) in POLLUTANTS.items():
        if column in df:
            values = pd.to_numeric(df[column], errors='coerce')
            result[key] = values.where(values.ge(0) & values.lt(float('inf')))
        else:
            result[key] = float('nan')
    result = result.dropna(subset=['timestamp']).drop_duplicates()
    result = result.loc[~result['timestamp'].duplicated(keep=False)].set_index('timestamp').sort_index()
    if result.empty or not result.notna().any().any():
        raise ValueError('No usable historical readings.')
    return result


def history():
    try:
        return load_history(DATA_PATH.stat().st_mtime_ns)
    except FileNotFoundError as error:
        raise HTTPException(404, 'Put AirQualityUCI_Standard.csv next to app.py.') from error
    except (OSError, ValueError) as error:
        raise HTTPException(422, 'Could not load the CSV. Check its columns and date format.') from error


def rounded(value):
    return round(float(value), 3) if pd.notna(value) else None


def points(series):
    return [{'time': when.isoformat(), 'value': rounded(value)} for when, value in series.items()]


@app.get('/monitoring/summary')
def summary():
    data = history()
    latest = []
    for key, (_, label, unit) in POLLUTANTS.items():
        observed = data[key].dropna()
        latest.append({'pollutant': key, 'label': label, 'unit': unit,
                       'value': rounded(observed.iloc[-1]) if len(observed) else None,
                       'time': observed.index[-1].strftime(FMT) if len(observed) else None})
    co = data['CO'].dropna()
    high = co[co.gt(CO_LIMIT)]
    status = 'No CO record'
    if len(co):
        status = 'Above reference' if co.iloc[-1] > CO_LIMIT else 'At or below reference'
    return {'first': data.index[0].strftime(FMT), 'last': data.index[-1].strftime(FMT),
            'pollutants': latest, 'co_status': status, 'co_reference': CO_LIMIT,
            'co_above_count': len(high), 'recent_high_co': [
                {'time': stamp.strftime(FMT), 'value': rounded(value)} for stamp, value in high.tail(8).iloc[::-1].items()]}


@app.get('/analytics')
def analytics():
    data = history()
    co = data['CO'].dropna()
    return {'total_rows': len(data), 'valid_rows': len(co), 'average_co': rounded(co.mean()),
            'minimum_co': rounded(co.min()), 'maximum_co': rounded(co.max()),
            'monthly': [{'month': str(month), 'average': rounded(value)} for month, value in co.groupby(co.index.to_period('M')).mean().items()]}


@app.get('/monitoring/trends')
def trends(pollutant: Pollutant = 'CO', resolution: Literal['hourly', 'daily'] = 'daily', day: date | None = None):
    data = history()
    observed = data[pollutant].dropna()
    if observed.empty:
        raise HTTPException(404, f'No measured {pollutant} data.')
    end = pd.Timestamp(day) if day is not None else observed.index[-1].normalize()
    if not data.index[0].normalize() <= end <= data.index[-1].normalize():
        raise HTTPException(422, 'Select a date within the historical data period.')
    if resolution == 'hourly':
        values = observed.resample('h').mean().reindex(pd.date_range(end, periods=24, freq='h'))
    else:
        values = observed.resample('D').mean().reindex(pd.date_range(end - pd.Timedelta(days=13), periods=14, freq='D'))
    return {'pollutant': pollutant, 'unit': POLLUTANTS[pollutant][2], 'resolution': resolution, 'points': points(values)}


@app.get('/monitoring/historical-estimate')
def historical_estimate(pollutant: Pollutant = 'CO', day: date | None = None):
    """Typical archived values for each hour of the selected date. This is not a measurement of that date."""
    observed = history()[pollutant].dropna()
    if observed.empty:
        raise HTTPException(404, f'No measured {pollutant} data.')
    start = pd.Timestamp(day or date.today())
    grid = pd.date_range(start, periods=24, freq='h')
    same_month = observed[observed.index.month == start.month]
    values = []
    for stamp in grid:
        matched = same_month[same_month.index.hour == stamp.hour]
        if len(matched) < 8:
            matched = observed[observed.index.hour == stamp.hour]
        values.append(matched.median() if len(matched) >= 8 else float('nan'))
    return {'pollutant': pollutant, 'unit': POLLUTANTS[pollutant][2], 'resolution': 'hourly',
            'points': points(pd.Series(values, index=grid)),
            'method': 'Median of archived readings for the same month and hour; widened to the same hour across all months when fewer than 8 matches.'}


@app.get('/monitoring/saved-co-trends')
def saved_co_trends(day: date | None = None, resolution: Literal['hourly', 'daily'] = 'hourly', pollutant: Pollutant = 'CO'):
    end = pd.Timestamp(day or date.today())
    start = end if resolution == 'hourly' else end - pd.Timedelta(days=13)
    rows = read_co_estimates(start.to_pydatetime(), (end + pd.Timedelta(days=1)).to_pydatetime(), pollutant)
    freq = 'h' if resolution == 'hourly' else 'D'
    grid = pd.date_range(start, periods=24 if resolution == 'hourly' else 14, freq=freq)
    values = pd.Series(index=grid, dtype=float)
    if rows:
        timestamps, estimates = zip(*rows)
        estimates = pd.to_numeric(list(estimates), errors='coerce')
        values = pd.Series(estimates, index=pd.DatetimeIndex(timestamps)).resample(freq).mean().reindex(grid)
    return {'pollutant': f'Saved {pollutant} estimates', 'unit': POLLUTANTS[pollutant][2],
            'resolution': resolution, 'points': points(values), 'saved_count': len(rows)}


@app.post('/monitoring/profile')
def profile(request: TimeRequest):
    data = history()
    stamp = parse_time(request.timestamp)
    same_hour = data.loc[data.index.hour == stamp.hour]
    same_weekday = same_hour.loc[same_hour.index.dayofweek == stamp.weekday()]
    results = []
    for key, (_, label, unit) in POLLUTANTS.items():
        matched = same_weekday[key].dropna()
        basis = 'same weekday and hour'
        if len(matched) < 8:
            matched = same_hour[key].dropna()
            basis = 'same hour across recorded days'
        results.append({'label': label, 'unit': unit, 'samples': len(matched), 'basis': basis,
                        'value': rounded(matched.median()) if len(matched) >= 8 else None})
    return {'timestamp': stamp.strftime(FMT), 'pollutants': results,
            'recommendation': 'Use the historical pattern to plan verified local monitoring.'}


@app.get('/monitoring/forecast')
def forecast(pollutant: Pollutant = 'CO'):
    observed = history()[pollutant].dropna()
    if observed.empty:
        raise HTTPException(404, f'No measured {pollutant} data.')
    hourly = observed.resample('h').mean()
    if len(hourly) < 24 * 8:
        raise HTTPException(422, 'Need at least eight days on the hourly timeline.')
    cutoff = hourly.index[-1]
    future = pd.date_range(cutoff + pd.Timedelta(hours=1), periods=24, freq='h')
    expanded = hourly.reindex(hourly.index.union(future))
    lags = pd.concat([expanded.shift(24 * days) for days in range(1, 8)], axis=1)
    predictions = lags.median(axis=1).where(lags.notna().sum(axis=1).ge(3))
    test = hourly.iloc[int(len(hourly) * .8):]
    errors = (test - predictions.reindex(test.index)).abs().dropna()
    return {'pollutant': pollutant, 'unit': POLLUTANTS[pollutant][2], 'cutoff': cutoff.strftime(FMT),
            'points': points(predictions.reindex(future)), 'backtest_mae': rounded(errors.mean()),
            'backtest_scored': len(errors), 'method': 'Same-hour median from the preceding seven days; minimum three observations.'}


def make_pdf(filename, title, paragraphs):
    from matplotlib.backends.backend_pdf import PdfPages
    from matplotlib.figure import Figure

    buffer = BytesIO()
    with pdf_lock, PdfPages(buffer) as pdf:
        page = Figure(figsize=(8.27, 11.69), facecolor='#f1f7f4')
        page.text(.09, .94, 'ATMOS · NGO DECISION SUPPORT', fontsize=11, color='#146857')
        page.text(.09, .88, title, fontsize=24, weight='bold', color='#173932')
        blocks = [(heading, wrap(body, width=84) or ['']) for heading, body in paragraphs]
        lines = sum(len(block) for _, block in blocks)
        # Keep every block on one page: tighten the line spacing when there is a lot of text.
        pitch = min(.023, (.80 - .07 - .028 * len(blocks)) / (lines + len(blocks)))
        y = .80
        for heading, block in blocks:
            page.text(.09, y, heading, fontsize=12, weight='bold')
            y -= pitch * 1.45
            for line in block:
                page.text(.09, y, line, fontsize=10)
                y -= pitch
            y -= .028
        pdf.savefig(page)
    return Response(buffer.getvalue(), media_type='application/pdf', headers={'Content-Disposition': f'attachment; filename="{filename}"'})


@app.get('/reports/brief.pdf')
def brief_pdf():
    data = summary()
    paragraphs = [('Archive period', f"{data['first']} to {data['last']} (source time).")]
    for item in data['pollutants']:
        text = f"{item['value']} {item['unit']} at {item['time']}." if item['value'] is not None else 'No data.'
        paragraphs.append((item['label'], text))
    paragraphs.append(('CO review', f"{data['co_above_count']} archived hourly CO readings exceeded the {CO_LIMIT:g} mg/m³ comparison reference. Verify local readings before acting. This is not live monitoring or an AQI."))
    return make_pdf('atmos-historical-brief.pdf', 'Historical pollution brief', paragraphs)


@app.post('/reports/assessment.pdf')
def assessment_pdf(request: PredictionRequest):
    result = compute_prediction(request)
    if request.pollutant == 'CO':
        status = f"{result['status']} | One-hour CO reference: {CO_LIMIT:g} mg/m³"
        status += f" | Model error band: ±{result['error_band']} mg/m³." if result.get('error_band') else '.'
    else:
        status = result['status']
    paragraphs = [
        ('Reading time', result['timestamp']),
        ('Provisional estimate', f"{result['value']} {result['unit']} | {result['model']}"),
        ('Screening status', status),
        ('NGO follow-up', result['ngo_recommendation']),
        ('Optional fields imputed', ', '.join(result['missing_optional_inputs']) or 'None.'),
        ('Scope', 'Same-hour estimate only. Not a forecast, overall AQI, safety clearance, or public alert.'),
    ]
    if result.get('test_mae') is not None and result.get('test_rmse') is not None:
        paragraphs.insert(3, ('Model error', f"Test MAE {result['test_mae']:.3f} {result['unit']}; test RMSE {result['test_rmse']:.3f} {result['unit']}."))
    if result.get('note'):
        paragraphs.append(('Model note', result['note']))
    return make_pdf('atmos-assessment.pdf', f'{request.pollutant} screening assessment', paragraphs)


@app.get('/reports/training.pdf')
def training_pdf():
    return static_file('training_report.pdf')


@app.get('/reports/multi-pollutant-training.pdf')
def multi_training_pdf():
    return static_file('multi_pollutant_training_report.pdf')


if __name__ == '__main__':
    import os
    import uvicorn

    port = int(os.getenv('PORT', '8001'))
    host = '0.0.0.0' if 'PORT' in os.environ else '127.0.0.1'
    uvicorn.run(app, host=host, port=port)
