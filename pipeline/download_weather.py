"""Download hourly Delhi weather from Open-Meteo (CC BY 4.0), one file per month.

    python pipeline/download_weather.py --end 2026-12-15

Two series:
  actual    the historical forecast archive (short lead), used as what the weather was
  forecast  "previous_day2": what was predicted two days ahead, so it already existed
            at 10:00 IST on the day before. "previous_day1" would be too late for
            afternoon hours.
"""

import argparse
import json
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, timedelta
from pathlib import Path

RAW_DIR = Path(__file__).resolve().parent.parent / "data" / "raw" / "weather"
LATITUDE, LONGITUDE = 28.61, 77.21
VARIABLES = ["temperature_2m", "relative_humidity_2m"]
SERIES = {
    "actual": ("https://historical-forecast-api.open-meteo.com/v1/forecast", "", date(2017, 12, 1)),
    "forecast": ("https://previous-runs-api.open-meteo.com/v1/forecast", "_previous_day2", date(2021, 1, 1)),
}


def month_ranges(start: date, end: date):
    while start <= end:
        following = (start.replace(day=1) + timedelta(days=32)).replace(day=1)
        yield start, min(following - timedelta(days=1), end)
        start = following


def fetch(url: str, attempts: int = 4) -> dict:
    for attempt in range(1, attempts + 1):
        try:
            with urllib.request.urlopen(url, timeout=60) as response:
                return json.load(response)["hourly"]
        except (urllib.error.URLError, TimeoutError, OSError, ValueError, KeyError):
            if attempt == attempts:
                raise
            time.sleep(10 * attempt)
    raise AssertionError("unreachable")


def fetch_series(name: str, first: date, last: date) -> dict:
    base, suffix, _ = SERIES[name]
    query = urllib.parse.urlencode(
        {
            "latitude": LATITUDE,
            "longitude": LONGITUDE,
            "hourly": ",".join(v + suffix for v in VARIABLES),
            "timezone": "Asia/Kolkata",
            "start_date": first,
            "end_date": last,
        }
    )
    return fetch(f"{base}?{query}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--end", type=date.fromisoformat, required=True)
    args = parser.parse_args()
    RAW_DIR.mkdir(parents=True, exist_ok=True)
    for name, (_, _, start) in SERIES.items():
        for first, last in month_ranges(start, args.end):
            target = RAW_DIR / f"{name}-{first:%Y-%m}.json"
            if target.exists():
                continue
            hourly = fetch_series(name, first, last)
            target.write_text(json.dumps(hourly))
            print(name, f"{first:%Y-%m}", flush=True)
            time.sleep(0.5)
    print("DONE")


if __name__ == "__main__":
    main()
