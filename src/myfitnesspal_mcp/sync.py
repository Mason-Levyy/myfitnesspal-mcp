import logging
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date, timedelta

from . import config, diary, measurements, notes, water
from .mfp_client import is_auth_error
from .store import Store

logger = logging.getLogger(__name__)

# Yesterday can still change: people log late, and the server's date can be
# ahead of theirs.
SETTLED_AFTER = timedelta(days=2)

_poll_lock = threading.Lock()


@contextmanager
def tolerating_failures(description: str) -> Iterator[None]:
    """Auth failures propagate so the caller can refresh the session and retry;
    everything else is logged and skipped."""
    try:
        yield
    except Exception as exc:
        if is_auth_error(exc):
            raise
        logger.warning("%s failed: %s", description, exc)


def days_to_fetch(cached: set[str], start: date, end: date, today: date) -> list[date]:
    """Today is always refetched because the diary is live; other days only when
    the cache has not synced their diary yet. Days after today are skipped."""
    last = min(end, today)
    days = (last - timedelta(days=offset) for offset in range((last - start).days + 1))
    return [day for day in days if day == today or day.isoformat() not in cached]


def macros(totals: dict) -> dict:
    return {
        "calories": totals.get("calories"),
        "protein": totals.get("protein"),
        "carbs": totals.get("carbohydrates"),
        "fat": totals.get("fat"),
    }


def nutrition_totals(foods: list[dict]) -> dict:
    totals: dict = {}
    for food in foods:
        for name, value in food["nutrition"].items():
            totals[name] = totals.get(name, 0) + value
    return totals


def refresh_day(store: Store, client, day: date, *, today: date | None = None) -> None:
    today = today or date.today()
    logged = diary.read_day(client, day)
    key = day.isoformat()

    store.upsert_nutrition(
        key,
        **macros(nutrition_totals(logged["foods"])),
        water_ml=water.get_water_ml(client, day),
        **{f"goal_{name}": value for name, value in macros(logged["goals"]).items()},
    )

    store.replace_diary(
        key,
        [
            {
                "meal": food["meal"].title(),
                "name": food["name"],
                **macros(food["nutrition"]),
            }
            for food in logged["foods"]
        ],
    )

    with tolerating_failures(f"note fetch for {day}"):
        store.set_note(key, notes.get_note(client, day))

    if today - day >= SETTLED_AFTER:
        store.mark_diary_synced(key)


def poll(
    store: Store,
    client,
    days: int | None = None,
    force: bool = False,
    *,
    today: date | None = None,
) -> None:
    today = today or date.today()
    if not force and store.last_synced_on() == today.isoformat():
        return
    with _poll_lock:
        if not force and store.last_synced_on() == today.isoformat():
            return
        lookback = max(days or config.sync_days(), 1)
        _sync_range(store, client, today - timedelta(days=lookback - 1), today, today)
        store.mark_synced(today)


def backfill(
    store: Store, client, start: date, end: date, *, today: date | None = None
) -> None:
    with _poll_lock:
        _sync_range(store, client, start, end, today or date.today())


def _sync_range(store: Store, client, start: date, end: date, today: date) -> None:
    last = min(end, today)
    if start > last:
        return
    cached = store.days_with_synced_diary(start.isoformat(), last.isoformat())

    for day in days_to_fetch(cached, start, end, today):
        with tolerating_failures(f"sync for {day}"):
            refresh_day(store, client, day, today=today)

    with tolerating_failures("weight measurements"):
        weights = measurements.weight_history(client, start, last)
        for day, value in weights.items():
            store.upsert_nutrition(day.isoformat(), weight=value)
