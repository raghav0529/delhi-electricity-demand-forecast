"""Serve the stored predictions, scores and analysis, and start an update when asked.

    uvicorn api.main:app --port 8002
"""

import os
import sqlite3
from datetime import date
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from api import refresh

ROOT = Path(__file__).resolve().parent.parent
ANALYSIS_DIR = ROOT / "pipeline" / "sql" / "analysis"
WEB_DIR = ROOT / "web" / "dist"
MODELS = ("linear", "random_forest", "xgboost")
PARTS = ("test", "validation")
# Days after the test year: forecasts only, never scored, so they have no actual demand here.
FORECAST = "forecast"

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


def parts(db: sqlite3.Connection, among: tuple[str, ...] = PARTS) -> list[str]:
    """The periods present in the database. Table names come only from the constants above."""
    names = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    return [p for p in among if f"prediction_{p}" in names]


app = FastAPI(title="Delhi day-ahead demand forecast")

# The site loads nothing from other origins. Charts set inline styles, so those are allowed.
SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Content-Security-Policy": "default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:;"
    " object-src 'none'; base-uri 'none'; frame-ancestors 'none'",
}


@app.middleware("http")
async def add_security_headers(request: Request, call_next):
    response = await call_next(request)
    for name, value in SECURITY_HEADERS.items():
        # The API's own /docs page loads its scripts from a CDN, so it keeps all but the content policy.
        if name != "Content-Security-Policy" or not request.url.path.startswith("/docs"):
            response.headers[name] = value
    return response


@app.exception_handler(sqlite3.OperationalError)
def incomplete_database(request: Request, error: sqlite3.OperationalError) -> JSONResponse:
    return JSONResponse({"detail": "The database is not complete. Run the pipeline first."}, status_code=503)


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
        ahead = None
        if parts(db, (FORECAST,)):
            span = db.execute("SELECT MIN(day), MAX(day) FROM prediction_forecast").fetchone()
            updated = db.execute("SELECT updated FROM forecast_run").fetchone()[0]
            ahead = {"first": span[0], "last": span[1], "updated": updated} if span[0] else None
        return {"model": chosen(db), "periods": periods, "forecast": ahead}
    finally:
        db.close()


@app.get("/api/day/{day}")
def one_day(day: date) -> dict:
    db = connect()
    try:
        for part in parts(db, (*PARTS, FORECAST)):
            scored = db.execute(f"SELECT COUNT(*) FROM prediction_{part} WHERE day = ?", (day.isoformat(),))
            count = scored.fetchone()[0]
            if not count:
                continue
            actual = "NULL" if part == FORECAST else "h.mw"
            # All 24 hours, so a gap shows as a gap. "predicted" is empty where an hour was not scored.
            hours = rows(
                db,
                f"SELECT h.ts, h.hour, {actual} AS actual, p.{chosen(db)} AS predicted, p.simple FROM hourly AS h"
                f" LEFT JOIN prediction_{part} AS p ON p.ts = h.ts WHERE h.day = ? ORDER BY h.hour",
                day.isoformat(),
            )
            explain = rows(
                db,
                f"SELECT * FROM contribution_{part} WHERE ts BETWEEN ? AND ? ORDER BY ts",
                f"{day} 00:00",
                f"{day} 23:00",
            )
            holiday = db.execute("SELECT name FROM holiday WHERE day = ?", (day.isoformat(),)).fetchone()
            out = {
                "day": day.isoformat(),
                "part": part,
                "scored_hours": count,
                "complete": count == 24,
                "holiday": holiday[0] if holiday else None,
                "hours": hours,
                "predicted_peak": None,
                "actual_peak": None,
                "drivers": None,
            }
            # A peak from part of a day would mislead, so it is only given for whole days.
            if count < 24:
                return out
            peak = max(hours, key=lambda h: h["predicted"])
            at_peak = next(e for e in explain if e["ts"] == peak["ts"])
            out["predicted_peak"] = {"hour": peak["hour"], "mw": peak["predicted"]}
            if part != FORECAST:
                top = max(hours, key=lambda h: h["actual"])
                out["actual_peak"] = {"hour": top["hour"], "mw": top["actual"]}
            out["drivers"] = {
                "hour": peak["hour"],
                "base": at_peak["base"],
                "parts": [
                    {"name": name, "mw": sum(at_peak.get(c, 0) or 0 for c in columns)}
                    for name, columns in DRIVERS.items()
                ],
            }
            return out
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
            "by_season": rows(
                db,
                f"SELECT {season} AS season, {measure} FROM {table} GROUP BY season"
                " ORDER BY instr('Summer Monsoon Autumn Winter', season)",
            ),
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


@app.get("/api/refresh")
def refresh_status() -> dict:
    return refresh.status()


@app.post("/api/refresh", status_code=202)
def refresh_start() -> dict:
    """Fetch new data and forecast up to tomorrow. Runs in the background; poll GET for the outcome."""
    if not refresh.start():
        now = refresh.status()
        detail = "An update is already running." if now["state"] == "running" else "Updated a moment ago."
        raise HTTPException(429, detail, headers={"Retry-After": str(now["wait"] or 30)})
    return refresh.status()


# The built website, when there is one, so one command serves everything.
if WEB_DIR.exists():
    app.mount("/", StaticFiles(directory=WEB_DIR, html=True), name="web")
