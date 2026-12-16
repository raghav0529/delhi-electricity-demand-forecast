# Delhi electricity demand: day-ahead forecast

Forecasts Delhi's electricity demand for each of the 24 hours of the next day, using only what is known at
10:00 IST the day before, and compares it with what was actually used.

![Dashboard on a laptop](docs/dashboard-laptop.png)

## Results

Test year: 1 December 2025 to 30 November 2026, scored once, after all choices were made on the year before.
7,909 of its 8,760 hours were scored: 448 have no demand reading and 403 lack an earlier value the
forecast or the simple rule needs. Peak errors use the 282 days with all 24 hours scored.

| Model (with forecast weather) | MAE (MW) | MAPE | Daily peak miss (MW) |
|---|---|---|---|
| Simple rule: same hour last week | 505 | 10.64% | 598 |
| Linear regression | 284 | 6.07% | 368 |
| **Random forest** (chosen on validation) | **256** | **5.22%** | **405** |
| XGBoost | 262 | 5.37% | 378 |

- The chosen model's average error is 49% lower than the simple rule's. On the validation year it was 44%
  lower (218 MW against 391 MW).
- It is not best at everything: linear regression and XGBoost miss the daily peak by less.
- It is no better than the simple rule at finding the peak hour: off by 3.7 hours on average against 3.8, and
  within one hour on 64% of days against 65%.
- Without any weather the random forest scores 269 MW; with the weather that actually happened, 238 MW.
- All three models predict low on the test year, by 131 to 175 MW on average. I have not isolated why.

## What the data shows

- April 2020, under the national lockdown, averaged 2,281 MW against 3,748 MW in April 2019: 39% lower.
- Demand rises slowly with temperature up to about 22 °C, then steeply: about 3,000 MW at 18 °C, 3,300 MW at
  22 °C, 4,600 MW at 28 °C and 6,400 MW at 42 °C (averages over 2 °C bands).
- Winter peaks in the morning (10:00), summer and monsoon in mid-afternoon (15:00).
- The highest hourly average in the data is 8,653 MW, on 29 June 2026 at 15:00.

## How it works

1. `pipeline/download_demand.py` saves one page a day of 5-minute readings from Delhi SLDC.
2. `pipeline/load.py` parses them into SQLite and averages them into hours. An hour with fewer than 8 of its 12
   readings stays empty, and runs of 6 or more identical readings are dropped as a stuck meter.
3. `pipeline/sql/features.sql` builds the model inputs with window functions: same hour last week, the latest
   complete same hour (D-1 for hours 00 to 09, else D-2), recent averages, calendar, holidays and weather.
4. `pipeline/train.py` compares linear regression, random forest and XGBoost, split by time:

   | Part | Dates |
   |---|---|
   | Train | 2018-01-01 to 2024-11-30 |
   | Validation | 2024-12-01 to 2025-11-30 |
   | Test | 2025-12-01 to 2026-11-30 |

5. `api/` (FastAPI) serves predictions, scores and the SQL analysis in `pipeline/sql/analysis/`; `web/`
   (React) shows them, including how much each group of inputs moved the peak-hour forecast.

The "Update forecasts" button on the dashboard runs `pipeline/refresh.py`: it fetches the newest demand and
weather and forecasts every day from 1 December 2026 up to tomorrow (up to today before 10:00 IST, when
tomorrow's inputs are not complete). It uses the model that was scored on the test year, without retraining.
These days are forecasts only and are not part of the scores above.

The weather forecast used is the one made 48 hours before each hour (Open-Meteo `previous_day2`). It drifts warm or cool for weeks,
so its own average miss over the 30 days ending on D-2 is subtracted first. This step was chosen on the
validation year.

## Limits

- It is demand met (measured load). Load shedding is not added back.
- Hourly values are averages computed here, not an official hourly series; a "peak" is the highest hourly average.
- 3.1% of hours are missing and are not filled. SLDC has no page for 6 January 2024 and 7 May 2019.
- Models train on "actual" weather from Open-Meteo's short-lead archive, which is model output, not station readings.
- Archived forecasts before 21 January 2024 run several degrees hot and are not used. Open-Meteo archived most
  weather models only from January 2024; before that the temperature comes from GFS alone.
- It looks one day ahead, not further: the inputs need demand up to 10:00 the day before.
- It updates when the button is pressed, not by itself, and the model is not retrained as new data arrives.

## Data

- Demand: [Delhi SLDC](https://www.delhisldc.org). Not redistributed here.
- Weather: [Open-Meteo](https://open-meteo.com) (CC BY 4.0).
- Holidays: the Python `holidays` package (India, Delhi).

## Run

Python 3.10 and Node 22.12 or newer. The demand download takes about two hours and resumes if stopped.

```
python -m venv .venv
.venv\Scripts\pip install -r requirements-dev.txt
.venv\Scripts\python pipeline/download_demand.py --start 2017-12-31 --end 2026-12-15
.venv\Scripts\python pipeline/download_weather.py --end 2026-12-15
.venv\Scripts\python pipeline/load.py
.venv\Scripts\python pipeline/features.py
.venv\Scripts\python pipeline/train.py
.venv\Scripts\python pipeline/train.py --test
.venv\Scripts\python -m pipeline.refresh
.venv\Scripts\python -m pytest
.venv\Scripts\python -m ruff check .
cd web
npm ci
npm run build
cd ..
.venv\Scripts\python -m uvicorn api.main:app --port 8002
```

Then open http://127.0.0.1:8002.
