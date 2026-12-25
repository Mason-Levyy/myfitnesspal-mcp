from datetime import date
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field

from . import diary
from .custom_items import KINDS, ListCutOff, nutrition_per, shown_name, tab_rows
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

Amount = Annotated[float, Field(ge=0, allow_inf_nan=False)]
PositiveAmount = Annotated[float, Field(gt=0, allow_inf_nan=False)]


class FoodNutrition(BaseModel):
    """Per serving, in grams, except calories and sodium (mg)."""

    model_config = ConfigDict(extra="forbid")

    calories: Amount
    protein: Amount
    carbs: Amount
    fat: Amount
    fiber: Amount | None = None
    sugar: Amount | None = None
    sodium: Amount | None = None
    saturated_fat: Amount | None = None


class RecipeIngredient(BaseModel):
    """One food in a recipe: `quantity` of the food's `serving`."""

    model_config = ConfigDict(extra="forbid", coerce_numbers_to_str=True)

    external_id: Annotated[str, Field(min_length=1)]
    quantity: PositiveAmount = 1
    serving: str | None = None


class InvalidItem(DiaryLookupError):
    pass


def _required_name(name: str) -> str:
    title = collapse_whitespace(name)
    if not title:
        raise ValueError("name is required")
    return title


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


def _serving_measure(serving_amount: str | None) -> list[tuple[float, str]]:
    if serving_amount is None:
        return []
    measured = measure(serving_amount)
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


def _nutritional_contents(nutrition: FoodNutrition) -> dict:
    given = nutrition.model_dump(exclude_none=True)
    return {
        "energy": {"unit": "calories", "value": given.pop("calories")},
        "carbohydrates": given.pop("carbs"),
        **given,
    }


def create_food(
    client,
    name: str,
    nutrition: FoodNutrition,
    *,
    brand: str | None = None,
    serving_size: float = 1,
    serving_unit: str = "serving",
    serving_amount: str | None = None,
) -> dict:
    title = _required_name(name)
    unit = collapse_whitespace(serving_unit)
    if not unit:
        raise ValueError("serving_unit can't be blank")
    sizes = [(serving_size, unit), *_serving_measure(serving_amount)]
    brand_name = collapse_whitespace(brand or "")
    item = _food_item(
        title, _nutritional_contents(nutrition), brand_name or None, sizes
    )
    taken = _existing(client, "foods", shown_name(item))
    if taken:
        raise InvalidItem(f"a custom food named {taken[0]!r} already exists")
    resp = client.session.post(
        api_url(client, "foods"), json={"items": [item]}, headers=json_headers(client)
    )
    require_status(resp, "/v2/foods", (200, 201))
    made = resp.json()["items"][0]
    return {
        "kind": "food",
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


def create_meal(client, name: str, day: date, meal: str) -> dict:
    title = _required_name(name)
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
    saved_name, details = saved
    ingredients = details["ingredients"]
    return {
        "kind": "meal",
        "id": details["id"],
        "name": saved_name,
        "ingredients": ingredients and [food["name"] for food in ingredients],
    }


def _ingredient_serving(
    external_id: str, sizes: list[dict], wanted: str | None
) -> dict:
    labelled = [{**size, "label": serving_label(size)} for size in sizes]
    choices = "; ".join(size["label"] for size in labelled)
    if not wanted:
        if len(sizes) == 1:
            return sizes[0]
        raise InvalidItem(
            f"food {external_id} has several serving sizes; name one as "
            f"`serving`: {choices}"
        )
    found = matching(labelled, wanted, "unit")
    if len(found) != 1:
        found = matching(labelled, wanted, "label") or found
    if len(found) == 1:
        return found[0]
    problem = "matches several servings" if found else "matches no serving"
    raise InvalidItem(f"{wanted!r} {problem} of food {external_id}: {choices}")


def _recipe_line(client, ingredient: RecipeIngredient) -> dict:
    external_id = ingredient.external_id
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
    chosen = _ingredient_serving(external_id, sizes, ingredient.serving)
    return {
        "food": {"id": food["id"], "version": food["version"]},
        "serving_size": {
            "value": chosen["value"],
            "unit": chosen["unit"],
            "nutrition_multiplier": chosen["nutrition_multiplier"],
        },
        "servings": ingredient.quantity,
    }


def create_recipe(
    client, name: str, servings: float, ingredients: list[RecipeIngredient]
) -> dict:
    title = _required_name(name)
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
        "kind": "recipe",
        "id": made.get("id"),
        "name": collapse_whitespace(made.get("name") or title),
        "servings": made_servings,
        "nutrition_total": nutrition_per(contents),
        "nutrition_per_serving": nutrition_per(contents, made_servings),
    }
