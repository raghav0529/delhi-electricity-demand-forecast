"""Run pipeline.refresh when the button on the site is pressed.

The site is public and has no accounts, so anyone can press it. One update runs at a time, and after each one
there is a wait, which also keeps us from troubling the SLDC website. The state lives in this process: run one
worker.
"""

import subprocess
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WAIT_SECONDS = 600
WAIT_AFTER_FAILURE = 60
TIMEOUT_SECONDS = 900

_lock = threading.Lock()
_state = {"state": "idle", "finished": None}


def run_pipeline() -> None:
    result = subprocess.run(
        [sys.executable, "-m", "pipeline.refresh"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=TIMEOUT_SECONDS,
        check=False,
    )
    if result.returncode:
        # The details go to the server's log, not to visitors.
        print("refresh failed:", result.stderr[-2000:], file=sys.stderr, flush=True)
        raise RuntimeError("refresh failed")


def _work() -> None:
    outcome = "failed"
    try:
        run_pipeline()
        outcome = "done"
    except (RuntimeError, OSError, subprocess.TimeoutExpired) as error:
        print("refresh:", type(error).__name__, file=sys.stderr, flush=True)
    finally:
        with _lock:
            _state.update(state=outcome, finished=time.monotonic())


def status() -> dict:
    """state is idle, running, done or failed; wait is how many seconds until the button works again."""
    with _lock:
        wait = 0
        if _state["finished"] is not None:
            pause = WAIT_AFTER_FAILURE if _state["state"] == "failed" else WAIT_SECONDS
            wait = max(0, round(pause - (time.monotonic() - _state["finished"])))
        return {"state": _state["state"], "wait": wait}


def start() -> bool:
    """Begin an update. False if one is running or the wait is not over."""
    now = status()
    with _lock:
        if _state["state"] == "running" or now["wait"] > 0:
            return False
        _state.update(state="running", finished=None)
    threading.Thread(target=_work, daemon=True).start()
    return True
