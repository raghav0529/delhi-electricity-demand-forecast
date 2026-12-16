# Delhi electricity demand: day-ahead forecast

Forecasts Delhi's electricity demand for each hour of the next day, using only what is known at
10:00 IST the day before, and compares it with what was actually used.

Work in progress. Results will be added after the final test run.

## Data

- Demand: [Delhi SLDC](https://www.delhisldc.org) 5-minute readings, averaged to hourly here. The raw data is
  not redistributed; `pipeline/download_demand.py` fetches it.
- Weather: [Open-Meteo](https://open-meteo.com) (CC BY 4.0).
- Holidays: the Python `holidays` package (India, Delhi).

## Run

Python 3.10.

```
python -m venv .venv
.venv\Scripts\pip install -r requirements-dev.txt
.venv\Scripts\python pipeline/download_demand.py --start 2017-12-31 --end 2026-12-15
.venv\Scripts\python pipeline/download_weather.py --end 2026-12-15
.venv\Scripts\python pipeline/load.py
.venv\Scripts\python pipeline/features.py
.venv\Scripts\python pipeline/train.py
.venv\Scripts\python -m pytest
```
