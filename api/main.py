"""Serve the stored predictions, scores and analysis. Read only.

    uvicorn api.main:app --port 8002
"""

import os
import sqlite3
from datetime import date
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.staticfiles import StaticFiles

ROOT = Path(__file__).resolve().parent.parent
ANALYSIS_DIR = ROOT / "pipeline" / "sql" / "analysis"
WEB_DIR = ROOT / "web" / "dist"
MODELS = ("linear", "random_forest", "xgboost")
PARTS = ("test", "validation")

# Model columns grouped into words a reader understands.
DRIVERS = {
    "Recent demand": ["lag_week", "lag_recent", "same_hour_avg", "day_avg", "week_avg", "lag_recent_days"],
    "Weather forecast": ["temp", "humidity", "temp_max"],
    "Time of day": ["hour"],
    "Day and season": ["weekday", "month", "holiday"],
}


def connect() -> sqlite3.Connection:
    path = Path(os.environ.get("DEMAND_DB", ROOT / "data" / "demand.db"))
    if not path.exists():
        raise HTTPException(503, "No database. Run the pipeline first.")
    db = sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    return db


def rows(db: sqlite3.Connection, query: str, *values) -> list[dict]:
    return [dict(row) for row in db.execute(query, values)]


def chosen(db: sqlite3.Connection) -> str:
    """The model that won validation. It names a column, so only known names are accepted."""
    name = db.execute("SELECT model FROM chosen_model").fetchone()[0]
    if name not in MODELS:
        raise HTTPException(500, "Unknown model in the database.")
    return name


def parts(db: sqlite3.Connection) -> list[str]:
    """The scored periods present in the database. Table names come only from PARTS."""
    names = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    return [p for p in PARTS if f"prediction_{p}" in names]


app = FastAPI(title="Delhi day-ahead demand forecast")


@app.get("/api/summary")
def summary() -> dict:
    db = connect()
    try:
        available = parts(db)
        if not available:
            raise HTTPException(503, "No predictions yet. Run pipeline/train.py.")
        periods = []
        for part in available:
            span = db.execute(f"SELECT MIN(day), MAX(day) FROM prediction_{part}").fetchone()
            periods.append(
                {"part": part, "first": span[0], "last": span[1], "scores": rows(db, f"SELECT * FROM score_{part}")}
            )
        return {"model": chosen(db), "periods": periods}
    finally:
        db.close()


@app.get("/api/day/{day}")
def one_day(day: date) -> dict:
    db = connect()
    try:
        for part in parts(db):
            hours = rows(
                db,
                f"SELECT ts, hour, actual, {chosen(db)} AS predicted, simple FROM prediction_{part}"
                " WHERE day = ? ORDER BY hour",
                day.isoformat(),
            )
            if not hours:
                continue
            explain = rows(
                db,
                f"SELECT * FROM contribution_{part} WHERE ts BETWEEN ? AND ? ORDER BY ts",
                f"{day} 00:00",
                f"{day} 23:00",
            )
            peak = max(hours, key=lambda h: h["predicted"])
            at_peak = next(e for e in explain if e["ts"] == peak["ts"])
            holiday = db.execute("SELECT name FROM holiday WHERE day = ?", (day.isoformat(),)).fetchone()
            return {
                "day": day.isoformat(),
                "part": part,
                "complete": len(hours) == 24,
                "holiday": holiday[0] if holiday else None,
                "hours": hours,
                "predicted_peak": {"hour": peak["hour"], "mw": peak["predicted"]},
                "actual_peak": max(({"hour": h["hour"], "mw": h["actual"]} for h in hours), key=lambda p: p["mw"]),
                "drivers": {
                    "hour": peak["hour"],
                    "base": at_peak["base"],
                    "parts": [
                        {"name": name, "mw": sum(at_peak.get(c, 0) or 0 for c in columns)}
                        for name, columns in DRIVERS.items()
                    ],
                },
            }
        raise HTTPException(404, "No prediction for that date.")
    finally:
        db.close()


@app.get("/api/errors")
def errors() -> dict:
    """Average miss by hour and by season for the newest scored period."""
    db = connect()
    try:
        available = parts(db)
        if not available:
            raise HTTPException(503, "No predictions yet.")
        table = f"prediction_{available[0]}"
        measure = f"AVG(ABS({chosen(db)} - actual)) AS model, AVG(ABS(simple - actual)) AS simple"
        season = (
            "CASE WHEN substr(day, 6, 2) IN ('12','01','02') THEN 'Winter'"
            " WHEN substr(day, 6, 2) IN ('03','04','05','06') THEN 'Summer'"
            " WHEN substr(day, 6, 2) IN ('07','08','09') THEN 'Monsoon' ELSE 'Autumn' END"
        )
        return {
            "part": available[0],
            "by_hour": rows(db, f"SELECT hour, {measure} FROM {table} GROUP BY hour ORDER BY hour"),
            "by_season": rows(db, f"SELECT {season} AS season, {measure} FROM {table} GROUP BY season"),
        }
    finally:
        db.close()


@app.get("/api/analysis")
def analysis() -> dict:
    db = connect()
    try:
        return {path.stem: rows(db, path.read_text(encoding="utf-8")) for path in sorted(ANALYSIS_DIR.glob("*.sql"))}
    finally:
        db.close()


# The built website, when there is one, so one command serves everything.
if WEB_DIR.exists():
    app.mount("/", StaticFiles(directory=WEB_DIR, html=True), name="web")
