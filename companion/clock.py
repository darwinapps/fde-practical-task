"""Simulated clock helpers. All instants are stored as aware UTC datetimes;
everything the person sees is in the person's timezone."""
import re
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

LOCAL_FMT = "%Y-%m-%d %H:%M"


def parse_local(s: str, tz: str) -> datetime:
    """'2026-02-09 18:00' (local in tz) -> aware UTC datetime."""
    s = s.strip().replace("T", " ")
    dt = datetime.strptime(s[:16], LOCAL_FMT)
    return dt.replace(tzinfo=ZoneInfo(tz)).astimezone(timezone.utc)


def to_local(dt: datetime, tz: str) -> datetime:
    return dt.astimezone(ZoneInfo(tz))


def stamp(dt: datetime, tz: str) -> str:
    """Timestamp shown on screen: 'Mon 2026-02-09 18:12'."""
    return to_local(dt, tz).strftime("%a %Y-%m-%d %H:%M")


def parse_duration(s: str) -> timedelta:
    """'3h', '90m', '2d', '1h30m' -> timedelta."""
    s = s.strip().lower().replace(" ", "")
    parts = re.findall(r"(\d+)([mhd])", s)
    if not parts or "".join(n + u for n, u in parts) != s:
        raise ValueError(f"bad duration {s!r}; use e.g. 30m, 3h, 2d")
    unit = {"m": "minutes", "h": "hours", "d": "days"}
    td = timedelta()
    for n, u in parts:
        td += timedelta(**{unit[u]: int(n)})
    return td


def calendar_hint(now: datetime, tz: str, days: int = 14) -> str:
    """Upcoming dates with weekdays, so the model never has to do calendar math."""
    local = to_local(now, tz)
    out = []
    for i in range(days):
        d = local + timedelta(days=i)
        label = " (today)" if i == 0 else " (tomorrow)" if i == 1 else ""
        out.append(f"{d.strftime('%a %Y-%m-%d')}{label}")
    return ", ".join(out)
