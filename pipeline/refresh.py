"""Fetch the newest demand and weather, and forecast up to tomorrow.

    python -m pipeline.refresh

The forecasts come from the forest that was scored on the test year, saved once in data/forest.npz, so its
measured error still describes them. They are not scored. All work happens on a copy of the database, which
replaces the real one only at the end: if anything fails, the dashboard keeps what it had.
"""

import gzip
import json
import os
import shutil
import sqlite3
import time
import urllib.error
from datetime import date, datetime, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

from pipeline import download_demand
from pipeline.download_demand import IST, save_page, saved_too_early
from pipeline.download_weather import fetch_series
from pipeline.features import add_weather, build_features, load_holidays
from pipeline.load import build_hourly, clean_day, drop_stuck, parse_page
from pipeline.train import (
    BASELINE,
    DB_PATH,
    TEST,
    TRAIN,
    VALIDATION,
    Model,
    between,
    forest_contributions,
    inputs,
    load_rows,
    tree_arrays,
)

FOREST_PATH = DB_PATH.parent / "forest.npz"
ISSUE_HOUR = 10


def last_target(now: datetime) -> date:
    """The last day that can be forecast: tomorrow from 10:00 IST, when its inputs are complete, else today."""
    return now.date() + timedelta(days=1 if now.hour >= ISSUE_HOUR else 0)


def save_forest(db: sqlite3.Connection) -> None:
    """Fit the scored model again, check it gives the same test predictions, and save its trees."""
    best = json.loads((DB_PATH.parent / "chosen.json").read_text())["models"]
    name = min(best, key=lambda n: best[n]["mae"])
    if name != "random_forest" or best[name]["target"] != "level":
        raise SystemExit("Only a random forest that predicts the level can be saved for daily forecasts.")
    rows = load_rows(db)
    model = Model(name, best[name]["settings"], best[name]["target"])
    model.fit(between(rows, (TRAIN[0], VALIDATION[1])))
    stored = pd.read_sql(f"SELECT {name} AS p FROM prediction_test ORDER BY ts", db).p
    if not np.allclose(model.predict(between(rows, TEST), "forecast"), stored, atol=0.01):
        raise SystemExit("The refitted model does not match the one that was scored.")
    arrays = {f"{i}_{j}": a for i, tree in enumerate(tree_arrays(model.model)) for j, a in enumerate(tree)}
    partial = FOREST_PATH.with_name("forest.part.npz")
    np.savez_compressed(partial, **arrays)
    partial.replace(FOREST_PATH)


def saved_trees(path: Path = FOREST_PATH):
    """One tree at a time, so the whole forest is never in memory."""
    with np.load(path) as arrays:
        for i in range(len(arrays.files) // 6):
            yield tuple(arrays[f"{i}_{j}"] for j in range(6))


def add_demand(db: sqlite3.Connection, start: date, end: date) -> None:
    """Load each day again from its page, fetching it first if it is missing or was saved too early."""
    day = start
    while day <= end:
        path = download_demand.RAW_DIR / f"{day.isoformat()}.html.gz"
        if not path.exists() or saved_too_early(path, day):
            try:
                save_page(day)
            except (urllib.error.URLError, TimeoutError, OSError, ValueError) as error:
                # SLDC has no page for some days. They stay empty, like any other gap.
                print(f"{day} not available: {error}", flush=True)
            time.sleep(1)
        if path.exists():
            readings = parse_page(gzip.decompress(path.read_bytes()).decode("utf-8", "replace"))
            rows = clean_day(day, readings, {"duplicate_slots": 0, "out_of_range": 0})
            db.execute("DELETE FROM five_minute WHERE ts >= ? AND ts < ?", (str(day), str(day + timedelta(days=1))))
            db.executemany("INSERT INTO five_minute VALUES (?, ?)", rows)
        day += timedelta(days=1)
    drop_stuck(db)


def forecast_rows(features: pd.DataFrame, last: date) -> pd.DataFrame:
    """Hours after the test year that have the inputs every scored hour had, and a weather forecast."""
    later = features[(features.day > TEST[1]) & (features.day <= last.isoformat())]
    return later.dropna(subset=[BASELINE, "same_hour_avg", "temp_forecast"]).reset_index(drop=True)


def write_forecast(db: sqlite3.Connection, trees, last: date, now: datetime) -> pd.DataFrame:
    rows = forecast_rows(pd.read_sql("SELECT * FROM features ORDER BY ts", db), last)
    if rows.empty:
        raise SystemExit("No day after the test year has the inputs for a forecast.")
    x = inputs(rows, "forecast")
    parts = forest_contributions(trees, x)
    explain = pd.DataFrame(parts, columns=[*x.columns, "base"])
    explain.insert(0, "ts", rows.ts)
    out = rows[["ts", "day", "hour"]].copy()
    out["simple"] = rows[BASELINE]
    out["random_forest"] = parts.sum(axis=1)
    out.to_sql("prediction_forecast", db, index=False, if_exists="replace")
    explain.to_sql("contribution_forecast", db, index=False, if_exists="replace")
    updated = pd.DataFrame({"updated": [now.strftime("%Y-%m-%d %H:%M")]})
    updated.to_sql("forecast_run", db, index=False, if_exists="replace")
    return out


def swap_in(new: Path, live: Path, attempts: int = 20) -> None:
    """Replace the live file. Windows refuses while a request is reading it, so try again shortly."""
    for attempt in range(1, attempts + 1):
        try:
            os.replace(new, live)
            return
        except PermissionError:
            if attempt == attempts:
                raise
            time.sleep(0.5)


def main() -> None:
    now = datetime.now(IST)
    today, last = now.date(), last_target(now)
    if not FOREST_PATH.exists():
        print("Saving the scored model (first run only)", flush=True)
        db = sqlite3.connect(DB_PATH)
        save_forest(db)
        db.close()
    work = DB_PATH.with_name("demand.work.db")
    shutil.copyfile(DB_PATH, work)
    db = sqlite3.connect(work)
    try:
        with db:
            first = date.fromisoformat(db.execute("SELECT MIN(day) FROM hourly").fetchone()[0])
            newest = date.fromisoformat(db.execute("SELECT MAX(ts) FROM five_minute").fetchone()[0][:10])
            add_demand(db, newest, today)
            # Tomorrow needs its 24 empty hours so that its inputs can be built.
            build_hourly(db, first, today + timedelta(days=1))
            # A few earlier days again: recent "actual" weather is still being settled.
            for series in ("actual", "forecast"):
                add_weather(db, series, fetch_series(series, newest - timedelta(days=3), today + timedelta(days=1)))
            load_holidays(db, range(first.year, today.year + 2))
        build_features(db)
        with db:
            out = write_forecast(db, saved_trees(), last, now)
    finally:
        db.close()
    swap_in(work, DB_PATH)
    print(out.groupby("day").agg(hours=("hour", "size"), peak_mw=("random_forest", "max")).round().to_string())


if __name__ == "__main__":
    main()
