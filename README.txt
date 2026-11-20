ATMOS AIR QUALITY PROJECT - DEPLOYMENT FILES

This folder is prepared for deployment on Render.
Main application: app.py
Model file required by app.py: air_quality_model.joblib
Dataset required by app.py: AirQualityUCI_Standard.csv
Website files: index.html, style.css, script.js
Other supporting files: metrics.json, training_report.pdf

Render settings:
Build Command: pip install -r requirements.txt
Start Command: uvicorn app:app --host 0.0.0.0 --port $PORT
