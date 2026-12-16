import sqlite3

import pytest
from fastapi.testclient import TestClient

from api.main import app


@pytest.fixture
def client(tmp_path, monkeypatch):
    path = tmp_path / "demand.db"
    db = sqlite3.connect(path)
    with db:
        db.execute("CREATE TABLE chosen_model (model TEXT)")
        db.execute("INSERT INTO chosen_model VALUES ('random_forest')")
        db.execute("CREATE TABLE holiday (day TEXT, name TEXT)")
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
    db.close()
    monkeypatch.setenv("DEMAND_DB", str(path))
    return TestClient(app)


def test_day_shows_the_chosen_model_and_its_peak(client):
    body = client.get("/api/day/2025-01-01").json()
    assert body["predicted_peak"] == {"hour": 1, "mw": 130.0}
    assert body["complete"] is False
    drivers = body["drivers"]
    assert drivers["base"] + sum(p["mw"] for p in drivers["parts"]) == 130.0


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
