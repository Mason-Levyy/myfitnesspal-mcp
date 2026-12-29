import asyncio

import pytest

from myfitnesspal_mcp import custom_items, custom_recipes, mfp_client, server

TURKEY = {
    "food": {
        "id": "3001",
        "brand_name": "Butcher",
        "description": "Ground  Turkey",
        "verified": True,
        "serving_sizes": [
            {"value": 4.0, "unit": "oz", "nutrition_multiplier": 2.0},
            {"value": 1.100000023841858, "unit": "lb", "nutrition_multiplier": 9.0},
            {"value": 1.0, "unit": "milligram", "nutrition_multiplier": 0.0},
        ],
        "nutritional_contents": {
            "energy": {"unit": "calories", "value": 200.0},
            "protein": 20.000000298,
            "carbohydrates": 0.0,
            "fat": 5.0,
            "net_carbs": 0.0,
            "added_sugars": 0.5,
            "sugar_alcohols": 0.25,
            "sodium": 80.0,
            "calcium": 2.0,
            "vitamin_d": 1.0,
        },
    },
    "serving_size": {"value": 4.0, "unit": "oz", "nutrition_multiplier": 2.0},
    "servings": 3.0,
}


def get(client, name=None, recipe_id=None):
    return custom_recipes.get_recipe(client, name, recipe_id)["recipes"]


def route_recipes(client, make_response, *recipes):
    client.session.route(
        "GET", "v2/recipes", make_response(json_data={"items": list(recipes)})
    )


@pytest.fixture
def full_chili(library, make_response, chili):
    route_recipes(library, make_response, {**chili, "ingredients": [TURKEY]})
    return library


def test_an_ingredient_has_its_quantity_serving_and_nutrition(full_chili):
    [chili] = get(full_chili, "turkey chili")
    assert chili["ingredients"] == [
        {
            "name": "Ground Turkey",
            "brand": "Butcher",
            "external_id": "3001",
            "verified": True,
            "quantity": 3.0,
            "serving": {"value": 4.0, "unit": "oz"},
            "nutrition_per_serving": {
                "calories": 400.0,
                "protein": 40.0,
                "carbs": 0.0,
                "fat": 10.0,
                "net_carbs": 0.0,
                "added_sugars": 1.0,
                "sugar_alcohols": 0.5,
                "sodium": 160.0,
                "vitamin_d_percent_dv": 2.0,
                "calcium_percent_dv": 4.0,
            },
        }
    ]


def test_other_servings_are_added_on_request(full_chili):
    [chili] = custom_recipes.get_recipe(
        full_chili, "Turkey Chili", include_other_servings=True
    )["recipes"]
    assert chili["ingredients"][0]["other_servings"] == [
        {"value": 1.1, "unit": "lb", "nutrition_multiplier": 4.5}
    ]


def test_recipe_nutrition_is_given_in_total_and_per_serving(full_chili):
    [chili] = get(full_chili, "Turkey Chili")
    assert (chili["id"], chili["name"]) == ("7001", "Turkey Chili")
    assert chili["recipe_servings"] == 4.0
    assert chili["nutrition_total"]["calories"] == 1600.0
    assert chili["nutrition_per_serving"]["calories"] == 400.0


def test_an_ingredient_with_nothing_but_typed_text_is_kept(
    library, make_response, chili
):
    line = {"food": {}, "raw_text": "a pinch of love", "serving_size": None}
    route_recipes(library, make_response, {**chili, "ingredients": [line]})
    [recipe] = get(library, "Turkey Chili")
    assert recipe["ingredients"] == [
        {
            "name": "a pinch of love",
            "brand": None,
            "external_id": None,
            "verified": None,
            "quantity": None,
            "serving": {"value": None, "unit": None},
            "nutrition_per_serving": None,
        }
    ]


def test_optional_details_are_given_only_when_set(library, make_response, chili):
    filled = {
        **chili,
        "source_url": "https://example.com/chili",
        "source_image_urls": ["https://example.com/chili.jpg"],
        "prep_time_minutes": 20,
        "courses": ["Main Dishes"],
        "cuisines": ["Nothing Specific", "Tex-Mex"],
    }
    unset = {
        **chili,
        "name": "Plain Rice",
        "prep_time_minutes": 0,
        "cooking_methods": ["None"],
        "categories": ["Unknown"],
        "cuisines": ["Nothing Specific"],
        "dietary_needs": ["None/Unknown"],
    }
    route_recipes(library, make_response, filled, unset)
    [chili_item], [rice] = get(library, "Turkey Chili"), get(library, "Plain Rice")
    assert chili_item["source_url"] == "https://example.com/chili"
    assert chili_item["image_urls"] == ["https://example.com/chili.jpg"]
    assert chili_item["prep_time_minutes"] == 20
    assert chili_item["courses"] == ["Main Dishes"]
    assert chili_item["cuisines"] == ["Tex-Mex"]
    assert set(rice) == {
        "id",
        "name",
        "recipe_servings",
        "nutrition_total",
        "nutrition_per_serving",
        "ingredients",
    }


@pytest.mark.parametrize("recipe_id", ["7001", 7001])
def test_an_id_reads_only_that_recipe(client, make_response, chili, recipe_id):
    client.session.route(
        "GET", "v2/recipes/7001", make_response(json_data={"item": chili})
    )
    [recipe] = get(client, recipe_id=recipe_id)
    assert recipe["name"] == "Turkey Chili"
    urls = [url for _, url, _ in client.session.calls]
    assert urls == ["https://api.myfitnesspal.com/v2/recipes/7001"]


@pytest.mark.parametrize("status", [400, 404])
def test_an_unknown_id_says_where_ids_come_from(client, make_response, status):
    client.session.route("GET", "v2/recipes/9", make_response(status_code=status))
    with pytest.raises(custom_items.NoSuchItem, match="fitness_list_custom") as raised:
        get(client, recipe_id="9")
    assert not mfp_client.is_auth_error(raised.value)


def test_an_id_that_is_not_a_number_is_never_requested(client):
    with pytest.raises(custom_items.NoSuchItem):
        get(client, recipe_id="../users/1")
    assert client.session.calls == []


def test_recipes_sharing_the_exact_name_all_come_back(library, make_response, chili):
    route_recipes(library, make_response, {**chili, "id": "a"}, {**chili, "id": "b"})
    assert [recipe["id"] for recipe in get(library, "Turkey Chili")] == ["a", "b"]


def test_a_name_matching_different_recipes_is_refused(library, make_response, chili):
    route_recipes(library, make_response, chili, {**chili, "name": "Bean  Chili"})
    with pytest.raises(custom_items.NoSuchItem, match="'Turkey Chili'; 'Bean Chili'"):
        get(library, "chili")


def test_an_unknown_name_lists_the_real_ones(library):
    with pytest.raises(custom_items.NoSuchItem, match="'Turkey Chili'") as raised:
        get(library, "session soup")
    assert not mfp_client.is_auth_error(raised.value)


@pytest.mark.parametrize(("name", "recipe_id"), [(None, None), (" ", ""), ("a", "1")])
def test_exactly_one_of_name_and_id_is_required(client, name, recipe_id):
    with pytest.raises(ValueError, match="either name or recipe_id"):
        get(client, name, recipe_id)


def test_the_tool_is_read_only_and_returns_the_recipe(full_chili, monkeypatch):
    monkeypatch.setattr(mfp_client, "get_client", lambda: full_chili)
    tools = asyncio.run(server.mcp.list_tools())
    tool = next(tool for tool in tools if tool.name == "fitness_get_recipe")
    assert tool.annotations.read_only_hint is True
    result = asyncio.run(
        server.fitness_get_recipe(
            name="Turkey Chili", include_other_servings=True, ctx=None
        )
    )
    assert "other_servings" in result["recipes"][0]["ingredients"][0]
