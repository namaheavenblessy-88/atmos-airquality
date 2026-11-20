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
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel

ROOT = Path(__file__).resolve().parent
MODEL_PATH = ROOT / "air_quality_model.joblib"
DATA_PATH = ROOT / "AirQualityUCI_Standard.csv"
FMT = "%d-%m-%Y %H:%M"

CO_SENSOR = "PT08.S1(CO)"
CO_LIMIT = 4.0
TIME_FEATURES = {"hour", "day", "month", "dayofweek"}
EXAMPLES = {
    CO_SENSOR: 1730, "PT08.S2(NMHC)": 1150, "PT08.S3(NOx)": 630,
    "PT08.S4(NO2)": 1350, "PT08.S5(O3)": 1350, "T": 24, "RH": 48, "AH": 1.2,
}
POLLUTANTS = {
    "CO": ("CO(GT)", "Carbon monoxide", "mg/m³"),
    "NO2": ("NO2(GT)", "Nitrogen dioxide", "µg/m³"),
    "NOx": ("NOx(GT)", "Nitrogen oxides", "ppb"),
    "Benzene": ("C6H6(GT)", "Benzene", "µg/m³"),
}
Pollutant = Literal["CO", "NO2", "NOx", "Benzene"]

app = FastAPI(title="Atmos NGO Air Quality", version="2.2")
pdf_lock = Lock()

bundle = None
model_error = None

# Only load a Joblib file you trained yourself or trust.
try:
    loaded = joblib.load(MODEL_PATH)
    keys = {"model", "features", "model_name", "target",
            "sensor_inputs", "primary_min", "primary_max"}
    if not isinstance(loaded, dict) or not keys.issubset(loaded):
        raise ValueError("Incompatible model.")
    sensors = set(loaded["sensor_inputs"])
    if CO_SENSOR not in sensors or set(loaded["features"]) != sensors | TIME_FEATURES:
        raise ValueError("Incompatible feature names.")
    bundle = loaded
except FileNotFoundError:
    model_error = "Model not found. Run the training code and restart app.py."
except Exception:
    model_error = "Could not load this model. Run the latest training code and restart app.py."


class TimeRequest(BaseModel):
    timestamp: str | None = None


class PredictionRequest(TimeRequest):
    features: dict[str, float | None]


def require_model():
    if bundle is None:
        raise HTTPException(503, model_error)
    return bundle


def static_file(filename):
    path = ROOT / filename
    if not path.is_file():
        raise HTTPException(404, f"{filename} not found.")
    return FileResponse(path)


@app.get("/")
def home():
    return static_file("index.html")


@app.get("/style.css")
def css():
    return static_file("style.css")


@app.get("/script.js")
def javascript():
    return static_file("script.js")


@app.get("/health")
def health():
    return {"model_ready": bundle is not None, "error": model_error}


@app.get("/features")
def features():
    model = require_model()
    return {
        "model_name": model["model_name"],
        "target": model["target"],
        "features": model["features"],
        "sensor_inputs": model["sensor_inputs"],
        "required_sensor": CO_SENSOR,
        "examples": EXAMPLES,
    }


@app.get("/metrics")
def metrics():
    path = ROOT / "metrics.json"
    if not path.is_file():
        return {"models": [], "message": "Run the training code to generate metrics.json."}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise HTTPException(500, "Could not read metrics.json.") from error


def parse_time(value):
    if value is None:
        return datetime.now()
    try:
        return datetime.strptime(value, FMT)
    except ValueError as error:
        raise HTTPException(422, "Timestamp format: DD-MM-YYYY HH:MM.") from error


@app.post("/predict")
def predict(request: PredictionRequest):
    model = require_model()
    expected = list(model["features"])
    unknown = sorted(set(request.features) - set(expected))
    if unknown:
        raise HTTPException(422, {"unknown_features": unknown})

    readings = {}
    for name in model["sensor_inputs"]:
        value = request.features.get(name)
        if value is not None:
            if not math.isfinite(value) or value == -200:
                raise HTTPException(422, f"{name}: use a finite number or leave it blank.")
            if name.startswith("PT08.") and value <= 0:
                value = None
        readings[name] = value

    sensor = readings[CO_SENSOR]
    if sensor is None:
        raise HTTPException(422, f"Enter a valid positive {CO_SENSOR} sensor signal.")
    if not model["primary_min"] <= sensor <= model["primary_max"]:
        raise HTTPException(422, "Primary CO sensor is outside the model's training range.")
    if readings.get("RH") is not None and not 0 <= readings["RH"] <= 100:
        raise HTTPException(422, "RH must be between 0 and 100 percent.")
    if readings.get("AH") is not None and readings["AH"] < 0:
        raise HTTPException(422, "AH cannot be negative.")

    missing = [name for name, value in readings.items() if value is None]
    stamp = parse_time(request.timestamp)
    readings.update(
        hour=stamp.hour, day=stamp.day, month=stamp.month, dayofweek=stamp.weekday()
    )

    frame = pd.DataFrame([[readings[name] for name in expected]], columns=expected, dtype=float)
    try:
        value = float(model["model"].predict(frame)[0])
    except Exception as error:
        raise HTTPException(500, "Prediction failed. Check the saved model.") from error
    if not math.isfinite(value):
        raise HTTPException(500, "The model returned an invalid prediction.")

    value = max(0.0, value)
    above = value > CO_LIMIT
    return {
        "value": round(value, 3),
        "unit": "mg/m³",
        "target": model["target"],
        "model": model["model_name"],
        "timestamp": stamp.strftime(FMT),
        "status": "Above reference" if above else "At or below reference",
        "reference_mg_m3": CO_LIMIT,
        "ngo_recommendation": (
            "Prioritize a reference CO measurement. Do not issue a public alert from the estimate alone."
            if above else "Continue monitoring. This estimate is not a safety clearance."
        ),
        "missing_optional_inputs": missing,
    }


@lru_cache(maxsize=1)
def load_history(_file_version):
    df = pd.read_csv(DATA_PATH)
    if not {"Date", "Time"}.issubset(df.columns):
        raise ValueError("Date and Time columns are required.")

    dates = df["Date"].astype(str).str.strip().str.replace("/", "-", regex=False)
    times = df["Time"].astype(str).str.strip().str.replace(".", ":", regex=False)
    text = dates + " " + times
    stamp = pd.to_datetime(text, format="%d-%m-%Y %H:%M:%S", errors="coerce")
    stamp = stamp.fillna(pd.to_datetime(text, format="%Y-%m-%d %H:%M:%S", errors="coerce"))

    result = pd.DataFrame({"timestamp": stamp})
    for key, (column, _, _) in POLLUTANTS.items():
        if column in df:
            values = pd.to_numeric(df[column], errors="coerce")
            result[key] = values.where(values.ge(0) & values.lt(float("inf")))
        else:
            result[key] = float("nan")

    result = result.dropna(subset=["timestamp"]).drop_duplicates()
    result = result.loc[~result["timestamp"].duplicated(keep=False)]
    result = result.set_index("timestamp").sort_index()
    if result.empty or not result.notna().any().any():
        raise ValueError("No usable historical readings.")
    return result


def history():
    try:
        return load_history(DATA_PATH.stat().st_mtime_ns)
    except FileNotFoundError as error:
        raise HTTPException(404, "Put AirQualityUCI_Standard.csv next to app.py.") from error
    except (OSError, ValueError) as error:
        raise HTTPException(422, "Could not load the CSV. Check its columns and date format.") from error


def rounded(value):
    return round(float(value), 3) if pd.notna(value) else None


def points(series):
    return [{"time": when.isoformat(), "value": rounded(value)}
            for when, value in series.items()]


@app.get("/monitoring/summary")
def summary():
    data = history()
    latest = []
    for key, (_, label, unit) in POLLUTANTS.items():
        observed = data[key].dropna()
        latest.append({
            "pollutant": key, "label": label, "unit": unit,
            "value": rounded(observed.iloc[-1]) if len(observed) else None,
            "time": observed.index[-1].strftime(FMT) if len(observed) else None,
        })

    co = data["CO"].dropna()
    high = co[co.gt(CO_LIMIT)]
    status = "No CO record"
    if len(co):
        status = "Above reference" if co.iloc[-1] > CO_LIMIT else "At or below reference"

    return {
        "first": data.index[0].strftime(FMT), "last": data.index[-1].strftime(FMT),
        "pollutants": latest, "co_status": status, "co_reference": CO_LIMIT,
        "co_above_count": len(high),
        "recent_high_co": [
            {"time": stamp.strftime(FMT), "value": rounded(value)}
            for stamp, value in high.tail(8).iloc[::-1].items()
        ],
    }


@app.get("/analytics")
def analytics():
    data = history()
    co = data["CO"].dropna()
    return {
        "total_rows": len(data), "valid_rows": len(co),
        "average_co": rounded(co.mean()), "minimum_co": rounded(co.min()),
        "maximum_co": rounded(co.max()),
        "monthly": [{"month": str(month), "average": rounded(value)}
                    for month, value in co.groupby(co.index.to_period("M")).mean().items()],
    }


@app.get("/monitoring/trends")
def trends(
    pollutant: Pollutant = "CO",
    resolution: Literal["hourly", "daily"] = "daily",
    day: date | None = None,
):
    data = history()
    observed = data[pollutant].dropna()
    if observed.empty:
        raise HTTPException(404, f"No measured {pollutant} data.")
    end = pd.Timestamp(day) if day is not None else observed.index[-1].normalize()
    if not data.index[0].normalize() <= end <= data.index[-1].normalize():
        raise HTTPException(422, "Select a date within the historical data period.")

    if resolution == "hourly":
        grid = pd.date_range(end, periods=24, freq="h")
        values = observed.resample("h").mean().reindex(grid)
    else:
        grid = pd.date_range(end - pd.Timedelta(days=13), periods=14, freq="D")
        values = observed.resample("D").mean().reindex(grid)

    return {"pollutant": pollutant, "unit": POLLUTANTS[pollutant][2],
            "resolution": resolution, "points": points(values)}


@app.post("/monitoring/profile")
def profile(request: TimeRequest):
    data = history()
    stamp = parse_time(request.timestamp)
    same_hour = data.loc[data.index.hour == stamp.hour]
    same_weekday = same_hour.loc[same_hour.index.dayofweek == stamp.weekday()]
    results = []

    for key, (_, label, unit) in POLLUTANTS.items():
        matched = same_weekday[key].dropna()
        basis = "same weekday and hour"
        if len(matched) < 8:
            matched = same_hour[key].dropna()
            basis = "same hour across recorded days"
        results.append({
            "label": label, "unit": unit, "samples": len(matched), "basis": basis,
            "value": rounded(matched.median()) if len(matched) >= 8 else None,
        })

    return {
        "timestamp": stamp.strftime(FMT), "pollutants": results,
        "recommendation": "Use the historical pattern to plan verified local monitoring.",
    }


@app.get("/monitoring/forecast")
def forecast(pollutant: Pollutant = "CO"):
    observed = history()[pollutant].dropna()
    if observed.empty:
        raise HTTPException(404, f"No measured {pollutant} data.")
    hourly = observed.resample("h").mean()
    if len(hourly) < 24 * 8:
        raise HTTPException(422, "Need at least eight days on the hourly timeline.")

    cutoff = hourly.index[-1]
    future = pd.date_range(cutoff + pd.Timedelta(hours=1), periods=24, freq="h")
    expanded = hourly.reindex(hourly.index.union(future))

    # Forecast uses only values from earlier days at the same hour.
    lags = pd.concat([expanded.shift(24 * days) for days in range(1, 8)], axis=1)
    predictions = lags.median(axis=1).where(lags.notna().sum(axis=1).ge(3))
    test = hourly.iloc[int(len(hourly) * 0.8):]
    errors = (test - predictions.reindex(test.index)).abs().dropna()

    return {
        "pollutant": pollutant, "unit": POLLUTANTS[pollutant][2],
        "cutoff": cutoff.strftime(FMT), "points": points(predictions.reindex(future)),
        "backtest_mae": rounded(errors.mean()), "backtest_scored": len(errors),
        "method": "Same-hour median from the preceding seven days; minimum three observations.",
    }


def make_pdf(filename, title, paragraphs):
    from matplotlib.backends.backend_pdf import PdfPages
    from matplotlib.figure import Figure

    buffer = BytesIO()
    with pdf_lock, PdfPages(buffer) as pdf:
        page = Figure(figsize=(8.27, 11.69), facecolor="#f1f7f4")
        page.text(.09, .94, "ATMOS · NGO DECISION SUPPORT", fontsize=11, color="#146857")
        page.text(.09, .88, title, fontsize=24, weight="bold", color="#173932")
        y = .80
        for heading, body in paragraphs:
            page.text(.09, y, heading, fontsize=12, weight="bold")
            y -= .033
            for line in wrap(body, width=84):
                page.text(.09, y, line, fontsize=10)
                y -= .023
            y -= .03
        pdf.savefig(page)

    return Response(
        buffer.getvalue(), media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@app.get("/reports/brief.pdf")
def brief_pdf():
    data = summary()
    paragraphs = [("Archive period", f"{data['first']} to {data['last']} (source time).")]
    for item in data["pollutants"]:
        text = f"{item['value']} {item['unit']} at {item['time']}." if item["value"] is not None else "No data."
        paragraphs.append((item["label"], text))
    paragraphs.append(("CO review", f"{data['co_above_count']} archived hourly CO readings exceeded the {CO_LIMIT:g} mg/m³ comparison reference. Verify local readings before acting. This is not live monitoring or an AQI."))
    return make_pdf("atmos-historical-brief.pdf", "Historical pollution brief", paragraphs)


@app.post("/reports/assessment.pdf")
def assessment_pdf(request: PredictionRequest):
    result = predict(request)
    return make_pdf("atmos-co-assessment.pdf", "CO screening assessment", [
        ("Reading time", result["timestamp"]),
        ("Provisional estimate", f"{result['value']} {result['unit']} | {result['model']}"),
        ("Screening status", f"{result['status']} | One-hour CO reference: {CO_LIMIT:g} mg/m³."),
        ("NGO follow-up", result["ngo_recommendation"]),
        ("Optional fields imputed", ", ".join(result["missing_optional_inputs"]) or "None."),
        ("Scope", "Same-hour estimate only. Not a forecast, overall AQI, safety clearance, or public alert."),
    ])


@app.get("/reports/training.pdf")
def training_pdf():
    return static_file("training_report.pdf")


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="127.0.0.1", port=8001)