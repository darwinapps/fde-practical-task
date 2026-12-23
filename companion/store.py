"""Persistent state: one JSON file per installation (path from --state / COMPANION_STATE).
Written atomically after every change, so closing the program at any point is safe."""
import json
import os
import tempfile
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from .clock import to_local


def empty_state(tz: str, now: datetime) -> dict:
    return {
        "version": 1,
        "tz": tz,
        "now": now.isoformat(),
        "messages": [],        # {"role": "user"|"companion", "kind": "chat"|"reminder", "text", "at"}
        "facts": [],           # {"id", "text", "added"}  long-term memory about the person
        "next_fact_id": 1,
        "reminders": [],       # {"id", "due", "text", "about", "repeat", "status", "created"}
        "next_reminder_id": 1,
        "summary": "",         # running summary of messages that fell out of the window
        "summarized_upto": 0,  # messages[:summarized_upto] are folded into summary
        "usage": {},
    }


def load(path: str) -> dict | None:
    if not os.path.exists(path):
        return None
    with open(path) as f:
        return json.load(f)


def save(path: str, state: dict) -> None:
    d = os.path.dirname(os.path.abspath(path))
    os.makedirs(d, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=d, prefix=".state-")
    with os.fdopen(fd, "w") as f:
        json.dump(state, f, indent=1, ensure_ascii=False)
    os.replace(tmp, path)


def now(state: dict) -> datetime:
    return datetime.fromisoformat(state["now"])


def next_occurrence(due: datetime, repeat: str, tz: str) -> datetime | None:
    """Next fire time for a repeating reminder, computed in local time (DST-safe)."""
    if repeat not in ("daily", "weekdays", "weekly"):
        return None
    local = to_local(due, tz).replace(tzinfo=None)
    step = timedelta(days=7 if repeat == "weekly" else 1)
    nxt = local + step
    if repeat == "weekdays":
        while nxt.weekday() >= 5:
            nxt += timedelta(days=1)
    return nxt.replace(tzinfo=ZoneInfo(tz)).astimezone(due.tzinfo)
