import json
import os
import sqlite3
from datetime import date, datetime

import numpy as np
import pandas as pd
import pytest

from pipeline.download_demand import IST, saved_too_early
from pipeline.features import build_features, load_weather
from pipeline.load import build_hourly, clean_day, drop_stuck, parse_page
from pipeline.refresh import forecast_rows, last_target, saved_trees
from pipeline.train import (
    BASELINE,
    FEATURES,
    TEST,
    TRAIN,
    VALIDATION,
    Model,
    contributions,
    forest_contributions,
    inputs,
    score,
    tree_arrays,
)

START, END = date(2025, 1, 1), date(2025, 1, 31)
TARGET = "2025-01-20"


def page(rows: str) -> str:
    """A cut-down SLDC page, with the outer layout table that once broke the parser."""
    return (
        "<table><tr><td>menu<table id='ContentPlaceHolder3_DGGridAv'>"
        "<tr><td>TIMESLOT</td><td>DELHI</td><td>BRPL</td></tr>"
        f"{rows}</table></td></tr></table>"
    )


def database(change=lambda ts, mw: mw, skip=(), weather=None) -> pd.DataFrame:
    """Features built from synthetic demand where each hour's value is unique."""
    db = sqlite3.connect(":memory:")
    db.execute("CREATE TABLE five_minute (ts TEXT PRIMARY KEY, mw REAL)")
    for index, stamp in enumerate(pd.date_range(START, "2025-01-31 23:55", freq="5min")):
        ts = stamp.strftime("%Y-%m-%d %H:%M")
        if ts[:13] not in skip:
            db.execute("INSERT INTO five_minute VALUES (?, ?)", (ts, change(ts, 1000.0 + index // 12)))
    build_hourly(db, START, END)
    db.execute("CREATE TABLE holiday (day TEXT PRIMARY KEY, name TEXT)")
    db.execute(
        "CREATE TABLE weather (ts TEXT PRIMARY KEY, temp REAL, humidity REAL,"
        " temp_forecast REAL, humidity_forecast REAL)"
    )
    if weather:
        stamps = pd.date_range(START, "2025-01-31 23:00", freq="h").strftime("%Y-%m-%d %H:%M")
        db.executemany("INSERT INTO weather VALUES (?, ?, 50, ?, 50)", [(t, *weather(t)) for t in stamps])
    build_features(db)
    return pd.read_sql("SELECT * FROM features ORDER BY ts", db).set_index("ts")


def test_parser_reads_only_the_readings_table():
    rows = "<tr><td>00:00</td><td>7222.000</td><td>1</td></tr><tr><td>00:05</td><td></td><td>1</td></tr>"
    assert parse_page(page(rows)) == [(0, 0, 7222.0), (0, 5, None)]
    assert parse_page("<table><tr><td>no grid here</td></tr></table>") == []


def test_duplicate_and_impossible_readings_are_dropped_and_counted():
    counts = {"duplicate_slots": 0, "out_of_range": 0}
    readings = [(0, 0, 4000.0), (0, 0, 4100.0), (0, 5, 0.0), (0, 10, None)]
    assert clean_day(START, readings, counts) == [("2025-01-01 00:00", 4000.0)]
    assert counts == {"duplicate_slots": 1, "out_of_range": 2}


def test_hour_needs_eight_readings_and_gaps_stay_empty():
    db = sqlite3.connect(":memory:")
    db.execute("CREATE TABLE five_minute (ts TEXT PRIMARY KEY, mw REAL)")
    for hour, count in ((0, 8), (1, 7)):
        for slot in range(count):
            db.execute("INSERT INTO five_minute VALUES (?, 3000)", (f"2025-01-01 {hour:02d}:{slot * 5:02d}",))
    build_hourly(db, START, START)
    rows = db.execute("SELECT ts, mw, readings FROM hourly ORDER BY ts").fetchall()
    assert len(rows) == 24
    assert rows[0] == ("2025-01-01 00:00", 3000.0, 8)
    assert rows[1] == ("2025-01-01 01:00", None, 7)
    assert rows[2] == ("2025-01-01 02:00", None, 0)


def test_lags_point_at_the_right_hour():
    f = database()

    def mw(ts):
        return f.loc[ts, "mw"]

    early, late = f.loc[f"{TARGET} 09:00"], f.loc[f"{TARGET} 10:00"]
    assert early.lag_recent == mw("2025-01-19 09:00") and early.lag_recent_days == 1
    assert late.lag_recent == mw("2025-01-18 10:00") and late.lag_recent_days == 2
    assert late.lag_week == mw("2025-01-13 10:00")
    assert early.same_hour_avg == pytest.approx(sum(mw(f"2025-01-{d} 09:00") for d in range(13, 20)) / 7)
    assert late.same_hour_avg == pytest.approx(sum(mw(f"2025-01-{d} 10:00") for d in range(12, 19)) / 7)
    issue_day = f.loc["2025-01-18 10:00":"2025-01-19 09:00", "mw"]
    assert early.day_avg == pytest.approx(issue_day.mean())


def test_nothing_after_the_issue_time_changes_the_inputs():
    """The leakage test: rewrite all demand from 10:00 on D-1 and compare day D's inputs."""
    before = database()
    after = database(change=lambda ts, mw: mw + 5000 if ts >= "2025-01-19 10:00" else mw)
    inputs = ["lag_week", "lag_recent", "same_hour_avg", "day_avg", "week_avg"]
    pd.testing.assert_frame_equal(
        before.loc[before.day == TARGET, inputs], after.loc[after.day == TARGET, inputs]
    )
    # And the last complete hour does count, so the test above is not passing by accident.
    nudged = database(change=lambda ts, mw: mw + 500 if ts.startswith("2025-01-19 09") else mw)
    assert nudged.loc[f"{TARGET} 12:00", "day_avg"] > before.loc[f"{TARGET} 12:00", "day_avg"]


def test_a_missing_hour_does_not_shift_later_lags():
    f = database(skip={"2025-01-13 10"})
    assert pd.isna(f.loc[f"{TARGET} 10:00", "lag_week"])
    assert f.loc[f"{TARGET} 11:00", "lag_week"] == f.loc["2025-01-13 11:00", "mw"]
    assert len(f) == 31 * 24


def test_splits_are_in_time_order_and_do_not_overlap():
    assert TRAIN[0] < TRAIN[1] < VALIDATION[0] < VALIDATION[1] < TEST[0] < TEST[1]


def test_scores_on_a_known_case():
    rows = pd.DataFrame({"day": ["d"] * 24, "hour": range(24), "mw": [100.0] * 23 + [200.0]})
    predicted = rows.mw.to_numpy().copy()
    predicted[23] = 180.0
    result = score(rows, predicted)
    assert result["mae_mw"] == pytest.approx(20 / 24)
    assert result["mape_pct"] == pytest.approx(10 / 24)
    assert result["peak_mae_mw"] == 20 and result["peak_hour_mae"] == 0


def test_stuck_meter_runs_are_dropped_even_across_midnight():
    db = sqlite3.connect(":memory:")
    db.execute("CREATE TABLE five_minute (ts TEXT PRIMARY KEY, mw REAL)")
    stuck = ["2025-01-01 23:45", "2025-01-01 23:50", "2025-01-01 23:55"]
    stuck += ["2025-01-02 00:00", "2025-01-02 00:05", "2025-01-02 00:10"]
    db.executemany("INSERT INTO five_minute VALUES (?, 4000)", [(t,) for t in stuck])
    short = [(f"2025-01-02 01:{m:02d}", 3000) for m in (0, 5, 10, 15, 20)]
    db.executemany("INSERT INTO five_minute VALUES (?, ?)", short)
    assert drop_stuck(db) == 6
    assert db.execute("SELECT COUNT(*) FROM five_minute").fetchone()[0] == 5


def test_scoring_uses_the_two_day_forecast_and_drops_the_faulty_years(tmp_path):
    times = ["2023-06-01T12:00", "2025-06-01T12:00"]
    for series, suffix, value in (("actual", "", 30), ("forecast", "_previous_day2", 40)):
        data = {"time": times, "temperature_2m" + suffix: [value] * 2, "relative_humidity_2m" + suffix: [50] * 2}
        data["temperature_2m_previous_day1"] = [99, 99]
        (tmp_path / f"{series}-x.json").write_text(json.dumps(data))
    db = sqlite3.connect(":memory:")
    load_weather(db, tmp_path)
    rows = db.execute("SELECT temp, temp_forecast FROM weather ORDER BY ts").fetchall()
    assert rows == [(30, None), (30, 40)]


def test_model_inputs_hold_no_answer_and_take_the_asked_weather():
    rows = pd.DataFrame({name: [1.0] for name in [*FEATURES, "mw"]})
    rows["temp_forecast"], rows["humidity_forecast"], rows["temp_max_forecast"] = 7.0, 8.0, 9.0
    assert "mw" not in FEATURES and BASELINE == "lag_week"
    assert list(inputs(rows, "forecast")[["temp", "humidity", "temp_max"]].iloc[0]) == [7.0, 8.0, 9.0]
    assert inputs(rows, "actual").temp.iloc[0] == 1.0
    assert "mw" not in inputs(rows, "actual").columns and "mw" not in inputs(rows, "forecast").columns
    assert not {"temp", "humidity", "temp_max", "mw"} & set(inputs(rows, "none").columns)


def test_peak_hour_error_counts_hours():
    rows = pd.DataFrame({"day": ["d"] * 24, "hour": range(24), "mw": [100.0] * 20 + [200.0] + [100.0] * 3})
    predicted = [100.0] * 17 + [200.0] + [100.0] * 6
    result = score(rows, pd.Series(predicted).to_numpy())
    assert result["peak_hour_mae"] == 3 and result["peak_hour_within_1_pct"] == 0


def test_forecast_bias_is_removed_using_only_days_complete_at_issue():
    def warm(ts):
        return 20.0, 23.0

    f = database(weather=warm)
    assert f.loc[f"{TARGET} 12:00", "temp_forecast"] == pytest.approx(20.0)
    # Rewriting what the weather turned out to be from D-1 on must not change day D's inputs.
    changed = database(weather=lambda t: (35.0, 23.0) if t >= "2025-01-19" else warm(t))
    assert changed.loc[f"{TARGET} 12:00", "temp_forecast"] == pytest.approx(20.0)
    nudged = database(weather=lambda t: (35.0, 23.0) if t.startswith("2025-01-18") else warm(t))
    assert nudged.loc[f"{TARGET} 12:00", "temp_forecast"] > 20.0


@pytest.mark.parametrize("name", ["linear", "random_forest", "xgboost"])
def test_contributions_add_up_to_the_prediction(name):
    rng = np.random.default_rng(0)
    rows = pd.DataFrame({c: rng.uniform(1, 10, 300).round() for c in [*FEATURES, "mw"]})
    rows["temp_forecast"], rows["humidity_forecast"], rows["temp_max_forecast"] = rows.temp, 50.0, rows.temp_max
    rows["mw"] = 1000 + 10 * rows.lag_week + rows.hour
    # Gaps, as in the real data: they must follow the same branches as in prediction.
    rows.loc[::4, "lag_recent"] = np.nan
    rows.loc[::7, ["temp", "temp_forecast"]] = np.nan
    rows["ts"] = [str(i) for i in range(len(rows))]
    settings = {} if name == "linear" else {"n_estimators": 5} if name == "xgboost" else {"min_samples_leaf": 5}
    model = Model(name, settings, "level").fit(rows)
    parts = contributions(model, rows).drop(columns="ts")
    assert parts.sum(axis=1).to_numpy() == pytest.approx(model.predict(rows, "forecast"), rel=1e-3)


def test_a_page_saved_before_its_day_ended_is_fetched_again(tmp_path):
    page = tmp_path / "2025-01-01.html.gz"
    page.touch()
    for saved, early in ((datetime(2025, 1, 1, 20, tzinfo=IST), True), (datetime(2025, 1, 2, 0, 5, tzinfo=IST), False)):
        os.utime(page, (saved.timestamp(), saved.timestamp()))
        assert saved_too_early(page, date(2025, 1, 1)) is early


def test_tomorrow_is_forecast_only_from_ten_in_india():
    assert last_target(datetime(2026, 12, 19, 9, 59, tzinfo=IST)) == date(2026, 12, 19)
    assert last_target(datetime(2026, 12, 19, 10, 0, tzinfo=IST)) == date(2026, 12, 20)


def test_forecast_rows_start_after_the_test_year_and_need_their_inputs():
    days = [TEST[1], "2026-12-01", "2026-12-02", "2026-12-03"]
    f = pd.DataFrame({"day": days, "lag_week": [1.0, 1, None, 1], "same_hour_avg": 1.0, "temp_forecast": 1.0})
    assert list(forecast_rows(f, date(2026, 12, 2)).day) == ["2026-12-01"]
    assert list(forecast_rows(f, date(2026, 12, 3)).day) == ["2026-12-01", "2026-12-03"]


def test_the_saved_forest_predicts_the_same(tmp_path):
    rng = np.random.default_rng(0)
    rows = pd.DataFrame({c: rng.uniform(1, 10, 200).round() for c in [*FEATURES, "mw"]})
    rows["temp_forecast"], rows["humidity_forecast"], rows["temp_max_forecast"] = rows.temp, 50.0, rows.temp_max
    rows.loc[::5, "lag_recent"] = np.nan
    model = Model("random_forest", {"min_samples_leaf": 5}, "level").fit(rows)
    arrays = {f"{i}_{j}": a for i, tree in enumerate(tree_arrays(model.model)) for j, a in enumerate(tree)}
    np.savez_compressed(tmp_path / "forest.npz", **arrays)
    parts = forest_contributions(saved_trees(tmp_path / "forest.npz"), inputs(rows, "forecast"))
    assert parts.sum(axis=1) == pytest.approx(model.predict(rows, "forecast"))
