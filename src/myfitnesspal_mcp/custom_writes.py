from datetime import date

from . import diary
from .custom_items import (
    KINDS,
    MACRO_KEYS,
    ListCutOff,
    nutrition_per,
    shown_name,
    single_kind,
    tab_rows,
)
from .entry_matching import (
    DiaryLookupError,
    collapse_whitespace,
    find_entries,
    matching,
)
from .food_search import serving_label
from .mfp_web import (
    ORIGIN,
    api_url,
    get_document,
    json_headers,
    require_status,
    site_url,
)
from .serving_amount import measure

OPTIONAL_NUTRIENTS = ("fiber", "sugar", "sodium", "saturated_fat")


class InvalidItem(DiaryLookupError):
    pass


def _number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _positive(value) -> bool:
    return _number(value) and value > 0


def _named_items(client, plural: str) -> list[tuple[str, dict]]:
    """The tabs page through every item, so they still have all the names when
    the details list is cut off (100 saved meals)."""
    kind = KINDS[plural]
    try:
        return kind.read_details(client)
    except ListCutOff:
        return [(row["name"], kind.empty_details) for row in tab_rows(client, plural)]


def _existing(client, plural: str, title: str) -> tuple[str, dict] | None:
    for name, details in _named_items(client, plural):
        if name.lower() == title.lower():
            return name, details
    return None


def _serving_measure(serving_amount) -> list[tuple[float, str]]:
    if serving_amount is None:
        return []
    measured = measure(serving_amount) if isinstance(serving_amount, str) else None
    if measured is None:
        raise ValueError(
            f"could not read serving_amount {serving_amount!r}: it is the weight or "
            "volume of one serving, a positive number and a unit, like '40 g' or "
            "'250 ml'"
        )
    return [measured]


def _food_item(
    name: str, nutrition: dict, brand: str | None, sizes: list[tuple[float, str]]
) -> dict:
    item = {
        "description": name,
        "public": False,
        "serving_sizes": [
            {"value": value, "unit": unit, "nutrition_multiplier": 1}
            for value, unit in sizes
        ],
        "nutritional_contents": nutrition,
    }
    if brand:
        item["brand_name"] = brand
    return item


def _food_nutrition(nutrition: dict | None) -> dict:
    given = nutrition or {}
    unknown = set(given) - set(MACRO_KEYS) - set(OPTIONAL_NUTRIENTS)
    if unknown:
        raise ValueError(
            f"unknown nutrition keys {sorted(unknown)}; use "
            f"{', '.join(MACRO_KEYS + OPTIONAL_NUTRIENTS)}"
        )
    for key in MACRO_KEYS:
        if given.get(key) is None:
            raise ValueError(f"nutrition.{key} is required and must be zero or more")
    for key, value in given.items():
        if value is not None and (not _number(value) or value < 0):
            raise ValueError(
                f"nutrition.{key} must be a number, zero or more, not {value!r}"
            )
    return {
        "energy": {"unit": "calories", "value": given["calories"]},
        "protein": given["protein"],
        "carbohydrates": given["carbs"],
        "fat": given["fat"],
        **{key: given[key] for key in OPTIONAL_NUTRIENTS if given.get(key) is not None},
    }


def create_food(
    client,
    name: str,
    nutrition: dict | None,
    *,
    brand: str | None = None,
    serving_size: float = 1,
    serving_unit: str = "serving",
    serving_amount: str | None = None,
) -> dict:
    unit = collapse_whitespace(serving_unit or "")
    if not _positive(serving_size) or not unit:
        raise ValueError("serving_size must be above zero and serving_unit set")
    sizes = [(serving_size, unit), *_serving_measure(serving_amount)]
    brand_name = collapse_whitespace(brand or "")
    item = _food_item(name, _food_nutrition(nutrition), brand_name or None, sizes)
    taken = _existing(client, "foods", shown_name(item))
    if taken:
        raise InvalidItem(f"a custom food named {taken[0]!r} already exists")
    resp = client.session.post(
        api_url(client, "foods"), json={"items": [item]}, headers=json_headers(client)
    )
    require_status(resp, "/v2/foods", (200, 201))
    made = resp.json()["items"][0]
    return {
        "id": made.get("id"),
        "version": made.get("version"),
        "name": shown_name(made),
    }


def _meal_form_fields(client, page_url: str) -> dict:
    forms = get_document(client, page_url).xpath("//form[@action='/meal/create']")
    if not forms:
        raise RuntimeError("couldn't read MyFitnessPal's save-meal form")
    return {
        field.get("name"): field.get("value") or ""
        for field in forms[0].xpath(".//input")
        if field.get("name")
    }


def create_meal(client, title: str, day: date, meal: str) -> dict:
    taken = _existing(client, "meals", title)
    if taken:
        raise InvalidItem(f"a saved meal named {taken[0]!r} already exists")
    doc, _ = diary.diary_page(client, day)
    meal_id, header = diary.resolve_meal(doc, meal)
    if not find_entries(diary.diary_entries(doc), "", header):
        raise InvalidItem(
            f"nothing is logged in {header} on {day.isoformat()}; log the foods first"
        )
    page_url = site_url(
        client, "meal/new", params={"date": day.isoformat(), "meal": meal_id}
    )
    fields = _meal_form_fields(client, page_url)
    fields["meal[description]"] = title
    resp = client.session.post(
        site_url(client, "meal/create"),
        data=fields,
        headers={"Origin": ORIGIN, "Referer": page_url},
        allow_redirects=False,
    )
    require_status(resp, "/meal/create", (200, 201, 302, 303))
    saved = _existing(client, "meals", title)
    if saved is None:
        raise InvalidItem(f"MyFitnessPal did not save the meal {title!r}")
    name, details = saved
    ingredients = details["ingredients"]
    return {
        "meal_id": details["meal_id"],
        "name": name,
        "ingredients": ingredients and [food["name"] for food in ingredients],
    }


def _ingredient_serving(external_id: str, sizes: list[dict], wanted) -> dict:
    labelled = [{**size, "label": serving_label(size)} for size in sizes]
    choices = "; ".join(size["label"] for size in labelled)
    if not wanted:
        if len(sizes) == 1:
            return sizes[0]
        raise InvalidItem(
            f"food {external_id} has several serving sizes; name one as "
            f"`serving`: {choices}"
        )
    found = matching(labelled, str(wanted), "unit")
    if len(found) != 1:
        found = matching(labelled, str(wanted), "label") or found
    if len(found) == 1:
        return found[0]
    problem = "matches several servings" if found else "matches no serving"
    raise InvalidItem(f"{wanted!r} {problem} of food {external_id}: {choices}")


def _recipe_line(client, ingredient: dict) -> dict:
    external_id = str(ingredient.get("external_id") or "")
    if not external_id:
        raise InvalidItem(
            "each ingredient needs an external_id from a fitness_search_food result"
        )
    quantity = ingredient.get("quantity")
    if quantity is None:
        quantity = 1
    if not _positive(quantity):
        raise ValueError(
            f"ingredient {external_id} quantity must be above 0, not {quantity!r}"
        )
    resp = client.session.get(
        api_url(client, f"foods/{external_id}", fields=("serving_sizes",)),
        headers=json_headers(client),
    )
    if resp.status_code in (400, 404):
        raise InvalidItem(
            f"MyFitnessPal has no food with external_id {external_id!r}; take each "
            "ingredient's external_id from a fitness_search_food result"
        )
    resp.raise_for_status()
    food = resp.json()["item"]
    sizes = food.get("serving_sizes") or []
    if not sizes:
        raise InvalidItem(f"food {external_id} has no serving sizes to measure it by")
    chosen = _ingredient_serving(external_id, sizes, ingredient.get("serving"))
    return {
        "food": {"id": food["id"], "version": food["version"]},
        "serving_size": {
            "value": chosen["value"],
            "unit": chosen["unit"],
            "nutrition_multiplier": chosen["nutrition_multiplier"],
        },
        "servings": quantity,
    }


def create_recipe(
    client, title: str, servings: float | None, ingredients: list[dict] | None
) -> dict:
    if not _positive(servings):
        raise ValueError("servings must be above zero")
    if not ingredients:
        raise ValueError("a recipe needs at least one ingredient")
    taken = _existing(client, "recipes", title)
    if taken:
        raise InvalidItem(f"a recipe named {taken[0]!r} already exists")
    lines = [_recipe_line(client, ingredient) for ingredient in ingredients]
    item = {"name": title, "servings": servings, "public": False, "ingredients": lines}
    resp = client.session.post(
        api_url(client, "recipes"), json={"items": [item]}, headers=json_headers(client)
    )
    require_status(resp, "/v2/recipes", (200, 201))
    made = resp.json()["items"][0]
    made_servings = made.get("servings") or servings
    contents = made.get("nutritional_contents") or {}
    return {
        "recipe_id": made.get("id"),
        "name": collapse_whitespace(made.get("name") or title),
        "servings": made_servings,
        "nutrition_total": nutrition_per(contents),
        "nutrition_per_serving": nutrition_per(contents, made_servings),
    }


def create_custom(client, kind: str, name: str, *, day: date, **fields) -> dict:
    plural = single_kind(kind)
    allowed = KINDS[plural].create_fields
    stray = {key for key, value in fields.items() if value is not None} - allowed
    if stray:
        raise ValueError(
            f"{', '.join(sorted(stray))} don't apply to kind={kind!r}; it takes "
            f"{', '.join(sorted(allowed))}"
        )
    title = collapse_whitespace(name or "")
    if not title:
        raise ValueError("name is required")
    if plural == "foods":
        sizes = {
            key: fields[key]
            for key in ("serving_size", "serving_unit", "serving_amount")
            if fields.get(key) is not None
        }
        made = create_food(
            client, title, fields.get("nutrition"), brand=fields.get("brand"), **sizes
        )
    elif plural == "meals":
        if not fields.get("meal"):
            raise ValueError("kind='meal' needs `meal`: the diary meal to save")
        made = create_meal(client, title, day, fields["meal"])
    else:
        made = create_recipe(
            client, title, fields.get("servings"), fields.get("ingredients")
        )
    return {"kind": KINDS[plural].singular, **made}
