"""Parse the saved SLDC pages into SQLite and build the hourly table.

    python pipeline/load.py
"""

import gzip
import re
import sqlite3
from datetime import date, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RAW_DIR = ROOT / "data" / "raw" / "sldc"
DB_PATH = ROOT / "data" / "demand.db"

# The readings table only. The page wraps it in layout tables whose rows would confuse ROW.
GRID = re.compile(r"<table[^>]*DGGridAv[^>]*>(.*?)</table>", re.DOTALL | re.IGNORECASE)
ROW = re.compile(r"<tr[^>]*>(.*?)</tr>", re.DOTALL | re.IGNORECASE)
CELL = re.compile(r"<td[^>]*>(.*?)</td>", re.DOTALL | re.IGNORECASE)
TAG = re.compile(r"<[^>]+>")
SLOT = re.compile(r"^(\d{1,2}):(\d{2})$")

# Delhi has never been outside this range; anything else is a meter or page fault.
MIN_MW, MAX_MW = 500.0, 12000.0
# Real demand never repeats to 0.01 MW for half an hour: a run this long is a stuck meter.
STUCK_READINGS = 6
# An hour needs this many of its 12 readings, otherwise it stays missing.
MIN_READINGS = 8


def parse_page(page: str) -> list[tuple[int, int, float | None]]:
    """Return (hour, minute, Delhi MW) for every reading row on one page."""
    column = None
    readings = []
    grid = GRID.search(page)
    for row in ROW.findall(grid[1] if grid else ""):
        cells = [TAG.sub("", cell).replace("&nbsp;", " ").strip() for cell in CELL.findall(row)]
        if "TIMESLOT" in cells and "DELHI" in cells:
            column = cells.index("DELHI")
            continue
        if column is None or len(cells) <= column:
            continue
        slot = SLOT.match(cells[0])
        if not slot:
            continue
        hour, minute = int(slot[1]), int(slot[2])
        if hour > 23 or minute > 59:
            continue
        try:
            mw = float(cells[column])
        except ValueError:
            mw = None
        readings.append((hour, minute, mw))
    return readings


def clean_day(day: date, readings, counts: dict) -> list[tuple[str, float]]:
    """Drop bad values and repeated slots, counting each."""
    seen = set()
    rows = []
    for hour, minute, mw in readings:
        stamp = f"{day.isoformat()} {hour:02d}:{minute:02d}"
        if stamp in seen:
            counts["duplicate_slots"] += 1
            continue
        if mw is None or not MIN_MW <= mw <= MAX_MW:
            counts["out_of_range"] += 1
            continue
        seen.add(stamp)
        rows.append((stamp, mw))
    return rows


def drop_stuck(db: sqlite3.Connection) -> int:
    """Delete runs of identical consecutive readings, across midnight too. Returns how many."""
    before = db.total_changes
    db.execute(
        """
        WITH marked AS (
            SELECT ts, mw IS NOT LAG(mw) OVER (ORDER BY ts) AS starts_run FROM five_minute
        ),
        runs AS (SELECT ts, SUM(starts_run) OVER (ORDER BY ts) AS run FROM marked),
        stuck AS (SELECT run FROM runs GROUP BY run HAVING COUNT(*) >= ?)
        DELETE FROM five_minute WHERE ts IN (SELECT ts FROM runs WHERE run IN stuck)
        """,
        (STUCK_READINGS,),
    )
    return db.total_changes - before


def build_hourly(db: sqlite3.Connection, start: date, end: date) -> None:
    """One row for every hour from start to end, with mw NULL where data is missing."""
    db.execute("DROP TABLE IF EXISTS hourly")
    db.execute(
        "CREATE TABLE hourly (ts TEXT PRIMARY KEY, day TEXT, hour INTEGER, mw REAL, readings INTEGER)"
    )
    first = datetime.combine(start, datetime.min.time())
    hours = ((end - start).days + 1) * 24
    spine = ((first + timedelta(hours=i)) for i in range(hours))
    db.executemany(
        "INSERT INTO hourly (ts, day, hour, readings) VALUES (?, ?, ?, 0)",
        ((t.strftime("%Y-%m-%d %H:00"), t.date().isoformat(), t.hour) for t in spine),
    )
    db.execute(
        """
        WITH grouped AS (
            SELECT substr(ts, 1, 13) || ':00' AS hour_ts, COUNT(*) AS n, AVG(mw) AS mean_mw
            FROM five_minute
            GROUP BY hour_ts
        )
        UPDATE hourly
        SET readings = grouped.n,
            mw = CASE WHEN grouped.n >= ? THEN grouped.mean_mw END
        FROM grouped
        WHERE hourly.ts = grouped.hour_ts
        """,
        (MIN_READINGS,),
    )


def main() -> None:
    files = sorted(RAW_DIR.glob("*.html.gz"))
    if not files:
        raise SystemExit("No saved pages. Run pipeline/download_demand.py first.")
    DB_PATH.parent.mkdir(exist_ok=True)
    counts = {"days": 0, "empty_days": 0, "duplicate_slots": 0, "out_of_range": 0}
    db = sqlite3.connect(DB_PATH)
    with db:
        db.execute("DROP TABLE IF EXISTS five_minute")
        db.execute("CREATE TABLE five_minute (ts TEXT PRIMARY KEY, mw REAL NOT NULL)")
        for path in files:
            day = date.fromisoformat(path.name[:10])
            readings = parse_page(gzip.decompress(path.read_bytes()).decode("utf-8", "replace"))
            rows = clean_day(day, readings, counts)
            counts["days"] += 1
            counts["empty_days"] += not rows
            db.executemany("INSERT INTO five_minute VALUES (?, ?)", rows)
        counts["stuck_readings"] = drop_stuck(db)
        build_hourly(db, date.fromisoformat(files[0].name[:10]), date.fromisoformat(files[-1].name[:10]))
    total, missing = db.execute("SELECT COUNT(*), SUM(mw IS NULL) FROM hourly").fetchone()
    print(counts)
    print(f"hours={total} missing={missing} ({100 * missing / total:.2f}%)")
    db.close()


if __name__ == "__main__":
    main()
