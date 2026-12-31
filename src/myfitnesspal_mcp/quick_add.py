import math
from datetime import date, time

from . import diary
from .entry_matching import normalize_meal
from .food_logging import NothingLogged, UnverifiedAdd, added_entries
from .mfp_web import (
    api_headers,
    require_status,
    require_website_session,
    site_url,
)

MAX_CALORIES = 10000
MAX_MACRO_GRAMS = 1000
MACROS = ("carbs", "fat", "protein")
DEFAULT_MEAL_NAMES = ("Breakfast", "Lunch", "Dinner", "Snacks")
# A diary showing either of these isn't translated, so its other labels are the
# stored names. Translated diaries can show "Lunch" and "Snacks" too.
ENGLISH_ONLY_MEAL_NAMES = {"breakfast", "dinner"}


class QuickAddRefused(ValueError):
    pass


def _check_amount(name: str, value, *, high: float, allow_zero: bool) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be a number, got {value!r}")
    if not math.isfinite(value):
        raise ValueError(f"{name} must be a finite number, got {value!r}")
    low_ok = value >= 0 if allow_zero else value > 0
    if not low_ok or value > high:
        floor = "0" if allow_zero else "greater than 0"
        raise ValueError(f"{name} must be {floor} and at most {high:g}, got {value:g}")
    return float(value)


def validate(
    calories, *, carbs=None, fat=None, protein=None
) -> dict[str, float | None]:
    amounts = {
        "calories": _check_amount(
            "calories", calories, high=MAX_CALORIES, allow_zero=False
        )
    }
    for name, value in zip(MACROS, (carbs, fat, protein), strict=True):
        amounts[name] = (
            None
            if value is None
            else _check_amount(name, value, high=MAX_MACRO_GRAMS, allow_zero=True)
        )
    return amounts


def _number(value: float) -> int | float:
    return int(value) if value.is_integer() else value


def _grams(value: float | None) -> str:
    return f"{_number(value or 0.0)}"


def payload(
    day: date,
    meal_name: str,
    amounts: dict[str, float | None],
    eaten_at: time | None = None,
) -> dict:
    item = {
        "meal_name": meal_name,
        "date": day.isoformat(),
        "nutritional_contents": {
            "fat": _grams(amounts["fat"]),
            "carbohydrates": _grams(amounts["carbs"]),
            "protein": _grams(amounts["protein"]),
            "energy": {
                "value": _number(amounts["calories"]),
                "unit": "calories",
            },
        },
        "type": "quick_add",
    }
    if eaten_at is not None:
        item["consumed_at"] = eaten_at.isoformat()
    return {"items": [item]}


def api_meal_name(position: int, labels: list[str]) -> str:
    """The diary shows default meals translated, but the API takes the stored
    name: a French account's "Petit-déjeuner" is posted as "Breakfast"."""
    label = labels[position]
    for default in DEFAULT_MEAL_NAMES:
        if label.casefold() == default.casefold():
            return default
    shown = {other.casefold() for other in labels}
    if position >= len(DEFAULT_MEAL_NAMES) or shown & ENGLISH_ONLY_MEAL_NAMES:
        return label
    return DEFAULT_MEAL_NAMES[position]


def _post(client, body: dict, macros_given: bool) -> None:
    resp = client.session.post(
        site_url(client, "api/services/diary"),
        json=body,
        headers=api_headers(
            client,
            {
                "Accept": "application/json",
                "Content-Type": "application/json; charset=utf-8",
            },
        ),
    )
    require_website_session(resp)
    if resp.status_code in (400, 402, 422) and macros_given:
        raise QuickAddRefused(
            f"MyFitnessPal refused the Quick Add (HTTP {resp.status_code}). "
            "Quick Add macros can need MyFitnessPal Premium; try again with "
            "calories only. Nothing was logged."
        )
    require_status(resp, "/api/services/diary", (200, 201, 204))


def quick_add(
    client,
    day: date,
    meal: str,
    amounts: dict[str, float | None],
    *,
    eaten_at: time | None = None,
) -> dict:
    """Not idempotent: each call adds an entry. The diary is read back to
    report exactly what MyFitnessPal added."""
    before, _ = diary.diary_page(client, day)
    position_text, label = diary.resolve_meal(before, meal)
    meal_name = api_meal_name(int(position_text), diary.meal_headers(before))
    macros_given = any(amounts[name] is not None for name in MACROS)
    _post(client, payload(day, meal_name, amounts, eaten_at), macros_given)

    try:
        after, _ = diary.diary_page(client, day)
    except Exception as exc:
        raise UnverifiedAdd(
            f"MyFitnessPal accepted the Quick Add for {label} on {day.isoformat()}, "
            f"but the diary could not be read back to check it ({type(exc).__name__}). "
            "Look at the day with fitness_get_day before adding it again, or it may "
            "be added twice.",
            day,
        ) from exc
    added = added_entries(before, after)
    if not added:
        raise NothingLogged(
            f"MyFitnessPal accepted the Quick Add but no new entry appeared in the "
            f"diary on {day.isoformat()}. Check with fitness_get_day before trying again.",
            day,
        )
    result = {
        "logged": "quick_add",
        "date": day.isoformat(),
        "meal": label,
        **{name: amounts[name] for name in ("calories", *MACROS)},
        "added_entries": added,
    }
    if eaten_at is not None:
        result["time"] = eaten_at.strftime("%H:%M")
    misplaced = [
        entry["meal"] for entry in added if entry["meal"] != normalize_meal(label)
    ]
    if misplaced:
        result["warning"] = (
            f"MyFitnessPal put the entry in {', '.join(misplaced)} instead of {label}"
        )
    return result
