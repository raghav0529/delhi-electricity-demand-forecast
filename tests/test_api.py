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
