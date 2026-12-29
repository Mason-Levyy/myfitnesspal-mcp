from .custom_items import NARROW_HINT, NoSuchItem, all_recipes
from .entry_matching import collapse_whitespace, listed_names, matching
from .mfp_web import api_url, json_headers

# API name to ours. Vitamins, calcium and iron come back as a percentage of the
# daily value: spinach, 99 mg of calcium per 100 g, reads 9.9.
NUTRIENTS = {
    "protein": "protein",
    "carbohydrates": "carbs",
    "fat": "fat",
    "net_carbs": "net_carbs",
    "fiber": "fiber",
    "sugar": "sugar",
    "added_sugars": "added_sugars",
    "sugar_alcohols": "sugar_alcohols",
    "saturated_fat": "saturated_fat",
    "polyunsaturated_fat": "polyunsaturated_fat",
    "monounsaturated_fat": "monounsaturated_fat",
    "trans_fat": "trans_fat",
    "cholesterol": "cholesterol",
    "sodium": "sodium",
    "potassium": "potassium",
    "vitamin_a": "vitamin_a_percent_dv",
    "vitamin_c": "vitamin_c_percent_dv",
    "vitamin_d": "vitamin_d_percent_dv",
    "calcium": "calcium_percent_dv",
    "iron": "iron_percent_dv",
}
TAGS = ("courses", "categories", "cuisines", "cooking_methods", "dietary_needs")
# What MFP stores for a tag nobody filled in.
UNSET_TAGS = frozenset({"None", "Unknown", "None/Unknown", "Nothing Specific"})


def _nutrition(contents: dict, multiplier: float = 1.0) -> dict:
    values = {"calories": (contents.get("energy") or {}).get("value")}
    values.update({ours: contents.get(theirs) for theirs, ours in NUTRIENTS.items()})
    return {
        name: round(value * multiplier, 4)
        for name, value in values.items()
        if value is not None
    }


def _serving(size: dict) -> dict:
    value = size.get("value")
    return {
        "value": None if value is None else round(value, 4),
        "unit": size.get("unit"),
    }


def _other_servings(sizes: list[dict], used: dict) -> list[dict]:
    """Relative to the serving the recipe uses. Significant digits instead of
    decimals, because MFP's sizes run from milligrams to whole containers."""
    base = used.get("nutrition_multiplier")
    if not base:
        return []
    return [
        {
            **_serving(size),
            "nutrition_multiplier": float(f"{size['nutrition_multiplier'] / base:.6g}"),
        }
        for size in sizes
        if size.get("nutrition_multiplier") and size != used
    ]


def _ingredient(line: dict, include_other_servings: bool) -> dict:
    food = line.get("food") or {}
    used = line.get("serving_size") or {}
    contents = food.get("nutritional_contents")
    multiplier = used.get("nutrition_multiplier")
    known = contents and multiplier is not None
    ingredient = {
        "name": collapse_whitespace(
            food.get("description") or line.get("raw_text") or ""
        ),
        "brand": collapse_whitespace(food.get("brand_name") or "") or None,
        "external_id": food.get("id"),
        "verified": food.get("verified"),
        "quantity": line.get("servings"),
        "serving": _serving(used),
        "nutrition_per_serving": _nutrition(contents, multiplier) if known else None,
    }
    if include_other_servings:
        ingredient["other_servings"] = _other_servings(
            food.get("serving_sizes") or [], used
        )
    return ingredient


def _optional_details(recipe: dict) -> dict:
    details = {
        "source_url": recipe.get("source_url"),
        "image_urls": recipe.get("source_image_urls"),
        "prep_time_minutes": recipe.get("prep_time_minutes"),
    }
    for tag in TAGS:
        details[tag] = [
            value for value in recipe.get(tag) or [] if value not in UNSET_TAGS
        ]
    return {name: value for name, value in details.items() if value}


def _recipe(recipe: dict, include_other_servings: bool) -> dict:
    servings = recipe.get("servings") or 1.0
    contents = recipe.get("nutritional_contents") or {}
    return {
        "id": recipe.get("id"),
        "name": collapse_whitespace(recipe.get("name") or ""),
        "recipe_servings": servings,
        **_optional_details(recipe),
        "nutrition_per_serving": _nutrition(contents, 1 / servings),
        "nutrition_total": _nutrition(contents),
        "ingredients": [
            _ingredient(line, include_other_servings)
            for line in recipe.get("ingredients") or []
        ],
    }


def _recipe_by_id(client, recipe_id: str) -> dict:
    missing = NoSuchItem(
        f"MyFitnessPal has no recipe with id {recipe_id!r}; take the id from "
        "fitness_list_custom, or pass the recipe's name"
    )
    # MFP's recipe ids are numbers; anything else could change the URL's path.
    if not (recipe_id.isascii() and recipe_id.isdigit()):
        raise missing
    resp = client.session.get(
        api_url(client, f"recipes/{recipe_id}"), headers=json_headers(client)
    )
    if resp.status_code in (400, 404):
        raise missing
    resp.raise_for_status()
    return resp.json()["item"]


def _recipes_by_name(client, name: str) -> list[dict]:
    """Namesakes all come back, since MFP lets several recipes share a name."""
    recipes = [
        {**recipe, "name": collapse_whitespace(recipe.get("name") or "")}
        for recipe in all_recipes(client)
    ]
    found = matching(recipes, name, "name")
    if not found:
        raise NoSuchItem(
            f"no recipe matches {name!r}; pick one from: "
            f"{listed_names(recipes, NARROW_HINT)}"
        )
    if len({recipe["name"].lower() for recipe in found}) > 1:
        raise NoSuchItem(
            f"{name!r} matches several recipes: {listed_names(found, NARROW_HINT)}. "
            "Use one exact name."
        )
    return found


def get_recipe(
    client,
    name: str | None = None,
    recipe_id: str | int | None = None,
    *,
    include_other_servings: bool = False,
) -> dict:
    title = collapse_whitespace(name or "")
    wanted_id = str(recipe_id).strip() if recipe_id is not None else ""
    if bool(title) == bool(wanted_id):
        raise ValueError("pass either name or recipe_id")
    if wanted_id:
        found = [_recipe_by_id(client, wanted_id)]
    else:
        found = _recipes_by_name(client, title)
    return {"recipes": [_recipe(recipe, include_other_servings) for recipe in found]}
