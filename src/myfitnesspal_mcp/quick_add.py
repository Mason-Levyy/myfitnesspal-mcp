import logging
import math
import re
from datetime import date

from lxml import html as lh

from . import diary
from .entry_matching import collapse_whitespace
from .food_logging import NothingLogged, UnverifiedAdd
from .mfp_web import api_headers, api_url, get_json, require_status, site_url

logger = logging.getLogger(__name__)

MAX_CALORIES = 10000
MAX_MACRO_GRAMS = 1000
MACROS = ("carbohydrates", "fat", "protein")
DEFAULT_MEAL_NAMES = ("Breakfast", "Lunch", "Dinner", "Snacks")
_QUICK_ADD_LINK = re.compile(r"/food/quick_add/(\d+)")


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
    calories, *, carbohydrates=None, fat=None, protein=None
) -> dict[str, float | None]:
    amounts = {
        "calories": _check_amount(
            "calories", calories, high=MAX_CALORIES, allow_zero=False
        )
    }
    for name, value in zip(MACROS, (carbohydrates, fat, protein), strict=True):
        amounts[name] = (
            None
            if value is None
            else _check_amount(name, value, high=MAX_MACRO_GRAMS, allow_zero=True)
        )
    return amounts


def _number(value: float) -> int | float:
    return int(value) if value.is_integer() else value


def payload(day: date, meal_name: str, amounts: dict[str, float | None]) -> dict:
    """The web app's own Quick Add sends macros as strings and energy as a
        number in calories, all three macros always present (captured from the
    X"""
    return {
        "items": [
            {
                "meal_name": meal_name,
                "date": day.isoformat(),
                "nutritional_contents": {
                    **{
                        name: f"{_number(amounts[name] or 0.0)}"
                        for name in ("fat", "carbohydrates", "protein")
                    },
                    "energy": {
                        "value": _number(amounts["calories"]),
                        "unit": "calories",
                    },
                },
                "type": "quick_add",
            }
        ]
    }


def profile_meal_names(client) -> list[str]:
    """Not yet seen from a real account: when the profile has no meal list,
    the caller falls back to the default names."""
    url = api_url(client, f"users/{client.user_id}", fields=("diary_preferences",))
    try:
        item = (get_json(client, url) or {}).get("item") or {}
    except Exception as exc:
        logger.debug("profile meal names unavailable (%s)", type(exc).__name__)
        return []
    names = (item.get("diary_preferences") or {}).get("meal_names")
    if (
        isinstance(names, list)
        and names
        and all(isinstance(n, str) and n for n in names)
    ):
        return names
    return []


def api_meal_name(client, position: int, label: str) -> str:
    """The diary shows default meals translated, but the API takes the stored
    name: a French account's "Petit-déjeuner" is posted as "Breakfast"."""
    names = profile_meal_names(client)
    if position < len(names):
        return names[position]
    for default in DEFAULT_MEAL_NAMES:
        if label.casefold() == default.casefold():
            return default
    if position < len(DEFAULT_MEAL_NAMES):
        return DEFAULT_MEAL_NAMES[position]
    return label


def logged_entries(doc: lh.HtmlElement) -> list[dict]:
    """Quick Add rows link to /food/quick_add/<id> rather than carrying the
    data-food-entry-id that food rows have."""
    entries = []
    for position, label, row in diary.rows_by_meal(doc):
        for anchor in row.xpath(".//a"):
            entry_id = anchor.get("data-food-entry-id")
            if entry_id is None:
                match = _QUICK_ADD_LINK.search(anchor.get("href") or "")
                entry_id = match.group(1) if match else None
            if entry_id:
                entries.append(
                    {
                        "entry_id": entry_id,
                        "meal": label,
                        "meal_position": position,
                        "name": collapse_whitespace(anchor.text_content()),
                    }
                )
                break
    return entries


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
    if resp.status_code in (400, 402, 422) and macros_given:
        raise QuickAddRefused(
            f"MyFitnessPal refused the Quick Add (HTTP {resp.status_code}). "
            "Quick Add macros can need MyFitnessPal Premium; try again with "
            "calories only. Nothing was logged."
        )
    require_status(resp, "/api/services/diary", (200, 201, 204))


def quick_add(client, day: date, meal: str, amounts: dict[str, float | None]) -> dict:
    """Not idempotent: each call adds an entry. The diary is read back to
    report exactly what MyFitnessPal added."""
    before, _ = diary.diary_page(client, day)
    position_text, label = diary.resolve_meal(before, meal)
    position = int(position_text)
    meal_name = api_meal_name(client, position, label)
    known = {entry["entry_id"] for entry in logged_entries(before)}
    macros_given = any(amounts[name] is not None for name in MACROS)
    _post(client, payload(day, meal_name, amounts), macros_given)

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
    added = [entry for entry in logged_entries(after) if entry["entry_id"] not in known]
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
        "added_entries": [
            {key: entry[key] for key in ("entry_id", "meal", "name")} for entry in added
        ],
    }
    misplaced = [entry["meal"] for entry in added if entry["meal_position"] != position]
    if misplaced:
        result["warning"] = (
            f"MyFitnessPal put the entry in {', '.join(misplaced)} instead of {label}"
        )
    return result
