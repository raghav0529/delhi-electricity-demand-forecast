import sqlite3
import threading
import time

import pytest
from fastapi.testclient import TestClient

from api import refresh
from api.main import app


@pytest.fixture
def client(tmp_path, monkeypatch):
    path = tmp_path / "demand.db"
    db = sqlite3.connect(path)
    with db:
        db.execute("CREATE TABLE chosen_model (model TEXT)")
        db.execute("INSERT INTO chosen_model VALUES ('random_forest')")
        db.execute("CREATE TABLE holiday (day TEXT, name TEXT)")
        db.execute("CREATE TABLE hourly (ts TEXT, day TEXT, hour INT, mw REAL)")
        for hour in range(24):
            for day in ("2025-01-01", "2025-01-02"):
                db.execute("INSERT INTO hourly VALUES (?, ?, ?, 110)", (f"{day} {hour:02d}:00", day, hour))
        db.execute("CREATE TABLE score_validation (model TEXT, mae_mw REAL)")
        db.execute(
            "CREATE TABLE prediction_validation"
            " (ts TEXT, day TEXT, hour INT, actual REAL, simple REAL, random_forest REAL)"
        )
        db.execute("CREATE TABLE contribution_validation (ts TEXT, hour REAL, temp REAL, base REAL)")
        for hour, predicted in ((0, 100.0), (1, 130.0)):
            ts = f"2025-01-01 {hour:02d}:00"
            db.execute(
                "INSERT INTO prediction_validation VALUES (?, '2025-01-01', ?, 110, 90, ?)",
                (ts, hour, predicted),
            )
            db.execute("INSERT INTO contribution_validation VALUES (?, 5, 2, ?)", (ts, predicted - 7))
        for hour in range(24):  # A whole day, peaking at 18:00.
            ts = f"2025-01-02 {hour:02d}:00"
            predicted = 130.0 if hour == 18 else 100.0
            db.execute(
                "INSERT INTO prediction_validation VALUES (?, '2025-01-02', ?, 110, 90, ?)",
                (ts, hour, predicted),
            )
            db.execute("INSERT INTO contribution_validation VALUES (?, 5, 2, ?)", (ts, predicted - 7))
    db.close()
    monkeypatch.setenv("DEMAND_DB", str(path))
    return TestClient(app)


def test_day_shows_the_chosen_model_and_its_peak(client):
    body = client.get("/api/day/2025-01-02").json()
    assert body["predicted_peak"] == {"hour": 18, "mw": 130.0}
    assert body["complete"] is True
    drivers = body["drivers"]
    assert drivers["base"] + sum(p["mw"] for p in drivers["parts"]) == 130.0


def test_a_part_day_keeps_its_gaps_and_gives_no_peak(client):
    body = client.get("/api/day/2025-01-01").json()
    assert len(body["hours"]) == 24 and body["scored_hours"] == 2
    assert body["hours"][5] == {"ts": "2025-01-01 05:00", "hour": 5, "actual": 110, "predicted": None, "simple": None}
    assert body["predicted_peak"] is None and body["drivers"] is None


def test_days_after_the_test_year_show_a_forecast_without_actuals(client, tmp_path):
    assert client.get("/api/summary").json()["forecast"] is None
    with sqlite3.connect(tmp_path / "demand.db") as db:
        db.execute("CREATE TABLE prediction_forecast (ts TEXT, day TEXT, hour INT, simple REAL, random_forest REAL)")
        db.execute("CREATE TABLE contribution_forecast (ts TEXT, hour REAL, base REAL)")
        db.execute("CREATE TABLE forecast_run (updated TEXT)")
        db.execute("INSERT INTO forecast_run VALUES ('2025-01-02 11:00')")
        for hour in range(24):
            ts = f"2025-01-03 {hour:02d}:00"
            db.execute("INSERT INTO hourly VALUES (?, '2025-01-03', ?, 500)", (ts, hour))
            db.execute("INSERT INTO prediction_forecast VALUES (?, '2025-01-03', ?, 90, ?)", (ts, hour, 100 + hour))
            db.execute("INSERT INTO contribution_forecast VALUES (?, 0, ?)", (ts, 100 + hour))
    assert client.get("/api/summary").json()["forecast"] == {
        "first": "2025-01-03",
        "last": "2025-01-03",
        "updated": "2025-01-02 11:00",
    }
    body = client.get("/api/day/2025-01-03").json()
    assert body["part"] == "forecast" and body["predicted_peak"] == {"hour": 23, "mw": 123}
    assert body["actual_peak"] is None and all(h["actual"] is None for h in body["hours"])
    # Unscored days must never reach the error charts.
    assert client.get("/api/errors").json()["part"] == "validation"


def test_errors_compare_model_and_simple_rule(client):
    body = client.get("/api/errors").json()
    assert body["by_hour"][0] == {"hour": 0, "model": 10.0, "simple": 20.0}


def test_unknown_and_malformed_dates(client):
    assert client.get("/api/day/2000-01-01").status_code == 404
    assert client.get("/api/day/not-a-date").status_code == 422


def test_an_unknown_model_name_is_refused(client, tmp_path):
    with sqlite3.connect(tmp_path / "demand.db") as db:
        db.execute("UPDATE chosen_model SET model = 'x; DROP TABLE holiday'")
    assert client.get("/api/day/2025-01-01").status_code == 500


def test_a_half_built_database_gives_a_clear_message(client, tmp_path):
    # This fixture has no weather table, which the analysis needs.
    response = client.get("/api/analysis")
    assert response.status_code == 503 and "pipeline" in response.json()["detail"]


def test_pages_carry_security_headers(client):
    headers = client.get("/api/errors").headers
    assert headers["x-content-type-options"] == "nosniff"
    assert "default-src 'self'" in headers["content-security-policy"]


@pytest.fixture
def fresh_refresh(monkeypatch):
    monkeypatch.setattr(refresh, "_state", {"state": "idle", "finished": None})


def wait_until_finished(client):
    for _ in range(100):
        now = client.get("/api/refresh").json()
        if now["state"] != "running":
            return now
        time.sleep(0.02)
    raise AssertionError("still running")


def test_only_one_update_at_a_time_and_then_a_wait(client, monkeypatch, fresh_refresh):
    release, runs = threading.Event(), []
    monkeypatch.setattr(refresh, "run_pipeline", lambda: (runs.append(1), release.wait(5)))
    assert client.post("/api/refresh").status_code == 202
    assert client.post("/api/refresh").status_code == 429
    release.set()
    assert wait_until_finished(client)["state"] == "done"
    blocked = client.post("/api/refresh")
    assert blocked.status_code == 429 and int(blocked.headers["retry-after"]) > 500
    assert len(runs) == 1


def test_a_failed_update_is_reported_without_details(client, monkeypatch, fresh_refresh):
    def fail():
        raise RuntimeError("secret path C:/somewhere")

    monkeypatch.setattr(refresh, "run_pipeline", fail)
    client.post("/api/refresh")
    now = wait_until_finished(client)
    assert now["state"] == "failed" and 0 < now["wait"] <= 60
    assert "secret" not in str(now)
