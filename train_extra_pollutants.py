"""Train individual pollutant models using rolling-origin validation and a held-out test split."""

from pathlib import Path
import argparse
import json
from textwrap import fill

from matplotlib.backends.backend_pdf import PdfPages
from matplotlib.figure import Figure
import joblib
import numpy as np
import pandas as pd
from sklearn.ensemble import ExtraTreesRegressor, GradientBoostingRegressor, RandomForestRegressor
from sklearn.impute import SimpleImputer
from sklearn.linear_model import LinearRegression
from sklearn.metrics import mean_absolute_error, mean_squared_error, r2_score
from sklearn.pipeline import make_pipeline

ROOT = Path(__file__).resolve().parent
TARGETS = {'CO': ('CO(GT)', 'PT08.S1(CO)'), 'NO2': ('NO2(GT)', 'PT08.S4(NO2)'),
           'NOx': ('NOx(GT)', 'PT08.S3(NOx)'), 'Benzene': ('C6H6(GT)', 'PT08.S2(NMHC)')}
SENSORS = ['PT08.S1(CO)', 'PT08.S2(NMHC)', 'PT08.S3(NOx)', 'PT08.S4(NO2)', 'PT08.S5(O3)', 'T', 'RH', 'AH']
TIME = ['hour', 'day', 'month', 'dayofweek']
FIT_SHARE = .8         # first 80% is used for training and validation; the last 20% is the untouched test block
CV_FOLDS = 4
CV_START = .5          # the first validation block starts after the first 50% of the fit period
CALIBRATION_R2 = .995  # primary sensor alone explains this much of the target -> calibration curve, not a model


def rolling_splits(n):
    """Expanding training window followed by a fixed-size validation block, in time order."""
    block = int(n * (1 - CV_START) / CV_FOLDS)
    for fold in range(CV_FOLDS):
        cut = int(n * CV_START) + fold * block
        yield np.arange(cut), np.arange(cut, cut + block)


def main(use_time=True):
    time_features = TIME if use_time else []
    # 1. Load and clean the CSV.
    df = pd.read_csv(ROOT / 'AirQualityUCI_Standard.csv')
    text = df.Date.astype(str).str.strip().str.replace('/', '-', regex=False) + ' ' + df.Time.astype(str).str.strip().str.replace('.', ':', regex=False)
    stamp = pd.to_datetime(text, format='%d-%m-%Y %H:%M:%S', errors='coerce')
    df['stamp'] = stamp.fillna(pd.to_datetime(text, format='%Y-%m-%d %H:%M:%S', errors='coerce'))
    cols = list(dict.fromkeys([*SENSORS, *(item[0] for item in TARGETS.values())]))
    for col in cols:
        df[col] = pd.to_numeric(df.get(col, pd.Series(index=df.index, dtype=float)), errors='coerce').replace([-200, np.inf, -np.inf], np.nan)
        if col.startswith('PT08.'):
            df[col] = df[col].where(df[col] > 0)
        elif col == 'RH':
            df[col] = df[col].where(df[col].between(0, 100))
        elif col != 'T':
            df[col] = df[col].where(df[col] >= 0)
    df = df[['stamp', *cols]].dropna(subset=['stamp']).drop_duplicates()
    df = df.drop_duplicates(subset=['stamp'], keep=False).sort_values('stamp')
    # 2. Build time features and the chronological fit / test split.
    for name in TIME:
        df[name] = getattr(df.stamp.dt, "day_of_week" if name == "dayofweek" else name)
    cut = int(len(df) * FIT_SHARE)
    bundles, reports = {}, {}
    chart_data = df.iloc[:cut]
    print(df.head().to_string(index=False))
    print(df.shape)
    for pollutant, (target, primary) in TARGETS.items():
        fit, te = [part.dropna(subset=[target, primary]) for part in (df.iloc[:cut], df.iloc[cut:])]
        if min(len(fit), len(te)) < 2 or len(fit) < 100:
            print(f'{pollutant}: skipped; insufficient labeled rows in one or more splits.')
            continue
        sensors = [s for s in SENSORS if fit[s].notna().any()]
        features = sensors + time_features
        models = {name: make_pipeline(SimpleImputer(strategy='median'), model) for name, model in {
            'Linear Regression': LinearRegression(), 'Extra Trees': ExtraTreesRegressor(n_estimators=100, min_samples_leaf=3, random_state=42, n_jobs=2),
            'Random Forest': RandomForestRegressor(n_estimators=100, min_samples_leaf=3, random_state=42, n_jobs=2),
            'Gradient Boosting': GradientBoostingRegressor(n_estimators=200, learning_rate=.05, random_state=42)}.items()}
        # 3. Rolling-origin validation inside the fit period selects the model. The test block is not used here.
        scores = {}
        for name, model in models.items():
            errors = []
            for tr_idx, va_idx in rolling_splits(len(fit)):
                model.fit(fit.iloc[tr_idx][features], fit.iloc[tr_idx][target])
                errors.append(mean_absolute_error(fit.iloc[va_idx][target], model.predict(fit.iloc[va_idx][features]).clip(0)))
            scores[name] = float(np.mean(errors))
        chosen = min(scores, key=scores.get)
        # 4. Refit every candidate on the whole fit period, then score the held-out test block once.
        rows = []
        for name in sorted(scores, key=scores.get):
            model = models[name]
            model.fit(fit[features], fit[target])
            pred = model.predict(te[features]).clip(0)
            mse = float(mean_squared_error(te[target], pred))
            rows.append({'name': name, 'validation_mae': scores[name],
                         'mae': float(mean_absolute_error(te[target], pred)), 'mse': mse,
                         'rmse': float(np.sqrt(mse)),
                         'r2': float(r2_score(te[target], pred)) if te[target].nunique() > 1 else None})
        # 5. Check whether the target is only a function of its primary sensor (calibration curve, not a model).
        probe = make_pipeline(SimpleImputer(strategy='median'), RandomForestRegressor(n_estimators=100, random_state=42, n_jobs=2))
        probe.fit(fit[[primary]], fit[target])
        single_r2 = float(r2_score(te[target], probe.predict(te[[primary]]))) if te[target].nunique() > 1 else None
        note = None
        if single_r2 is not None and single_r2 >= CALIBRATION_R2:
            note = (f'The primary sensor alone explains {single_r2:.2%} of {target} in the archive, so this is a '
                    'calibration curve for that sensor board, not a general predictive model.')
        selected = next(row for row in rows if row['name'] == chosen)
        bundles[pollutant] = {'model': models[chosen], 'features': features, 'model_name': chosen,
                              'target': target, 'sensor_inputs': sensors, 'required_sensor': primary,
                              'primary_min': float(fit[primary].min()), 'primary_max': float(fit[primary].max()),
                              'error_band': scores[chosen], 'test_mae': selected['mae'], 'test_rmse': selected['rmse'],
                              'single_sensor_r2': single_r2, 'note': note, 'time_features': list(time_features)}
        reports[pollutant] = {'selected': chosen, 'single_sensor_r2': single_r2, 'note': note,
                              'evaluation_note': f'{pollutant}: {CV_FOLDS}-fold rolling-origin validation on the first {FIT_SHARE:.0%} of the archive; '
                                                 f'{len(te)} test rows in the last {1 - FIT_SHARE:.0%}. Selected by mean validation MAE only.',
                              'models': rows}
        print(pollutant, chosen, reports[pollutant]['evaluation_note'])
        if note:
            print('  note:', note)
    if not bundles:
        raise SystemExit('No models trained. Check dataset columns and format.')
    joblib.dump(bundles, ROOT / 'atmos_pollutant_models.joblib', compress=3)
    (ROOT / 'pollutant_metrics.json').write_text(json.dumps(reports, indent=2, allow_nan=False), encoding='utf-8')

    save_training_pdf(reports, chart_data)
    print('Saved multi_pollutant_training_report.pdf, pollutant_metrics.json and atmos_pollutant_models.joblib.')


UNITS = {'CO': 'mg/m³', 'NO2': 'µg/m³', 'NOx': 'ppb', 'Benzene': 'µg/m³'}


def save_training_pdf(reports, data):
    with PdfPages(ROOT / 'multi_pollutant_training_report.pdf') as pdf:
        fig = Figure(figsize=(11, 6), layout='constrained')
        axes = fig.subplots(1, 2)
        data.isna().sum().drop('stamp').sort_values().plot.barh(ax=axes[0], title='Missing values — fit period')
        corr = data.select_dtypes(include='number').corr()
        image = axes[1].imshow(corr, cmap='coolwarm', vmin=-1, vmax=1)
        axes[1].set(xticks=range(len(corr)), yticks=range(len(corr)), title='Fit-period correlations')
        axes[1].set_xticklabels(corr.columns, rotation=90, fontsize=7)
        axes[1].set_yticklabels(corr.columns, fontsize=7)
        fig.colorbar(image, ax=axes[1], shrink=.65)
        pdf.savefig(fig)
        for key, report in reports.items():
            target = TARGETS[key][0]
            fig = Figure(figsize=(12, 8), layout='constrained')
            ax, hist, hourly, weather = fig.subplots(2, 2).ravel()
            ax.axis('off')
            ax.set_title(f'{key} model comparison · {UNITS[key]}')
            ax.text(0, .93, fill(f"Selected: {report['selected']}. {report['evaluation_note']}", 61), va='top', fontsize=9)
            keys = ['validation_mae', 'mae', 'mse', 'rmse', 'r2']
            cells = [[r['name']] + ['—' if r[k] is None else f'{r[k]:.3f}' for k in keys] for r in report['models']]
            tbl = ax.table(cellText=cells, colLabels=['Model', 'CV MAE', 'Test MAE', 'MSE', 'RMSE', 'R²'],
                           colWidths=[.30, .14, .14, .14, .14, .14], bbox=[0, .20, 1, .48])
            tbl.auto_set_font_size(False)
            tbl.set_fontsize(8)
            if report.get('note'):
                ax.text(0, .15, fill(report['note'], 95), va='top', fontsize=8, color='#8a4b00')
            hist.hist(data[target].dropna(), bins=30, color='#146857')
            hist.set(title=f'{key} distribution (fit period)', xlabel=UNITS[key], ylabel='Count')
            bins = data.groupby('hour')[target].mean().reindex(range(24))
            hourly.plot(bins.index, bins, marker='o', color='#146857')
            hourly.set(title='Fit-period mean by hour', xlabel='Archive hour', ylabel=UNITS[key])
            weather.scatter(data['T'], data[target], s=7, alpha=.25)
            weather.set(title='Fit-period concentration vs temperature', xlabel='Temperature (°C)', ylabel=UNITS[key])
            pdf.savefig(fig)


def predict_cli(pollutant):
    # Use the same validation and PDF output as the dashboard, without inserting a MySQL record.
    from app import PredictionRequest, assessment_pdf, compute_prediction, require_model
    model = require_model(pollutant)
    timestamp = input('Reading time (DD-MM-YYYY HH:MM; blank = now): ').strip() or None
    features = {}
    for name in model['sensor_inputs']:
        required = name == model['required_sensor']
        text = input(f'{name} ({"required" if required else "Enter to skip"}): ').strip()
        if text:
            features[name] = float(text.replace(',', '.'))
    request = PredictionRequest(pollutant=pollutant, timestamp=timestamp, features=features)
    result = compute_prediction(request)
    request.timestamp = result['timestamp']
    print(f"{pollutant}: {result['value']} {result['unit']} — {result['status']}")
    if result.get('error_band') is not None:
        print(f"Reference {result['reference_mg_m3']} mg/m³; model error band ±{result['error_band']} mg/m³.")
    if result.get('note'):
        print(result['note'])
    (ROOT / 'prediction_report.pdf').write_bytes(assessment_pdf(request).body)
    print('Saved prediction_report.pdf.')


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--predict', choices=TARGETS, help='Use an already trained model to generate a CLI prediction PDF.')
    parser.add_argument('--no-time-features', action='store_true',
                        help='Train from sensor and weather inputs only, for sites outside the archive location.')
    args = parser.parse_args()
    if args.predict:
        from fastapi import HTTPException
        try:
            predict_cli(args.predict)
        except (HTTPException, ValueError) as error:
            raise SystemExit(str(getattr(error, 'detail', error))) from None
    else:
        main(use_time=not args.no_time_features)
