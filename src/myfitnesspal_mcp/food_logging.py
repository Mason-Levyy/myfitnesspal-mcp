from collections.abc import Callable
from dataclasses import asdict
from datetime import date, time

from . import diary, food_search
from .entry_matching import DiaryLookupError
from .food_ranking import MacroTargets, normalize_query, rank_candidates
from .serving_amount import (
    check_quantity_is_plausible,
    check_quantity_or_amount,
    converts_to_servings,
    entry_total,
    quantity_for_amount,
    serving_index_for_amount,
)

DEFAULT_MEAL = "breakfast"
BARE_QUERY_LIMIT = 10


class DraftNotFound(DiaryLookupError):
    pass


class NoFoodFound(DiaryLookupError):
    pass


class UnconfirmedAdd(DiaryLookupError):
    def __init__(self, message: str, day: date):
        super().__init__(message)
        self.day = day


class NothingLogged(UnconfirmedAdd):
    pass


class UnverifiedAdd(UnconfirmedAdd):
    pass


class ReplacementFailed(UnconfirmedAdd):
    pass


def added_entries(before_doc, after_doc) -> list[dict]:
    before = {entry["entry_id"] for entry in diary.diary_entries(before_doc)}
    return [
        {"meal": entry["meal"], "name": entry["name"]}
        for entry in diary.diary_entries(after_doc)
        if entry["entry_id"] not in before
    ]


def _pinned_serving(pin: dict) -> dict:
    return {
        "weight_id": pin["weight_id"],
        "label": pin["serving"] or "pinned serving",
        "nutrition_multiplier": None,
    }


def _pinned_candidate(pin: dict) -> dict:
    return {
        "food_id": pin["food_id"],
        "name": pin["name"] or pin["query"],
        "brand": None,
        "verified": None,
        "search_rank": None,
        "nutrition": {},
        "servings": [_pinned_serving(pin)],
        "default_weight_id": pin["weight_id"],
    }


def _include_pin(candidates: list[dict], pin: dict) -> None:
    for candidate in candidates:
        if str(candidate["food_id"]) != pin["food_id"]:
            continue
        serving_weight_ids = {serving["weight_id"] for serving in candidate["servings"]}
        if pin["weight_id"] not in serving_weight_ids:
            candidate["servings"].append(_pinned_serving(pin))
        return
    candidates.append(_pinned_candidate(pin))


def _serving_view(index: int, serving: dict, quantity: float) -> dict:
    view = {"serving": index, "label": serving["label"]}
    if quantity != 1:
        view["total"] = entry_total(quantity, serving["label"])
    return {**view, **serving["nutrition"], "fits_targets": serving["fits_targets"]}


def _option_view(option: dict, quantity: float) -> dict:
    return {
        "option": option["option"],
        "name": option["name"],
        "brand": option["brand"],
        "verified": option["verified"],
        "pinned": option["pinned"],
        "fits_targets": option["fits_targets"],
        "suggested_serving": option["serving_index"],
        "servings": [
            _serving_view(index, serving, quantity)
            for index, serving in enumerate(option["servings"])
        ],
    }


def _draft_view(draft_id: str, body: dict) -> dict:
    return {
        "draft_id": draft_id,
        "query": body["query"],
        "day": body["day"],
        "meal": body["meal"],
        "quantity": body["quantity"],
        "targets": body["targets"],
        "options": [
            _option_view(option, body["quantity"]) for option in body["options"]
        ],
    }


def draft_food(
    client,
    store,
    query: str,
    day: date,
    *,
    meal: str = DEFAULT_MEAL,
    quantity: float = 1.0,
    targets: MacroTargets | None = None,
    limit: int = 10,
    search_results: list[dict] | None = None,
) -> dict:
    check_quantity_or_amount(quantity)
    targets = targets or MacroTargets()
    targets.validate()
    pin = store.pin(query)
    candidates = food_search.food_candidates(client, query, limit, search_results)
    if pin:
        _include_pin(candidates, pin)
    if not candidates:
        raise NoFoodFound(f"no MyFitnessPal food found for '{query}'")
    options = rank_candidates(
        candidates,
        query,
        quantity,
        targets,
        pinned_food_id=pin["food_id"] if pin else None,
        pinned_weight_id=pin["weight_id"] if pin else None,
    )
    body = {
        "query": query,
        "day": day.isoformat(),
        "meal": meal,
        "quantity": quantity,
        "targets": {
            bound: limit_value
            for bound, limit_value in asdict(targets).items()
            if limit_value is not None
        },
        "options": options,
    }
    return _draft_view(store.save_draft(body), body)


def _chosen_serving(option: dict, serving: int | None) -> tuple[str, str | None]:
    servings = option["servings"]
    if not servings:
        if serving not in (None, 0):
            raise ValueError(
                f"option {option['option']} has no known serving sizes; omit serving"
            )
        return option["default_weight_id"], None
    index = option["serving_index"] if serving is None else serving
    if not 0 <= index < len(servings):
        raise ValueError(
            f"serving must be between 0 and {len(servings) - 1} for option "
            f"{option['option']}"
        )
    return servings[index]["weight_id"], servings[index]["label"]


def resolve_quantity(
    food: dict,
    quantity: float | None,
    amount: str | float | None,
    default: float = 1.0,
) -> float:
    if amount is None:
        resolved = default if quantity is None else quantity
        check_quantity_is_plausible(resolved, food.get("serving"))
        return resolved
    return quantity_for_amount(amount, food.get("serving"))


def log_exact(
    client,
    food: dict,
    day: date,
    meal: str,
    *,
    quantity: float,
    eaten_at: time | None = None,
    page: tuple | None = None,
) -> dict:
    page = page or diary.diary_page(client, day)
    diary.push_food(
        client,
        day,
        meal,
        food_id=food["food_id"],
        weight_id=food["weight_id"],
        quantity=quantity,
        eaten_at=eaten_at,
        page=page,
    )
    try:
        after, _ = diary.diary_page(client, day)
    except Exception as exc:
        raise UnverifiedAdd(
            f"MyFitnessPal accepted {food['name']!r} for {meal} on "
            f"{day.isoformat()}, but the diary could not be read back to check "
            f"it ({type(exc).__name__}). Look at the day with fitness_get_day "
            "before logging it again, or it may be added twice.",
            day,
        ) from exc
    added = added_entries(page[0], after)
    if not added:
        raise NothingLogged(
            f"MyFitnessPal accepted {food['name']!r} (food_id {food['food_id']}, "
            f"weight_id {food['weight_id']}) but added no entry on "
            f"{day.isoformat()}. Check the ids with fitness_search_food or "
            "fitness_draft_food and log again.",
            day,
        )
    result = {
        "logged": food["name"],
        "added_entries": added,
        "food_id": food["food_id"],
        "weight_id": food["weight_id"],
        "serving": food.get("serving"),
        "quantity": quantity,
        "total": entry_total(quantity, food.get("serving")),
        "meal": meal,
        "date": day.isoformat(),
    }
    if eaten_at is not None:
        result["time"] = eaten_at.strftime("%H:%M")
    return result


def _draft_choice(
    store,
    draft_id: str,
    option: int,
    *,
    serving: int | None = None,
    amount: str | float | None = None,
) -> tuple[dict, dict]:
    body = store.draft(draft_id)
    if body is None:
        raise DraftNotFound(
            f"draft {draft_id!r} not found or expired (drafts last 24 hours); "
            "call fitness_draft_food again"
        )
    options = body["options"]
    if not 1 <= option <= len(options):
        raise ValueError(f"option must be between 1 and {len(options)}")
    chosen = options[option - 1]
    if serving is None and amount is not None:
        serving = serving_index_for_amount(
            amount, [entry["label"] for entry in chosen["servings"]]
        )
    weight_id, serving_label = _chosen_serving(chosen, serving)
    food = {
        "food_id": chosen["food_id"],
        "weight_id": weight_id,
        "name": chosen["name"],
        "serving": serving_label,
    }
    return body, food


def _log_choice(
    client,
    store,
    body: dict,
    food: dict,
    *,
    quantity: float | None,
    meal: str | None,
    day: date | None,
    eaten_at: time | None = None,
    pin: bool = True,
    page: tuple | None = None,
) -> dict:
    result = log_exact(
        client,
        food,
        day or date.fromisoformat(body["day"]),
        meal or body["meal"],
        quantity=body["quantity"] if quantity is None else quantity,
        eaten_at=eaten_at,
        page=page,
    )
    if pin:
        store.set_pin(
            body["query"],
            food["food_id"],
            food["weight_id"],
            food["name"],
            food["serving"],
        )
    return {**result, "source": "draft", "pinned": pin}


def log_from_draft(
    client,
    store,
    draft_id: str,
    option: int,
    *,
    serving: int | None = None,
    quantity: float | None = None,
    amount: str | float | None = None,
    meal: str | None = None,
    day: date | None = None,
    eaten_at: time | None = None,
    pin: bool = True,
) -> dict:
    check_quantity_or_amount(quantity, amount)
    body, food = _draft_choice(store, draft_id, option, serving=serving, amount=amount)
    resolved = resolve_quantity(food, quantity, amount, body["quantity"])
    return _log_choice(
        client,
        store,
        body,
        food,
        quantity=resolved,
        meal=meal,
        day=day,
        eaten_at=eaten_at,
        pin=pin,
    )


def _unambiguous_food(
    client, store, query: str, amount: str | float | None
) -> tuple[dict | None, list[dict] | None]:
    def usable(food: dict) -> bool:
        return amount is None or converts_to_servings(amount, food["serving"])

    pin = store.pin(query)
    if pin:
        food = {
            "food_id": pin["food_id"],
            "weight_id": pin["weight_id"],
            "name": pin["name"] or query,
            "serving": pin["serving"],
            "source": "pin",
        }
        return (food if usable(food) else None), None
    search_results = food_search.search_results(client, query)
    wanted_name = normalize_query(query)
    exact_by_food_id = {}
    for result in search_results[:BARE_QUERY_LIMIT]:
        if normalize_query(result["name"]) == wanted_name:
            exact_by_food_id.setdefault(result["food_id"], result)
    if len(exact_by_food_id) != 1:
        return None, search_results
    match = next(iter(exact_by_food_id.values()))
    food = {
        "food_id": match["food_id"],
        "weight_id": match["weight_id"],
        "name": match["name"],
        "serving": match["serving"],
        "source": "exact_match",
    }
    return (food if usable(food) else None), search_results


def _amount_hint(amount: str | float | None) -> str:
    example = "'150 g'" if amount is None else repr(amount)
    return (
        f"For a weight or volume pass amount={example} and leave quantity out "
        "(quantity is the number of servings, never grams)."
    )


def _choice_next_step(amount: str | float | None) -> str:
    return (
        "nothing was logged; call fitness_log_food with this draft_id and the "
        f"option you pick. {_amount_hint(amount)}"
    )


def log_by_query(
    client,
    store,
    query: str,
    day: date,
    *,
    meal: str,
    quantity: float | None = None,
    amount: str | float | None = None,
    eaten_at: time | None = None,
) -> dict:
    check_quantity_or_amount(quantity, amount)
    food, search_results = _unambiguous_food(client, store, query, amount)
    if food:
        resolved = resolve_quantity(food, quantity, amount)
        result = log_exact(
            client, food, day, meal, quantity=resolved, eaten_at=eaten_at
        )
        return {**result, "source": food["source"]}
    draft = draft_food(
        client,
        store,
        query,
        day,
        meal=meal,
        quantity=1.0 if quantity is None else quantity,
        limit=BARE_QUERY_LIMIT,
        search_results=search_results,
    )
    return {
        "logged": None,
        "needs_choice": True,
        "next_step": _choice_next_step(amount),
        **draft,
    }


def _replace_entry(
    client,
    day: date,
    meal: str,
    *,
    query: str,
    log_replacement: Callable[[tuple], dict],
) -> dict:
    page = diary.diary_page(client, day)
    removed = diary.delete_food(client, day, query, meal, page=page)
    try:
        added = log_replacement(page)
    except NothingLogged as exc:
        raise NothingLogged(
            f"Removed {removed['removed']!r} from {removed['meal']}, but the "
            f"replacement did not log: {exc} {removed['removed']!r} is no longer "
            "in the diary; log it again to restore it.",
            exc.day,
        ) from exc
    except UnverifiedAdd as exc:
        raise UnverifiedAdd(
            f"Removed {removed['removed']!r} from {removed['meal']}, then: {exc} "
            f"If the replacement is not there either, log {removed['removed']!r} "
            "again to restore it.",
            exc.day,
        ) from exc
    except Exception as exc:
        # A DiaryLookupError, so the session refresh never re-runs the delete.
        raise ReplacementFailed(
            f"Removed {removed['removed']!r} from {removed['meal']}, but adding "
            f"the replacement failed ({exc}). {removed['removed']!r} is no longer "
            "in the diary; log it again to restore it.",
            day,
        ) from exc
    return {"removed": removed["removed"], **added}


def _replacement_choices(draft: dict, amount: str | float | None) -> dict:
    return {
        "removed": None,
        "logged": None,
        "needs_choice": True,
        "next_step": (
            "nothing was changed; call fitness_modify_food again with the "
            f"same query plus draft_id and option. {_amount_hint(amount)}"
        ),
        **draft,
    }


def modify_food(
    client,
    store,
    day: date,
    meal: str,
    *,
    query: str,
    new_query: str | None = None,
    quantity: float | None = None,
    amount: str | float | None = None,
    draft_id: str | None = None,
    option: int | None = None,
    serving: int | None = None,
    eaten_at: time | None = None,
) -> dict:
    check_quantity_or_amount(quantity, amount)
    if draft_id is not None:
        if option is None:
            raise ValueError("option is required with draft_id")
        body, food = _draft_choice(
            store, draft_id, option, serving=serving, amount=amount
        )
        resolved = resolve_quantity(food, quantity, amount, body["quantity"])
        return _replace_entry(
            client,
            day,
            meal,
            query=query,
            log_replacement=lambda page: _log_choice(
                client,
                store,
                body,
                food,
                quantity=resolved,
                meal=meal,
                day=day,
                eaten_at=eaten_at,
                page=page,
            ),
        )
    replacement_query = new_query or query
    food, search_results = _unambiguous_food(client, store, replacement_query, amount)
    if food is None:
        draft = draft_food(
            client,
            store,
            replacement_query,
            day,
            meal=meal,
            quantity=1.0 if quantity is None else quantity,
            limit=BARE_QUERY_LIMIT,
            search_results=search_results,
        )
        return _replacement_choices(draft, amount)
    resolved = resolve_quantity(food, quantity, amount)
    result = _replace_entry(
        client,
        day,
        meal,
        query=query,
        log_replacement=lambda page: log_exact(
            client,
            food,
            day,
            meal,
            quantity=resolved,
            eaten_at=eaten_at,
            page=page,
        ),
    )
    return {**result, "source": food["source"]}
