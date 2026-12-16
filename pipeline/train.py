"""Fit the models and score them.

    python pipeline/train.py          fit on the training years, choose on validation
    python pipeline/train.py --test   refit on train + validation, score the test year once
    python pipeline/train.py --explain   rewrite the explanations, leaving scores as they are

Writes the predictions and scores to the database, and prints the scores.
"""

import argparse
import json
import sqlite3
from pathlib import Path

import numpy as np
import pandas as pd
import xgboost as xgb
from sklearn.compose import ColumnTransformer
from sklearn.ensemble import RandomForestRegressor
from sklearn.impute import SimpleImputer
from sklearn.linear_model import LinearRegression
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import OneHotEncoder, StandardScaler

ROOT = Path(__file__).resolve().parent.parent
DB_PATH = ROOT / "data" / "demand.db"

TRAIN = ("2018-01-01", "2024-11-30")
VALIDATION = ("2024-12-01", "2025-11-30")
TEST = ("2025-12-01", "2026-11-30")

LAGS = ["lag_week", "lag_recent", "same_hour_avg", "day_avg", "week_avg"]
CALENDAR = ["hour", "weekday", "month", "holiday"]
WEATHER = ["temp", "humidity", "temp_max"]
FEATURES = CALENDAR + LAGS + ["lag_recent_days"] + WEATHER
BASELINE = "lag_week"

# Settings tried on the validation year. "change" predicts the difference from the
# recent same-hour average, which lets tree models follow year-on-year growth.
SETTINGS = {
    "linear": [{}],
    "random_forest": [{"min_samples_leaf": 2}, {"min_samples_leaf": 10}],
    "xgboost": [
        {"max_depth": 4, "learning_rate": 0.03, "n_estimators": 1500},
        {"max_depth": 6, "learning_rate": 0.03, "n_estimators": 1000},
        {"max_depth": 8, "learning_rate": 0.02, "n_estimators": 1000},
    ],
}
TARGETS = ["level", "change"]


def load_rows(db: sqlite3.Connection) -> pd.DataFrame:
    """Hours with a true value, the simple rule and the recent average, so all models score the same hours.
    Other gaps in the inputs stay empty: the trees handle them and linear regression fills the mean."""
    rows = pd.read_sql("SELECT * FROM features ORDER BY ts", db)
    return rows.dropna(subset=["mw", BASELINE, "same_hour_avg"]).reset_index(drop=True)


def between(rows: pd.DataFrame, part: tuple[str, str]) -> pd.DataFrame:
    return rows[rows.day.between(*part)]


def inputs(rows: pd.DataFrame, weather: str) -> pd.DataFrame:
    """Columns for the model. weather: "actual", "forecast" or "none"."""
    frame = rows[CALENDAR + LAGS + ["lag_recent_days"]].copy()
    if weather == "none":
        return frame
    suffix = "_forecast" if weather == "forecast" else ""
    for column in WEATHER:
        frame[column] = rows[column + suffix]
    return frame


def linear_model(columns):
    """One-hot calendar, and squared temperature because demand does not rise in a straight line."""
    categories = ["hour", "weekday", "month"]
    numbers = [c for c in columns if c not in categories]
    numeric = make_pipeline(SimpleImputer(), StandardScaler())
    prepare = ColumnTransformer(
        [("categories", OneHotEncoder(handle_unknown="ignore"), categories), ("numbers", numeric, numbers)]
    )
    return make_pipeline(prepare, LinearRegression())


def add_squares(frame: pd.DataFrame) -> pd.DataFrame:
    for column in ("temp", "temp_max"):
        if column in frame:
            frame = frame.assign(**{column + "_squared": frame[column] ** 2})
    return frame


class Model:
    def __init__(self, name: str, settings: dict, target: str, weather: str = "actual"):
        self.name, self.settings, self.target, self.weather = name, settings, target, weather

    def _frame(self, rows, weather):
        frame = inputs(rows, weather)
        return add_squares(frame) if self.name == "linear" else frame

    def fit(self, rows: pd.DataFrame) -> "Model":
        x = self._frame(rows, self.weather)
        y = rows.mw - rows.same_hour_avg if self.target == "change" else rows.mw
        if self.name == "linear":
            self.model = linear_model(x.columns)
        elif self.name == "random_forest":
            self.model = RandomForestRegressor(
                n_estimators=200, max_features=0.5, n_jobs=-1, random_state=0, **self.settings
            )
        else:
            self.model = xgb.XGBRegressor(
                subsample=0.8, colsample_bytree=0.8, random_state=0, n_jobs=-1, **self.settings
            )
        self.model.fit(x, y)
        return self

    def predict(self, rows: pd.DataFrame, weather: str | None = None) -> np.ndarray:
        x = self._frame(rows, weather or self.weather)
        out = self.model.predict(x)
        return out + rows.same_hour_avg.to_numpy() if self.target == "change" else out


def score(rows: pd.DataFrame, predicted: np.ndarray) -> dict:
    """Hourly errors, and errors in each day's peak (complete days only)."""
    actual = rows.mw.to_numpy()
    error = np.abs(predicted - actual)
    frame = pd.DataFrame({"day": rows.day, "hour": rows.hour, "actual": actual, "predicted": predicted})
    full = frame.groupby("day").filter(lambda d: len(d) == 24)
    by_day = full.groupby("day")
    peak_actual = by_day.actual.max()
    peak_predicted = by_day.predicted.max()
    hour_actual = full.hour.loc[by_day.actual.idxmax()].to_numpy()
    hour_predicted = full.hour.loc[by_day.predicted.idxmax()].to_numpy()
    peak_error = (peak_predicted - peak_actual).abs()
    return {
        "hours": len(rows),
        "mae_mw": float(error.mean()),
        "mape_pct": float(100 * (error / actual).mean()),
        "full_days": len(peak_actual),
        "peak_mae_mw": float(peak_error.mean()),
        "peak_mape_pct": float(100 * (peak_error / peak_actual).mean()),
        "peak_hour_mae": float(np.abs(hour_predicted - hour_actual).mean()),
        "peak_hour_within_1_pct": float(100 * (np.abs(hour_predicted - hour_actual) <= 1).mean()),
    }


def choose(rows: pd.DataFrame) -> dict:
    """Best settings per model by validation MAE, using the forecast weather."""
    train, validation = between(rows, TRAIN), between(rows, VALIDATION)
    best = {}
    for name, options in SETTINGS.items():
        for settings in options:
            for target in TARGETS:
                model = Model(name, settings, target).fit(train)
                mae = score(validation, model.predict(validation, "forecast"))["mae_mw"]
                print(f"{name:14} {target:6} {settings} validation MAE {mae:.1f}", flush=True)
                if name not in best or mae < best[name]["mae"]:
                    best[name] = {"settings": settings, "target": target, "mae": mae}
    return best


def stamp(rows: pd.DataFrame) -> dict:
    """What the settings were chosen on, so the test run can refuse changed data."""
    used = rows[rows.day <= VALIDATION[1]]
    return {"first_day": used.day.min(), "rows": len(used), "total_mw": round(float(used.mw.sum()))}


def evaluate(rows: pd.DataFrame, best: dict, fit_part, score_part):
    """Scores and predictions for one period, for every model and every weather case."""
    fit_rows, score_rows = between(rows, fit_part), between(rows, score_part)
    predictions = score_rows[["ts", "day", "hour", "mw"]].rename(columns={"mw": "actual"}).copy()
    predictions["simple"] = score_rows[BASELINE]
    scores = [{"model": "simple", "weather": "none", **score(score_rows, predictions.simple.to_numpy())}]
    models = {}
    for name, choice in best.items():
        model = Model(name, choice["settings"], choice["target"]).fit(fit_rows)
        models[name] = model
        predictions[name] = model.predict(score_rows, "forecast")
        scores.append({"model": name, "weather": "forecast", **score(score_rows, predictions[name].to_numpy())})
        scores.append({"model": name, "weather": "actual", **score(score_rows, model.predict(score_rows, "actual"))})
        bare = Model(name, choice["settings"], choice["target"], weather="none").fit(fit_rows)
        scores.append({"model": name, "weather": "none", **score(score_rows, bare.predict(score_rows))})
    return pd.DataFrame(scores), predictions, models


def tree_arrays(forest: RandomForestRegressor):
    """Each tree as plain arrays: left, right, feature, threshold, value, missing_left."""
    for estimator in forest.estimators_:
        t = estimator.tree_
        yield t.children_left, t.children_right, t.feature, t.threshold, t.value[:, 0, 0], t.missing_go_to_left


def forest_contributions(trees, x: pd.DataFrame) -> np.ndarray:
    """Follow each row down every tree and credit each change in value to the input split on.

    Returns one column per input and a last one for the starting value; a row sums to the prediction.
    """
    values = x.to_numpy(dtype=np.float32)
    total = np.zeros((len(x), x.shape[1] + 1))
    count = 0
    for left, right, feature, threshold, value, missing_left in trees:
        count += 1
        total[:, -1] += value[0]
        node = np.zeros(len(x), dtype=int)
        moving = np.arange(len(x))
        while moving.size:
            parent = node[moving]
            split = left[parent] >= 0
            moving, parent = moving[split], parent[split]
            seen = values[moving, feature[parent]]
            # A missing input goes the way the tree learned in training, not by the threshold.
            goes_left = np.where(np.isnan(seen), missing_left[parent], seen <= threshold[parent])
            child = np.where(goes_left, left[parent], right[parent])
            np.add.at(total, (moving, feature[parent]), value[child] - value[parent])
            node[moving] = child
    return total / count


def contributions(model: Model, rows: pd.DataFrame) -> pd.DataFrame:
    """How many MW each input added to or took from each prediction of the chosen model."""
    x = model._frame(rows, "forecast")
    if model.name == "xgboost":
        values = model.model.get_booster().predict(xgb.DMatrix(x), pred_contribs=True)
    elif model.name == "random_forest":
        values = forest_contributions(tree_arrays(model.model), x)
    else:
        x_ready = model.model[0].transform(x)
        x_ready = x_ready.toarray() if hasattr(x_ready, "toarray") else x_ready
        names = model.model[0].get_feature_names_out()
        parts = pd.DataFrame(x_ready * model.model[1].coef_, columns=names)
        # Sum the one-hot and squared columns back into the input they came from.
        source = [n.split("__")[1].removesuffix("_squared") for n in names]
        source = [s.rsplit("_", 1)[0] if s.rsplit("_", 1)[0] in ("hour", "weekday", "month") else s for s in source]
        grouped = parts.T.groupby(source).sum().T
        grouped["base"] = model.model[1].intercept_
        x, values = grouped.drop(columns="base"), grouped.to_numpy()
    frame = pd.DataFrame(values, columns=[*x.columns, "base"])
    if model.target == "change":
        frame["base"] += rows.same_hour_avg.to_numpy()
    frame.insert(0, "ts", rows.ts.to_numpy())
    return frame


def explain_again(db: sqlite3.Connection, rows: pd.DataFrame, best: dict) -> None:
    """Refit the chosen model and rewrite only the explanations. Scores and predictions stay as they are."""
    winner = min(best, key=lambda name: best[name]["mae"])
    for part, fit_part, score_part in (
        ("validation", TRAIN, VALIDATION),
        ("test", (TRAIN[0], VALIDATION[1]), TEST),
    ):
        model = Model(winner, best[winner]["settings"], best[winner]["target"]).fit(between(rows, fit_part))
        scored = between(rows, score_part)
        stored = pd.read_sql(f"SELECT {winner} AS p FROM prediction_{part} ORDER BY ts", db).p
        if not np.allclose(model.predict(scored, "forecast"), stored, atol=0.01):
            raise SystemExit(f"The refitted model does not match the stored {part} predictions.")
        with db:
            contributions(model, scored).to_sql(f"contribution_{part}", db, index=False, if_exists="replace")
        print(f"rewrote contribution_{part}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--test", action="store_true", help="score the test year (do this once)")
    parser.add_argument("--explain", action="store_true", help="rewrite the explanations only")
    args = parser.parse_args()
    db = sqlite3.connect(DB_PATH)
    rows = load_rows(db)
    chosen_path = DB_PATH.parent / "chosen.json"
    if args.explain:
        explain_again(db, rows, json.loads(chosen_path.read_text())["models"])
        return
    if args.test:
        if not chosen_path.exists():
            raise SystemExit("Run without --test first to choose the settings.")
        saved = json.loads(chosen_path.read_text())
        if saved["data"] != stamp(rows):
            raise SystemExit("The data changed since the settings were chosen. Run without --test again.")
        if db.execute("SELECT 1 FROM sqlite_master WHERE name = 'score_test'").fetchone():
            raise SystemExit("The test year has already been scored.")
        best = saved["models"]
        part, fit_part, score_part = "test", (TRAIN[0], VALIDATION[1]), TEST
    else:
        best = choose(rows)
        chosen_path.write_text(json.dumps({"data": stamp(rows), "models": best}, indent=2))
        part, fit_part, score_part = "validation", TRAIN, VALIDATION
    scores, predictions, models = evaluate(rows, best, fit_part, score_part)
    with db:
        scores.to_sql(f"score_{part}", db, index=False, if_exists="replace")
        predictions.to_sql(f"prediction_{part}", db, index=False, if_exists="replace")
        # The model shown is the one with the lowest validation error, never picked on the test year.
        winner = min(best, key=lambda name: best[name]["mae"])
        pd.DataFrame({"model": [winner]}).to_sql("chosen_model", db, index=False, if_exists="replace")
        explain = contributions(models[winner], between(rows, score_part))
        explain.to_sql(f"contribution_{part}", db, index=False, if_exists="replace")
    print(f"\n{part}: {score_part[0]} to {score_part[1]}")
    print(scores.round(2).to_string(index=False))
    db.close()


if __name__ == "__main__":
    main()
