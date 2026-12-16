"""Load weather and holidays into the database and build the model inputs.

    python pipeline/features.py
"""

import json
import sqlite3
from datetime import date
from pathlib import Path

import holidays

ROOT = Path(__file__).resolve().parent.parent
DB_PATH = ROOT / "data" / "demand.db"
WEATHER_DIR = ROOT / "data" / "raw" / "weather"
SQL_PATH = Path(__file__).resolve().parent / "sql" / "features.sql"


# Before this, the archived forecasts run several degrees hotter than the actual series every month
# and carry no humidity, so they are not used.
FORECAST_FROM = "2024-01-21"


def load_weather(db: sqlite3.Connection, folder: Path = WEATHER_DIR) -> None:
    db.execute("DROP TABLE IF EXISTS weather")
    db.execute(
        "CREATE TABLE weather (ts TEXT PRIMARY KEY, temp REAL, humidity REAL,"
        " temp_forecast REAL, humidity_forecast REAL)"
    )
    for series, columns, suffix in (
        ("actual", ("temp", "humidity"), ""),
        ("forecast", ("temp_forecast", "humidity_forecast"), "_previous_day2"),
    ):
        for path in sorted(folder.glob(f"{series}-*.json")):
            hourly = json.loads(path.read_text())
            rows = zip(
                (t.replace("T", " ") for t in hourly["time"]),
                hourly["temperature_2m" + suffix],
                hourly["relative_humidity_2m" + suffix],
            )
            db.executemany(
                f"INSERT INTO weather (ts, {columns[0]}, {columns[1]}) VALUES (?, ?, ?)"
                f" ON CONFLICT (ts) DO UPDATE SET {columns[0]} = excluded.{columns[0]},"
                f" {columns[1]} = excluded.{columns[1]}",
                rows,
            )
    db.execute(
        "UPDATE weather SET temp_forecast = NULL, humidity_forecast = NULL WHERE ts < ?", (FORECAST_FROM,)
    )


def load_holidays(db: sqlite3.Connection, years: range) -> None:
    """Delhi's public holidays. They are announced in advance, so using them is fair."""
    db.execute("DROP TABLE IF EXISTS holiday")
    db.execute("CREATE TABLE holiday (day TEXT PRIMARY KEY, name TEXT)")
    calendar = holidays.country_holidays("IN", subdiv="DL", years=years)
    db.executemany(
        "INSERT INTO holiday VALUES (?, ?)",
        ((day.isoformat(), name) for day, name in sorted(calendar.items())),
    )


def build_features(db: sqlite3.Connection) -> None:
    db.executescript(SQL_PATH.read_text(encoding="utf-8"))


def main() -> None:
    db = sqlite3.connect(DB_PATH)
    with db:
        load_weather(db)
        load_holidays(db, range(2017, date.today().year + 1))
        build_features(db)
    print("feature rows:", db.execute("SELECT COUNT(*) FROM features").fetchone()[0])
    db.close()


if __name__ == "__main__":
    main()
