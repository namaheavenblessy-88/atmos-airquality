import json
import warnings
from pathlib import Path
from matplotlib.backends.backend_pdf import PdfPages

import sys
import joblib
import matplotlib
if 'ipykernel' not in sys.modules:   # plain script: no Tk windows, no shutdown noise
    matplotlib.use('Agg')
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
import seaborn as sns
import sys
import joblib
import matplotlib
if 'ipykernel' not in sys.modules:   # plain script: no Tk windows, no shutdown noise
    matplotlib.use('Agg')
import matplotlib.pyplot as plt
import warnings
from matplotlib.backends.backend_pdf import PdfPages

import joblib
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
import seaborn as sns
from sklearn.ensemble import ExtraTreesRegressor, GradientBoostingRegressor, RandomForestRegressor
from sklearn.impute import SimpleImputer
from sklearn.linear_model import LinearRegression
from sklearn.metrics import mean_absolute_error, mean_squared_error, r2_score
from sklearn.pipeline import Pipeline

warnings.filterwarnings("ignore")

# 1. LOAD DATASET

df = pd.read_csv("AirQualityUCI_Standard.csv")
eda_figures = []
print("\nFIRST FIVE ROWS\n", df.head())
print("\nLAST FIVE ROWS\n", df.tail())
print("\nDATASET SHAPE\n", df.shape)
print("\nCOLUMNS\n", df.columns)
print("\nDATA INFORMATION")
df.info()
print("\nDESCRIPTIVE STATISTICS\n", df.describe())

# 2. DATA CLEANING

df.dropna(how="all", inplace=True)
df.drop(columns=["Unnamed: 15", "Unnamed: 16"], inplace=True, errors="ignore")
for col in df.columns:
    if col not in ["Date", "Time"]:
        df[col] = pd.to_numeric(df[col], errors="coerce")
df.replace([-200, np.inf, -np.inf], np.nan, inplace=True)
print("\nMISSING VALUES\n", df.isnull().sum())

# 3. MISSING VALUE VISUALIZATION

plt.figure(figsize=(12, 6))
df.isnull().sum().plot(kind="bar")
plt.title("Missing Values")
plt.xlabel("Columns")
plt.ylabel("Missing Count")
plt.tight_layout()
eda_figures.append(plt.gcf())
plt.show()

# 4. FEATURE ENGINEERING

df["Time"] = df["Time"].astype(str).str.replace(".", ":", regex=False)
date_text = df["Date"].astype(str).str.strip().str.replace("/", "-", regex=False)
combined = date_text + " " + df["Time"].str.strip()
df["datetime"] = pd.to_datetime(combined, format="%d-%m-%Y %H:%M:%S", errors="coerce")
df["datetime"] = df["datetime"].fillna(pd.to_datetime(combined, format="%Y-%m-%d %H:%M:%S", errors="coerce"))
print("\nINVALID DATETIME VALUES\n", df["datetime"].isnull().sum())
df.dropna(subset=["datetime"], inplace=True)
original_rows = len(df)
comparison_columns = [col for col in df.columns if col not in ["Date", "Time"]]
df.drop_duplicates(subset=comparison_columns, inplace=True)
print("Exact duplicate rows removed:", original_rows - len(df))
conflicting = df["datetime"].duplicated(keep=False)
print("Rows removed at conflicting timestamps:", conflicting.sum())
df = df.loc[~conflicting].copy()
if df.empty:
    raise ValueError("No usable timestamps. Check the CSV Date and Time columns.")
df.sort_values("datetime", inplace=True)
df["hour"] = df["datetime"].dt.hour
df["day"] = df["datetime"].dt.day
df["month"] = df["datetime"].dt.month
df["dayofweek"] = df["datetime"].dt.dayofweek
print("\nFEATURE ENGINEERING OUTPUT\n", df.head())

TARGET = "CO(GT)"
CO_SENSOR = "PT08.S1(CO)"
for required_column in [TARGET, CO_SENSOR]:
    if required_column not in df.columns:
        raise ValueError(f"Missing required CSV column: {required_column}")
df[TARGET] = df[TARGET].where(df[TARGET].ge(0))
sensors = [CO_SENSOR, "PT08.S2(NMHC)", "PT08.S3(NOx)", "PT08.S4(NO2)", "PT08.S5(O3)"]
for col in sensors:
    if col in df.columns:
        df[col] = df[col].where(df[col].gt(0))
train_end = int(len(df) * 0.60)
validation_end = int(len(df) * 0.80)
eda_df = df.iloc[:train_end]
if eda_df[TARGET].notna().sum() < 2:
    raise ValueError("At least two measured CO rows are needed in the training period.")

# 5. DESCRIPTIVE STATISTICS

print("\nDESCRIPTIVE STATISTICS\n", df.describe())

# 6. HISTOGRAM

eda_df.select_dtypes(include=np.number).hist(figsize=(15, 10), bins=30)
plt.tight_layout()
eda_figures.append(plt.gcf())
plt.show()

# 7. CORRELATION HEATMAP

plt.figure(figsize=(14, 10))
sns.heatmap(eda_df.select_dtypes(include=np.number).corr(), annot=True, cmap="coolwarm")
plt.title("Correlation Heatmap")
plt.tight_layout()
eda_figures.append(plt.gcf())
plt.show()

# 8. OUTLIER DETECTION

plt.figure(figsize=(14, 7))
sns.boxplot(data=eda_df.select_dtypes(include=np.number))
plt.xticks(rotation=90)
plt.title("Outlier Detection")
plt.tight_layout()
eda_figures.append(plt.gcf())
plt.show()

# 9. TARGET VARIABLE DISTRIBUTION

plt.figure(figsize=(8, 5))
sns.histplot(eda_df["CO(GT)"].dropna(), kde=True)
plt.title("CO(GT) Distribution")
plt.xlabel("CO Concentration")
plt.ylabel("Frequency")
eda_figures.append(plt.gcf())
plt.show()

# 9A. HOURLY POLLUTION TREND AND WEATHER RELATIONSHIPS

fig, axes = plt.subplots(1, 3, figsize=(13, 4.5), constrained_layout=True)
hourly_co = eda_df.groupby("hour")[TARGET].mean().reindex(range(24))
axes[0].plot(hourly_co.index, hourly_co, marker="o", color="#16705c")
axes[0].set(title="Mean CO by hour", xlabel="Hour (source time)", ylabel="CO (mg/m³)")
for ax, col, xlabel in zip(axes[1:], ["T", "RH"], ["Temperature (°C)", "Relative humidity (%)"]):
    if col in eda_df and eda_df[col].notna().any():
        ax.scatter(eda_df[col], eda_df[TARGET], alpha=.2, s=10)
        ax.set(xlabel=xlabel, ylabel="CO (mg/m³)")
    else:
        ax.set_title(f"{col}: no data")
        ax.set_axis_off()
eda_figures.append(fig)
plt.show()

# 10. FEATURE SELECTION

training_rows = eda_df.dropna(subset=[TARGET, CO_SENSOR])
if len(training_rows) < 2:
    raise ValueError("Training needs at least two measured CO rows with a valid CO sensor.")
sensor_inputs = [col for col in sensors + ["T", "RH", "AH"] if col in training_rows and training_rows[col].notna().any()]
features = sensor_inputs + ["hour", "day", "month", "dayofweek"]
X = df[features]
y = df[TARGET]
print("\nINDEPENDENT VARIABLES\n", X.head())
print("\nDEPENDENT VARIABLE\n", y.head())
print("\nFEATURE SHAPE\n", X.shape)
print("\nTARGET SHAPE\n", y.shape)

# 11. CHRONOLOGICAL TRAIN / VALIDATION / TEST SPLIT

train_rows = training_rows.index
val_rows = df.iloc[train_end:validation_end].dropna(subset=[TARGET, CO_SENSOR]).index
test_rows = df.iloc[validation_end:].dropna(subset=[TARGET, CO_SENSOR]).index
X_train, y_train = X.loc[train_rows], y.loc[train_rows]
X_val, y_val = X.loc[val_rows], y.loc[val_rows]
X_test, y_test = X.loc[test_rows], y.loc[test_rows]
if min(len(X_train), len(X_val), len(X_test)) < 2:
    raise ValueError("Each split needs at least two rows with measured CO and a valid CO sensor.")
print("\nTRAINING DATA:", X_train.shape)
print("VALIDATION DATA:", X_val.shape)
print("TESTING DATA:", X_test.shape)

# 12. LINEAR REGRESSION MODEL

linear_model = Pipeline([
    ("imputer", SimpleImputer(strategy="median")),
    ("model", LinearRegression()),
])
linear_model.fit(X_train, y_train)
linear_val_pred = np.maximum(linear_model.predict(X_val), 0)
print("\nLINEAR REGRESSION VALIDATION MAE\n", mean_absolute_error(y_val, linear_val_pred))

# 13. RANDOM FOREST MODEL

rf_model = Pipeline([
    ("imputer", SimpleImputer(strategy="median")),
    ("model", RandomForestRegressor(n_estimators=300, random_state=42, n_jobs=2)),
])
rf_model.fit(X_train, y_train)
rf_val_pred = np.maximum(rf_model.predict(X_val), 0)
print("\nRANDOM FOREST VALIDATION MAE\n", mean_absolute_error(y_val, rf_val_pred))

# 14. EXTRA TREES MODEL

et_model = Pipeline([
    ("imputer", SimpleImputer(strategy="median")),
    ("model", ExtraTreesRegressor(n_estimators=300, random_state=42, n_jobs=2)),
])
et_model.fit(X_train, y_train)
et_val_pred = np.maximum(et_model.predict(X_val), 0)
print("\nEXTRA TREES VALIDATION MAE\n", mean_absolute_error(y_val, et_val_pred))

# 15. GRADIENT BOOSTING MODEL

gb_model = Pipeline([
    ("imputer", SimpleImputer(strategy="median")),
    ("model", GradientBoostingRegressor(n_estimators=200, learning_rate=0.05, random_state=42)),
])
gb_model.fit(X_train, y_train)
gb_val_pred = np.maximum(gb_model.predict(X_val), 0)
print("\nGRADIENT BOOSTING VALIDATION MAE\n", mean_absolute_error(y_val, gb_val_pred))

# 16. MODEL EVALUATION

trained_models = {
    "Linear Regression": linear_model, "Random Forest": rf_model,
    "Extra Trees": et_model, "Gradient Boosting": gb_model,
}
validation_predictions = {
    "Linear Regression": linear_val_pred, "Random Forest": rf_val_pred,
    "Extra Trees": et_val_pred, "Gradient Boosting": gb_val_pred,
}
validation_mae = {name: mean_absolute_error(y_val, pred) for name, pred in validation_predictions.items()}
selected_on_validation = min(validation_mae, key=validation_mae.get)
X_refit = pd.concat([X_train, X_val])
y_refit = pd.concat([y_train, y_val])
models = {}
for name, model in trained_models.items():
    model.fit(X_refit, y_refit)
    models[name] = np.maximum(model.predict(X_test), 0)
results = []
for name, pred in models.items():
    mae = mean_absolute_error(y_test, pred)
    mse = mean_squared_error(y_test, pred)
    rmse = np.sqrt(mse)
    r2 = r2_score(y_test, pred) if y_test.nunique() > 1 else np.nan
    results.append({"Model": name, "Validation MAE": validation_mae[name], "MAE": mae, "MSE": mse, "RMSE": rmse, "R2 Score": r2})
results_df = pd.DataFrame(results).sort_values("Validation MAE", kind="stable")
print("\nMODEL EVALUATION RESULTS\n", results_df)

# 17. SELECT BEST MODEL

best_model_name = selected_on_validation
best_model = trained_models[best_model_name]
best_row = next(row for row in results if row["Model"] == best_model_name)
print("\nBEST MODEL\n", best_model_name)

# 18. SAVE BEST MODEL

model_data = {
    "model": best_model, "features": list(X.columns), "target": TARGET,
    "model_name": best_model_name, "sensor_inputs": sensor_inputs,
    "primary_min": float(X_refit[CO_SENSOR].min()), "primary_max": float(X_refit[CO_SENSOR].max()),
    # Typical error of this model, used by app.py for the "near reference" band and the assessment PDF.
    "error_band": float(validation_mae[best_model_name]),
    "test_mae": float(best_row["MAE"]), "test_rmse": float(best_row["RMSE"]),
}
joblib.dump(model_data, "air_quality_model.joblib", compress=3)
joblib.dump(trained_models, "air_quality_models.joblib", compress=3)
print("\nMODEL SAVED SUCCESSFULLY!")
print("File: air_quality_model.joblib")

# 19. SAVE MODEL PERFORMANCE FOR THE DASHBOARD

metrics_data = {
    "selected": best_model_name,
    "evaluation_note": (
        "Chronological 60% train, 20% validation, 20% final test. "
        "Lowest validation MAE selected the model; the final test was not used for selection."
    ),
    "models": [{
        "name": str(row["Model"]), "validation_mae": float(row["Validation MAE"]),
        "mae": float(row["MAE"]), "mse": float(row["MSE"]), "rmse": float(row["RMSE"]),
        "r2": float(row["R2 Score"]) if pd.notna(row["R2 Score"]) else None,
    } for _, row in results_df.iterrows()],
}
Path("metrics.json").write_text(json.dumps(metrics_data, indent=2, allow_nan=False), encoding="utf-8")
print("Metrics saved successfully!")
print("File: metrics.json")

# 20. SAVE TRAINING PDF

fig_results, ax = plt.subplots(figsize=(11, 5), constrained_layout=True)
ax.axis("off")
ax.set_title(f"Model comparison | Selected: {best_model_name}", pad=18)
comparison = results_df.round(3).astype(object)
comparison = comparison.where(comparison.notna(), "—")
table = ax.table(cellText=comparison.values, colLabels=comparison.columns,
                 colWidths=[.24, .16, .13, .13, .13, .13], cellLoc="center", loc="center")
table.auto_set_font_size(False)
table.set_fontsize(10)
table.scale(1, 1.7)
ax.text(.5, .14, f"Final test: {len(X_test)} scored rows. Selection used validation MAE only.", ha="center")
ax.text(.5, .07, "MAE and RMSE are in mg/m³. Chart data is from the initial training period.", ha="center")
with PdfPages("training_report.pdf") as pdf:
    for figure in [fig_results, *eda_figures]:
        pdf.savefig(figure)
        plt.close(figure)
print("\nTRAINING DONE: training_report.pdf, metrics.json, and Joblib models saved.")

# %% CELL 2: ENTER SENSOR READINGS AND GET AN NGO PREDICTION REPORT
import sys

import joblib
import numpy as np
import pandas as pd
import matplotlib.pyplot as plt
from matplotlib.backends.backend_pdf import PdfPages
from textwrap import fill

try:
    ROOT = Path(__file__).resolve().parent
except NameError:  # notebook cell
    ROOT = Path.cwd()


def load_co_bundle():
    """Use the same CO model as the dashboard when the multi-pollutant file exists."""
    multi = ROOT / "atmos_pollutant_models.joblib"
    if multi.is_file():
        # Load only a Joblib file that you created or trust.
        bundles = joblib.load(multi)
        if "CO" in bundles:
            return bundles["CO"]
    return joblib.load(ROOT / "air_quality_model.joblib")


def manual_report():
    # 21. USER INPUT AND PREDICTION
    model_data = load_co_bundle()
    CO_SENSOR = "PT08.S1(CO)"
    CO_LIMIT = 4.0  # CPCB one-hour ambient CO reference in mg/m³
    MANUAL_TIMESTAMP = None
    if MANUAL_TIMESTAMP is None:
        stamp = pd.Timestamp.now().floor("min")
    else:
        stamp = pd.to_datetime(MANUAL_TIMESTAMP, format="%d-%m-%Y %H:%M")
    print("Date and time used:", stamp.strftime("%d-%m-%Y %H:%M"))
    EXAMPLE_VALUES = {
        "PT08.S1(CO)": 1730, "PT08.S2(NMHC)": 1150, "PT08.S3(NOx)": 630,
        "PT08.S4(NO2)": 1350, "PT08.S5(O3)": 1350, "T": 24, "RH": 48, "AH": 1.2,
    }
    reading_source = "User-entered sensor readings — not independently verified"
    input_values = {}
    for col in model_data["sensor_inputs"]:
        example = EXAMPLE_VALUES[col]
        hint = f"e.g. {example}" if col == CO_SENSOR else f"e.g. {example}; Enter to skip"
        value = input(f"{col} ({hint}): ").strip()
        number = float(value.replace(",", ".")) if value else np.nan
        input_values[col] = number if np.isfinite(number) and number != -200 else np.nan
        if col.startswith("PT08.") and input_values[col] <= 0:
            input_values[col] = np.nan
    if "RH" in input_values and pd.notna(input_values["RH"]) and not 0 <= input_values["RH"] <= 100:
        raise ValueError("RH must be between 0 and 100 percent.")
    if "AH" in input_values and pd.notna(input_values["AH"]) and input_values["AH"] < 0:
        raise ValueError("AH cannot be negative.")
    sensor_value = input_values[CO_SENSOR]
    missing_inputs = [col for col, val in input_values.items() if col != CO_SENSOR and pd.isna(val)]
    co_prediction = None
    if pd.isna(sensor_value):
        data_note = "Primary sensor reading is missing or invalid."
    elif not model_data["primary_min"] <= sensor_value <= model_data["primary_max"]:
        data_note = "Primary sensor reading is outside the model's training range."
    else:
        input_values.update(hour=stamp.hour, day=stamp.day, month=stamp.month, dayofweek=stamp.dayofweek)
        user_df = pd.DataFrame([input_values])[model_data["features"]]
        co_prediction = max(0.0, float(model_data["model"].predict(user_df)[0]))
        data_note = "Imputed inputs: " + ", ".join(missing_inputs) if missing_inputs else "All inputs supplied."

    # 22. CO RISK SCREENING
    band = float(model_data.get("error_band") or 0.0)
    if co_prediction is None:
        risk_status = "No estimate"
    elif co_prediction > CO_LIMIT + band:
        risk_status = "Above reference"
    elif band > 0 and co_prediction >= CO_LIMIT - band:
        risk_status = "Near reference"
    else:
        risk_status = "At or below reference"

    # 23. NGO RECOMMENDATION
    if risk_status == "Above reference":
        recommendation = "Prioritize a reference CO measurement. Do not issue a public alert from the estimate alone."
    elif risk_status == "Near reference":
        recommendation = "The estimate is within the model error of the reference. Verify with a reference measurement before deciding."
    elif risk_status == "No estimate":
        recommendation = "Check the sensor and its units, or obtain a reference CO measurement."
    else:
        recommendation = "Continue monitoring. This estimate is not a safety clearance."
    prediction_text = "Not available" if co_prediction is None else f"{co_prediction:.3f} mg/m³ (provisional)"
    error_text = "Not available"
    if model_data.get("test_mae") is not None and model_data.get("test_rmse") is not None:
        error_text = f"test MAE {model_data['test_mae']:.3f}, test RMSE {model_data['test_rmse']:.3f} mg/m³"
    print("\nESTIMATED CO:", prediction_text)
    print("STATUS:", risk_status)
    if band:
        print(f"MODEL ERROR BAND: ±{band:.3f} mg/m³ around the {CO_LIMIT:g} mg/m³ reference")
    print("NGO RECOMMENDATION:", recommendation)
    if model_data.get("note"):
        print("MODEL NOTE:", model_data["note"])

    # 24. SAVE PREDICTION PDF
    figure = plt.figure(figsize=(8.3, 11.7), facecolor="#f1f7f4")
    figure.text(.1, .93, "NGO HOURLY CO REPORT", fontsize=23, weight="bold", color="#174c40")
    report_lines = [
        f"Date/time: {stamp:%d-%m-%Y %H:%M} (source time)",
        f"Model: {model_data['model_name']}",
        f"Inputs: {reading_source}",
        f"Estimated CO: {prediction_text}",
        f"Reference: {CO_LIMIT:g} mg/m³ (CPCB one-hour ambient CO)",
        f"Status: {risk_status}",
        f"Model error: {error_text}",
        f"NGO follow-up: {recommendation}",
        f"Data quality: {data_note}",
        "This is a same-hour CO estimate, not a forecast, AQI or public alert.",
    ]
    for i, line in enumerate(report_lines):
        figure.text(.1, .85 - i * .085, fill(line, width=75), fontsize=11, color="#183832")
    figure.savefig("prediction_report.pdf", format="pdf")
    plt.close(figure)
    print("PDF SAVED: prediction_report.pdf")


if sys.stdin.isatty():
    manual_report()
else:
    print("No interactive terminal: skipped the manual sensor entry. "
          "Run train.py from a terminal or notebook to enter readings.")

# 25. ADD-ON: TRAIN MODELS FOR THE MULTI-POLLUTANT DASHBOARD
# This runs after the original CO prediction report is saved.
if __name__ == "__main__":
    from train_extra_pollutants import main as train_dashboard_models
    train_dashboard_models()
