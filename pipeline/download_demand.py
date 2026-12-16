"""Download Delhi's 5-minute electricity demand, one page per day, from Delhi SLDC.

Each page is saved unchanged (gzipped) in data/raw/sldc/YYYY-MM-DD.html.gz, so the
parser can be fixed and re-run without asking the website again. Days already saved
are skipped, so a stopped download continues where it left off.

    python pipeline/download_demand.py --start 2017-12-31 --end 2026-12-15
"""

import argparse
import gzip
import re
import time
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

# India has no daylight saving, so a fixed offset is exact wherever this runs.
IST = timezone(timedelta(hours=5, minutes=30))
URL = "https://www.delhisldc.org/Loaddata.aspx?mode={:%d/%m/%Y}"
RAW_DIR = Path(__file__).resolve().parent.parent / "data" / "raw" / "sldc"
USER_AGENT = "Mozilla/5.0 (student research project)"
SLOT_CELL = re.compile(r"<td[^>]*>(?:\s|<[^>]+>)*\d{1,2}:\d{2}(?:\s|<[^>]+>)*</td>")


def fetch(day: date, attempts: int = 4) -> bytes:
    """Get one day's page, waiting longer after each failure."""
    request = urllib.request.Request(URL.format(day), headers={"User-Agent": USER_AGENT})
    for attempt in range(1, attempts + 1):
        try:
            with urllib.request.urlopen(request, timeout=60) as response:
                page = response.read()
            # The page repeats the date it is showing. Reject a page for another day.
            if f"{day:%d/%m/%Y}".encode() not in page:
                raise ValueError("page does not show the requested date")
            return page
        except (urllib.error.URLError, TimeoutError, OSError, ValueError):
            if attempt == attempts:
                raise
            time.sleep(10 * attempt)
    raise AssertionError("unreachable")


def saved_too_early(target: Path, day: date) -> bool:
    """True if the page was saved before its day was over, so later readings are missing from it."""
    return datetime.fromtimestamp(target.stat().st_mtime, IST).date() <= day


def count_slots(page: bytes) -> int:
    return len(SLOT_CELL.findall(page.decode("utf-8", errors="replace")))


def save_page(day: date) -> bytes:
    page = fetch(day)
    target = RAW_DIR / f"{day.isoformat()}.html.gz"
    # Write to a temporary name first, so a stop mid-write leaves no broken file.
    partial = target.with_suffix(".part")
    partial.write_bytes(gzip.compress(page))
    partial.replace(target)
    return page


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--start", type=date.fromisoformat, required=True)
    parser.add_argument("--end", type=date.fromisoformat, required=True)
    parser.add_argument("--pause", type=float, default=1.2, help="seconds between requests")
    parser.add_argument("--retry-empty", action="store_true", help="ask again for days saved with no readings")
    args = parser.parse_args()

    RAW_DIR.mkdir(parents=True, exist_ok=True)
    saved = empty = failed = in_a_row = 0
    day = args.end
    while day >= args.start:
        target = RAW_DIR / f"{day.isoformat()}.html.gz"
        wanted = not target.exists() or saved_too_early(target, day)
        if not wanted and args.retry_empty:
            wanted = count_slots(gzip.decompress(target.read_bytes())) == 0
        if wanted:
            try:
                page = save_page(day)
            except (urllib.error.URLError, TimeoutError, OSError, ValueError) as error:
                failed += 1
                in_a_row += 1
                print(f"{day} FAILED {error}", flush=True)
                if in_a_row == 10:
                    raise SystemExit("10 failures in a row: stopping so we do not hammer the site.")
            else:
                in_a_row = 0
                saved += 1
                if count_slots(page) == 0:
                    empty += 1
                    print(f"{day} EMPTY", flush=True)
                if saved % 100 == 0:
                    print(f"{day} saved={saved} empty={empty} failed={failed}", flush=True)
            time.sleep(args.pause)
        day -= timedelta(days=1)
    print(f"DONE saved={saved} empty={empty} failed={failed}", flush=True)


if __name__ == "__main__":
    main()
