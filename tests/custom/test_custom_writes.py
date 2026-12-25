import asyncio
import datetime
from pathlib import Path

import pytest
from mcp.server.mcpserver.exceptions import ToolError

from myfitnesspal_mcp import custom_writes, diary, food_search, mfp_client, server

TODAY = datetime.date(2026, 7, 8)
FIXTURES = Path(__file__).parent.parent / "fixtures"

OAT_BAR = {
    "items": [
        {
            "id": "6001",
            "version": "6001",
            "brand_name": "Home",
            "description": "Oat bar",
        }
    ]
}
OAT_BAR_NUTRITION = {"calories": 210, "protein": 9, "carbs": 30, "fat": 7, "fiber": 4}
BANANA_FOOD = {
    "item": {
        "id": "999",
        "version": "12",
        "serving_sizes": [
            {"value": 1.0, "unit": "medium", "nutrition_multiplier": 1.0},
            {"value": 1.0, "unit": "cup, sliced", "nutrition_multiplier": 1.5},
        ],
    }
}
BANANA_BREAD = {
    "items": [
        {
            "id": "7002",
            "name": "Banana bread",
            "servings": 8.0,
            "nutritional_contents": {
                "energy": {"unit": "calories", "value": 1600.0},
                "protein": 24.0,
                "carbohydrates": 280.0,
                "fat": 40.0,
            },
        }
    ]
}


def posts(client, fragment):
    return [c for c in client.session.calls if c[0] == "POST" and fragment in c[1]]


def create_food(client, name, nutrition=OAT_BAR_NUTRITION, **fields):
    return custom_writes.create_food(
        client, name, custom_writes.FoodNutrition(**nutrition), **fields
    )


def create_meal(client, name, meal="breakfast"):
    return custom_writes.create_meal(client, name, TODAY, meal)


def create_recipe(client, *ingredients, name="Bread", servings=1):
    return custom_writes.create_recipe(
        client,
        name,
        servings,
        [custom_writes.RecipeIngredient(**ingredient) for ingredient in ingredients],
    )


def call_tool(tool, /, **arguments):
    return asyncio.run(server.mcp.call_tool(tool, arguments))


@pytest.fixture
def food_api(client, make_response):
    client.session.route(
        "GET", "api/services/users/foods/mine", make_response(json_data=[])
    )
    client.session.route("POST", "v2/foods", make_response(json_data=OAT_BAR))
    return client


def test_create_food_posts_a_private_v2_food(food_api):
    client = food_api
    result = create_food(
        client,
        "Oat bar",
        brand="Home",
        serving_unit="bar",
    )
    assert result == {
        "kind": "food",
        "id": "6001",
        "version": "6001",
        "name": "Home - Oat bar",
    }
    _, url, kwargs = posts(client, "v2/foods")[-1]
    assert url == "https://api.myfitnesspal.com/v2/foods"
    item = kwargs["json"]["items"][0]
    assert item["public"] is False
    assert item["brand_name"] == "Home"
    assert item["serving_sizes"] == [
        {"value": 1, "unit": "bar", "nutrition_multiplier": 1}
    ]
    assert item["nutritional_contents"] == {
        "energy": {"unit": "calories", "value": 210},
        "protein": 9,
        "carbohydrates": 30,
        "fat": 7,
        "fiber": 4,
    }
    assert kwargs["headers"]["Authorization"] == "Bearer fake-token"


def test_create_food_refuses_a_name_already_used(food_api, make_response, my_food):
    food_api.session.route(
        "GET",
        "api/services/users/foods/mine",
        make_response(json_data=[my_food("5", "Home", "Oat  Bar", 210)]),
    )
    with pytest.raises(custom_writes.InvalidItem, match="'Home - Oat Bar' already"):
        create_food(food_api, "oat bar", brand="home")
    assert not posts(food_api, "v2/foods")


def test_create_food_allows_the_same_name_under_another_brand(
    food_api, make_response, my_food
):
    food_api.session.route(
        "GET",
        "api/services/users/foods/mine",
        make_response(json_data=[my_food("5", "Store", "Oat bar", 210)]),
    )
    create_food(food_api, "Oat bar", brand="Home")
    assert len(posts(food_api, "v2/foods")) == 1


def test_create_food_adds_a_weight_or_volume_serving(food_api):
    create_food(
        food_api,
        "Oat bar",
        serving_unit="bar",
        serving_amount="40 grams",
    )
    item = posts(food_api, "v2/foods")[-1][2]["json"]["items"][0]
    assert item["serving_sizes"] == [
        {"value": 1, "unit": "bar", "nutrition_multiplier": 1},
        {"value": 40, "unit": "g", "nutrition_multiplier": 1},
    ]


@pytest.mark.parametrize("amount", ["40", "a handful", "0 g"])
def test_create_food_refuses_an_unreadable_serving_amount(client, amount):
    with pytest.raises(ValueError, match="could not read serving_amount"):
        create_food(client, "Bar", serving_amount=amount)
    assert client.session.calls == []


@pytest.fixture
def meal_saving(client, make_response):
    saved = [{"meal_id": 77, "description": "Office breakfast", "foods": []}]

    def meals(calls):
        created = any(m == "POST" and "meal/create" in url for m, url, _ in calls)
        return make_response(json_data=saved if created else [])

    client.session.route("GET", "api/services/users/meals/mine", meals)
    client.session.route(
        "GET", "meal/new", make_response(text=(FIXTURES / "meal_new.html").read_text())
    )
    client.session.route("POST", "meal/create", make_response(status_code=302))
    return client


def test_create_meal_saves_a_diary_meal_and_confirms_it(meal_saving):
    result = create_meal(meal_saving, "Office breakfast")
    assert result["kind"] == "meal"
    assert result["id"] == 77
    _, _, kwargs = posts(meal_saving, "meal/create")[-1]
    assert kwargs["data"]["meal[description]"] == "Office breakfast"
    assert kwargs["data"]["authenticity_token"] == "MEALFORMTOKEN"
    page = [url for m, url, _ in meal_saving.session.calls if "meal/new" in url][-1]
    assert "meal=0" in page and "date=2026-07-08" in page


def test_create_meal_finds_a_custom_meal_by_name(
    meal_saving, custom_meals_diary_html, make_response
):
    meal_saving.session.route(
        "GET", "food/diary?date=", make_response(text=custom_meals_diary_html)
    )
    doc = diary.diary_page(meal_saving, TODAY)[0]
    position, header = diary.resolve_meal(doc, diary.meal_headers(doc)[1])
    create_meal(meal_saving, "Office breakfast", header)
    page = [url for m, url, _ in meal_saving.session.calls if "meal/new" in url][-1]
    assert f"meal={position}" in page


def test_create_meal_refuses_an_empty_diary_meal(meal_saving):
    with pytest.raises(custom_writes.InvalidItem, match="nothing is logged in Dinner"):
        custom_writes.create_meal(meal_saving, "Dinner plate", TODAY, "dinner")
    assert not posts(meal_saving, "meal/create")


def test_create_meal_refuses_a_duplicate_name(client, make_response):
    existing = [{"meal_id": 5, "description": "Office breakfast", "foods": []}]
    client.session.route(
        "GET", "api/services/users/meals/mine", make_response(json_data=existing)
    )
    with pytest.raises(custom_writes.InvalidItem, match="already exists"):
        custom_writes.create_meal(client, "office breakfast", TODAY, "breakfast")


@pytest.fixture
def full_meal_list(meal_saving, make_response, my_foods_tab, paged):
    def route(*names):
        def tab(calls):
            created = any(m == "POST" and "meal/create" in url for m, url, _ in calls)
            shown = (*names, "Office breakfast") if created else names
            return paged(my_foods_tab(*shown))(calls)

        full = [{"meal_id": n, "description": f"Meal {n}"} for n in range(100)]
        meal_saving.session.route(
            "GET", "api/services/users/meals/mine", make_response(json_data=full)
        )
        meal_saving.session.route("GET", "food/load_meals", tab)
        return meal_saving

    return route


def test_create_meal_still_works_when_the_saved_meal_list_is_cut_off(full_meal_list):
    client = full_meal_list("Meal 1", "Meal 2")
    result = create_meal(client, "Office breakfast")
    assert result == {
        "kind": "meal",
        "id": None,
        "name": "Office breakfast",
        "ingredients": None,
    }
    assert len(posts(client, "meal/create")) == 1


def test_create_meal_finds_a_duplicate_past_the_cut_off_list(full_meal_list):
    client = full_meal_list("Meal 1", "Office Breakfast")
    with pytest.raises(custom_writes.InvalidItem, match="'Office Breakfast' already"):
        create_meal(client, "office breakfast")
    assert not posts(client, "meal/create")


def test_create_meal_error_after_the_post_never_triggers_a_retry(client, make_response):
    client.session.route(
        "GET", "api/services/users/meals/mine", make_response(json_data=[])
    )
    client.session.route(
        "GET", "meal/new", make_response(text=(FIXTURES / "meal_new.html").read_text())
    )
    client.session.route("POST", "meal/create", make_response(status_code=302))
    with pytest.raises(custom_writes.InvalidItem, match="did not save") as raised:
        custom_writes.create_meal(client, "Session snack", TODAY, "breakfast")
    assert not mfp_client.is_auth_error(raised.value)


@pytest.fixture
def recipe_api(client, make_response):
    client.session.route("GET", "v2/foods/999", make_response(json_data=BANANA_FOOD))
    client.session.route("GET", "v2/recipes", make_response(json_data={"items": []}))
    client.session.route("POST", "v2/recipes", make_response(json_data=BANANA_BREAD))
    return client


def recipe_lines(client):
    _, _, kwargs = posts(client, "v2/recipes")[-1]
    return kwargs["json"]["items"][0]


def test_create_recipe_uses_named_servings(recipe_api):
    result = create_recipe(
        recipe_api,
        {"external_id": "999", "quantity": 3, "serving": "cup"},
        name="Banana bread",
        servings=8,
    )
    assert result["kind"] == "recipe"
    assert result["id"] == "7002"
    assert result["nutrition_per_serving"]["calories"] == 200.0
    item = recipe_lines(recipe_api)
    assert item["name"] == "Banana bread"
    assert item["servings"] == 8
    assert item["public"] is False
    assert item["ingredients"] == [
        {
            "food": {"id": "999", "version": "12"},
            "serving_size": {
                "value": 1.0,
                "unit": "cup, sliced",
                "nutrition_multiplier": 1.5,
            },
            "servings": 3,
        }
    ]


def test_create_recipe_prefers_an_exact_serving(recipe_api):
    create_recipe(recipe_api, {"external_id": "999", "serving": "MEDIUM"})
    line = recipe_lines(recipe_api)["ingredients"][0]
    assert line["serving_size"]["unit"] == "medium"
    assert line["servings"] == 1


def test_create_recipe_tells_servings_in_the_same_unit_apart(recipe_api, make_response):
    sizes = [
        {"value": value, "unit": "gram", "nutrition_multiplier": value / 100}
        for value in (1.0, 100.0)
    ]
    food = {"item": {**BANANA_FOOD["item"], "serving_sizes": sizes}}
    recipe_api.session.route("GET", "v2/foods/999", make_response(json_data=food))
    with pytest.raises(custom_writes.InvalidItem, match="several.*1 gram; 100 gram"):
        create_recipe(recipe_api, {"external_id": "999", "serving": "gram"})
    create_recipe(recipe_api, {"external_id": "999", "serving": "100 gram"})
    assert recipe_lines(recipe_api)["ingredients"][0]["serving_size"] == sizes[1]


def test_create_recipe_needs_a_serving_when_a_food_has_several(recipe_api):
    with pytest.raises(custom_writes.InvalidItem, match="1 medium; 1 cup, sliced"):
        create_recipe(recipe_api, {"external_id": "999"})
    assert not posts(recipe_api, "v2/recipes")


def test_create_recipe_takes_a_foods_only_serving(recipe_api, make_response):
    only = {
        "item": {
            **BANANA_FOOD["item"],
            "serving_sizes": BANANA_FOOD["item"]["serving_sizes"][:1],
        }
    }
    recipe_api.session.route("GET", "v2/foods/999", make_response(json_data=only))
    create_recipe(recipe_api, {"external_id": "999"})
    assert (
        recipe_lines(recipe_api)["ingredients"][0]["serving_size"]["unit"] == "medium"
    )


def test_create_recipe_rejects_an_unknown_external_id(recipe_api, make_response):
    recipe_api.session.route("GET", "v2/foods/31337", make_response(status_code=404))
    with pytest.raises(custom_writes.InvalidItem, match="fitness_search_food"):
        create_recipe(recipe_api, {"external_id": "31337"}, name="Mystery")
    assert not posts(recipe_api, "v2/recipes")


def test_create_recipe_unknown_serving_lists_the_choices(recipe_api):
    with pytest.raises(custom_writes.InvalidItem, match="matches no serving"):
        create_recipe(recipe_api, {"external_id": "999", "serving": "tablespoon"})
    assert not posts(recipe_api, "v2/recipes")


def test_create_recipe_refuses_a_duplicate_name(recipe_api, make_response, recipes_api):
    recipe_api.session.route("GET", "v2/recipes", make_response(json_data=recipes_api))
    with pytest.raises(custom_writes.InvalidItem, match="already exists"):
        create_recipe(
            recipe_api, {"external_id": "999"}, name="turkey chili", servings=4
        )


def test_search_food_returns_the_external_id(client):
    client.add_food_details(999, calories=105.0, nutrition={}, serving_sizes=[])
    candidate = food_search.search_food(client, "banana", limit=1)[0]
    assert candidate["external_id"] == "999"


@pytest.mark.parametrize("create", [create_food, create_meal, create_recipe])
def test_create_refuses_a_blank_name(client, create):
    with pytest.raises(ValueError, match="name is required"):
        create(client, name="  ")
    assert not client.session.calls


def test_create_food_refuses_a_blank_serving_unit(client):
    with pytest.raises(ValueError, match="serving_unit can't be blank"):
        create_food(client, "Bar", serving_unit=" ")
    assert not client.session.calls


@pytest.fixture
def no_client(monkeypatch):
    def fail():
        raise AssertionError("arguments must be checked before connecting")

    monkeypatch.setattr(server.mfp_client, "get_client", fail)


@pytest.mark.parametrize(
    ("arguments", "message"),
    [
        ({"nutrition": {**OAT_BAR_NUTRITION, "calories": -5}}, "nutrition.calories"),
        ({"nutrition": {**OAT_BAR_NUTRITION, "sodium": -1}}, "nutrition.sodium"),
        ({"nutrition": {**OAT_BAR_NUTRITION, "kcal": 1}}, "nutrition.kcal"),
        ({"nutrition": {"calories": 1}}, "nutrition.protein"),
        ({"nutrition": OAT_BAR_NUTRITION, "serving_size": 0}, "serving_size"),
    ],
)
def test_create_custom_food_tool_names_the_bad_argument(no_client, arguments, message):
    with pytest.raises(ToolError, match=message):
        call_tool("fitness_create_custom_food", name="Bar", **arguments)


@pytest.mark.parametrize(
    ("ingredients", "message"),
    [
        ([], "ingredients"),
        ([{"external_id": "999", "amount": "150 g"}], "ingredients.0.amount"),
        ([{"external_id": "999", "quantity": 0}], "ingredients.0.quantity"),
        ([{"external_id": "999", "quantity": "two"}], "ingredients.0.quantity"),
        ([{"external_id": "999"}, {"quantity": 1}], "ingredients.1.external_id"),
    ],
)
def test_create_recipe_tool_names_the_bad_ingredient(no_client, ingredients, message):
    with pytest.raises(ToolError, match=message):
        call_tool(
            "fitness_create_recipe", name="Bread", servings=2, ingredients=ingredients
        )


def test_create_custom_food_tool_saves_the_food(food_api, monkeypatch):
    monkeypatch.setattr(server.mfp_client, "get_client", lambda: food_api)
    call_tool(
        "fitness_create_custom_food",
        name="Oat bar",
        nutrition=OAT_BAR_NUTRITION,
        serving_unit="bar",
        serving_amount="40 g",
    )
    item = posts(food_api, "v2/foods")[-1][2]["json"]["items"][0]
    assert item["nutritional_contents"]["carbohydrates"] == 30
    assert [size["unit"] for size in item["serving_sizes"]] == ["bar", "g"]


def test_create_saved_meal_tool_saves_the_diary_meal(meal_saving, monkeypatch):
    monkeypatch.setattr(server.mfp_client, "get_client", lambda: meal_saving)
    call_tool(
        "fitness_create_saved_meal",
        name="Office breakfast",
        meal="breakfast",
        date="2026-07-08",
    )
    assert len(posts(meal_saving, "meal/create")) == 1


def test_create_recipe_tool_takes_a_numeric_external_id(recipe_api, monkeypatch):
    monkeypatch.setattr(server.mfp_client, "get_client", lambda: recipe_api)
    call_tool(
        "fitness_create_recipe",
        name="Bread",
        servings=2,
        ingredients=[{"external_id": 999, "serving": "cup"}],
    )
    assert recipe_lines(recipe_api)["ingredients"][0]["servings"] == 1
