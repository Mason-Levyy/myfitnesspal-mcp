import asyncio
import datetime

import pytest

from myfitnesspal_mcp import (
    custom_items,
    diary,
    food_logging,
    mfp_client,
    mfp_web,
    server,
)
from myfitnesspal_mcp.store import Store

TODAY = datetime.date(2026, 7, 8)

SMOOTHIE_ROWS = (
    '<tr><td><a data-food-entry-id="smoothie-a{n}">Whey powder, 1 scoop</a></td></tr>'
    '<tr><td><a data-food-entry-id="smoothie-b{n}">Berries, 0.5 cup</a></td></tr>'
)


def food_adds(client):
    return [c for c in client.session.calls if c[0] == "POST" and "food/add" in c[1]]


@pytest.fixture
def no_sleep(monkeypatch):
    monkeypatch.setattr(mfp_web.time, "sleep", lambda seconds: None)


def test_list_custom_reads_all_three_kinds_with_details(library, chili):
    items = custom_items.list_custom(library)["items"]
    by_name = {item["name"]: item for item in items}
    assert [item["kind"] for item in items] == [
        "food",
        "food",
        "meal",
        "meal",
        "recipe",
    ]

    bowl = by_name["Corner Cafe - Veggie Bowl"]
    assert bowl["food_id"] == "701"
    assert bowl["servings"] == [
        {"weight_id": "7011", "serving": "1 bowl"},
        {"weight_id": "7012", "serving": "100 g"},
    ]
    assert bowl["nutrition"] == {"calories": 520, "protein": 18, "carbs": 70, "fat": 19}

    smoothie = by_name["Morning smoothie"]
    assert smoothie["id"] == 42
    assert [food["name"] for food in smoothie["ingredients"]] == [
        "Whey powder, 1 scoop",
        "Berries, 0.5 cup",
    ]
    assert smoothie["nutrition"]["calories"] == 135

    chili = by_name["Turkey Chili"]
    assert chili["id"] == "7001"
    assert chili["recipe_servings"] == 4.0
    assert chili["nutrition"] == {
        "calories": 400.0,
        "protein": 40.0,
        "carbs": 30.0,
        "fat": 10.0,
    }


def test_an_unbranded_food_never_gets_a_branded_namesakes_details(
    library, make_response, my_foods_tab, my_food
):
    library.session.route(
        "GET",
        "food/load_my_foods",
        make_response(text=my_foods_tab("Oats", "Quaker - Oats")),
    )
    library.session.route(
        "GET",
        "api/services/users/foods/mine",
        make_response(
            json_data=[
                my_food("plain", "", "Oats", 100),
                my_food("quaker", "Quaker", "Oats", 150),
            ]
        ),
    )
    listing = custom_items.list_custom(library, kind="foods")
    by_name = {item["name"]: item for item in listing["items"]}
    assert by_name["Oats"]["id"] == "plain"
    assert by_name["Oats"]["nutrition"]["calories"] == 100
    assert by_name["Quaker - Oats"]["id"] == "quaker"
    assert listing["warnings"] == []


def test_items_sharing_a_name_get_no_details_and_a_warning(
    library, make_response, my_foods_tab, my_food
):
    library.session.route(
        "GET", "food/load_my_foods", make_response(text=my_foods_tab("Oats", "Oats"))
    )
    library.session.route(
        "GET",
        "api/services/users/foods/mine",
        make_response(
            json_data=[my_food("a", "", "Oats", 100), my_food("b", "", "oats", 150)]
        ),
    )
    listing = custom_items.list_custom(library, kind="foods")
    assert [item["id"] for item in listing["items"]] == [None, None]
    assert "several foods are named 'Oats'" in listing["warnings"][0]


def test_log_custom_points_namesakes_at_fitness_log_food(
    library, make_response, my_foods_tab
):
    library.session.route(
        "GET", "food/load_my_foods", make_response(text=my_foods_tab("Oats", "Oats"))
    )
    with pytest.raises(custom_items.NoSuchItem, match="fitness_log_food"):
        custom_items.log_custom(library, TODAY, "breakfast", "Oats", kind="foods")
    assert not food_adds(library)


def test_list_custom_filters_by_kind_and_query(library):
    items = custom_items.list_custom(library, kind="meals", query="SMOOTHIE")["items"]
    assert [item["name"] for item in items] == [
        "Morning smoothie",
        "Smoothie, large",
    ]
    tabs = {(m, url) for m, url, _ in library.session.calls if "food/load_" in url}
    assert tabs == {("GET", "https://www.myfitnesspal.com/food/load_meals")}
    assert not [call for call in library.session.calls if call[0] == "POST"]


def test_list_custom_rejects_unknown_kind(library):
    with pytest.raises(ValueError, match="kind must be one of"):
        custom_items.list_custom(library, kind="snacks")


def test_a_login_redirect_is_a_signed_out_session_not_no_items(library, make_response):
    library.session.route(
        "GET",
        "food/load_meals",
        make_response(
            status_code=302,
            headers={"location": "https://www.myfitnesspal.com/account/login"},
        ),
    )
    with pytest.raises(diary.DiarySignedOut) as raised:
        custom_items.list_custom(library, kind="meals")
    assert mfp_client.is_auth_error(raised.value)


def test_tab_requests_never_follow_redirects(library):
    custom_items.list_custom(library, kind="foods")
    tab_kwargs = [kw for m, url, kw in library.session.calls if "food/load_" in url]
    assert tab_kwargs[0]["allow_redirects"] is False


def test_list_custom_reads_foods_past_the_first_page(library, my_foods_tab, paged):
    library.session.route(
        "GET",
        "food/load_my_foods",
        paged(my_foods_tab("Oats"), my_foods_tab("Cowboy Chili", first=25)),
    )
    items = custom_items.list_custom(library, kind="foods")["items"]
    assert [item["name"] for item in items] == ["Oats", "Cowboy Chili"]


def test_log_custom_logs_a_food_from_a_later_page(library, my_foods_tab, paged):
    library.session.route(
        "GET",
        "food/load_my_foods",
        paged(my_foods_tab("Oats"), my_foods_tab("Cowboy Chili", first=25)),
    )
    custom_items.log_custom(library, TODAY, "dinner", "Cowboy Chili", kind="foods")
    assert food_adds(library)[0][2]["data"]["food_entry[food_id]"] == "625"


def test_log_custom_saves_the_time_eaten(library):
    result = custom_items.log_custom(
        library,
        TODAY,
        "dinner",
        "Protein Waffle",
        kind="foods",
        eaten_at=datetime.time(18, 45),
    )
    assert result["time"] == "18:45"
    assert food_adds(library)[0][2]["data"]["food_entry[consumed_at]"] == "18:45:00"


def test_log_custom_refuses_a_time_for_a_saved_meal(library):
    with pytest.raises(ValueError, match="nothing was logged"):
        custom_items.log_custom(
            library,
            TODAY,
            "breakfast",
            "morning smoothie",
            eaten_at=datetime.time(8, 0),
        )
    assert not food_adds(library)


def test_tab_reading_stops_when_mfp_ignores_the_page_number(
    library, make_response, my_foods_tab
):
    library.session.route(
        "GET", "food/load_my_foods", make_response(text=my_foods_tab("Oats"))
    )
    items = custom_items.list_custom(library, kind="foods")["items"]
    tab_calls = [url for _, url, _ in library.session.calls if "load_my_foods" in url]
    assert [item["name"] for item in items] == ["Oats"]
    assert len(tab_calls) == 2


def test_list_custom_survives_a_failing_detail_api(library, make_response, caplog):
    library.session.route(
        "GET", "api/services/users/meals/mine", make_response(status_code=500)
    )
    listing = custom_items.list_custom(library, kind="meals")
    smoothie = listing["items"][0]
    assert smoothie["food_id"] == "801"
    assert smoothie["ingredients"] is None
    assert "meals details unavailable" in listing["warnings"][0]
    assert "reading meals details failed" in caplog.text


def test_a_full_page_of_saved_meals_is_not_trusted(library, make_response):
    meals = [
        {"meal_id": n, "description": f"Meal {n}", "foods": []}
        for n in range(custom_items.SAVED_MEAL_LIMIT)
    ]
    library.session.route(
        "GET", "api/services/users/meals/mine", make_response(json_data=meals)
    )
    listing = custom_items.list_custom(library, kind="meals")
    assert listing["items"][0]["ingredients"] is None
    assert "may be cut off" in listing["warnings"][0]


def test_list_custom_has_no_warnings_when_details_load(library):
    assert custom_items.list_custom(library, kind="meals")["warnings"] == []


def test_detail_auth_failures_propagate_for_a_session_refresh(library, make_response):
    library.session.route(
        "GET", "api/services/users/meals/mine", make_response(status_code=401)
    )
    with pytest.raises(Exception) as raised:
        custom_items.list_custom(library, kind="meals")
    assert mfp_client.is_auth_error(raised.value)


def flaky_recipes(make_response, recipes_api, status):
    ok = make_response(json_data=recipes_api)
    return lambda calls: (
        make_response(status_code=status)
        if sum("v2/recipes" in url for _, url, _ in calls) == 1
        else ok
    )


def test_recipe_list_retries_a_server_error(
    library, make_response, recipes_api, no_sleep
):
    library.session.route(
        "GET", "v2/recipes", flaky_recipes(make_response, recipes_api, 503)
    )
    listing = custom_items.list_custom(library, kind="recipes")
    assert listing["items"][0]["id"] == "7001"
    assert listing["warnings"] == []


def test_recipe_list_never_retries_a_client_error(
    library, make_response, recipes_api, no_sleep
):
    library.session.route(
        "GET", "v2/recipes", flaky_recipes(make_response, recipes_api, 400)
    )
    listing = custom_items.list_custom(library, kind="recipes")
    assert listing["items"][0]["id"] is None
    assert "recipes details unavailable" in listing["warnings"][0]
    recipe_reads = [url for _, url, _ in library.session.calls if "v2/recipes" in url]
    assert len(recipe_reads) == 1


def test_saved_meal_list_retries_a_server_error(library, make_response, no_sleep):
    route = ("GET", "api/services/users/meals/mine")
    ok = library.session.routes[route]
    library.session.route(
        *route,
        lambda calls: (
            make_response(status_code=503)
            if sum("meals/mine" in url for _, url, _ in calls) == 1
            else ok
        ),
    )
    listing = custom_items.list_custom(library, kind="meals")
    assert listing["warnings"] == []
    assert listing["items"][0]["id"] == 42


def test_recipe_list_follows_the_next_page_link(
    library, make_response, recipes_api, chili
):
    second = {**chili, "id": "7002", "name": "Lentil Soup"}
    next_link = '<https://api.myfitnesspal.com/v2/recipes?page_token=p2>; rel="next"'

    def recipes_page(calls):
        _, url, _ = calls[-1]
        if "page_token=p2" in url:
            return make_response(json_data={"items": [second]})
        return make_response(json_data=recipes_api, headers={"link": next_link})

    library.session.route("GET", "v2/recipes", recipes_page)
    recipes = custom_items.all_recipes(library)
    assert [recipe["id"] for recipe in recipes] == ["7001", "7002"]


def test_log_custom_logs_a_saved_meal_and_reports_every_entry(
    library, diary_html, diary_with_adds
):
    library.session.route(
        "GET", "food/diary?date=", diary_with_adds(diary_html, SMOOTHIE_ROWS)
    )
    result = custom_items.log_custom(library, TODAY, "breakfast", "morning smoothie")
    assert result["kind"] == "meal"
    assert result["serving"] == "1 meal"
    assert [entry["name"] for entry in result["added_entries"]] == [
        "Whey powder, 1 scoop",
        "Berries, 0.5 cup",
    ]
    data = food_adds(library)[-1][2]["data"]
    assert data["food_entry[food_id]"] == "801"
    assert data["food_entry[weight_id]"] == "8011"
    assert data["food_entry[meal_id]"] == "0"


def test_log_custom_reads_only_the_tabs(library):
    custom_items.log_custom(library, TODAY, "dinner", "Turkey Chili")
    urls = [url for _, url, _ in library.session.calls]
    assert not [url for url in urls if "/mine" in url or "v2/recipes" in url]


def test_log_custom_picks_the_named_serving(library):
    result = custom_items.log_custom(
        library, TODAY, "lunch", "Corner Cafe - Veggie Bowl", quantity=1.5, serving="g"
    )
    data = food_adds(library)[-1][2]["data"]
    assert data["food_entry[weight_id]"] == "7012"
    assert data["food_entry[quantity]"] == "1.5"
    assert result["serving"] == "100 g"


def test_log_custom_unknown_serving_lists_the_choices(library):
    with pytest.raises(custom_items.NoSuchItem, match="1 bowl; 100 g"):
        custom_items.log_custom(
            library, TODAY, "lunch", "Corner Cafe - Veggie Bowl", serving="slice"
        )
    assert not food_adds(library)


def test_log_custom_refuses_a_serving_that_matches_several(library):
    with pytest.raises(custom_items.NoSuchItem, match="matches several servings"):
        custom_items.log_custom(
            library, TODAY, "lunch", "Corner Cafe - Veggie Bowl", serving="1"
        )
    assert not food_adds(library)


def test_log_custom_ambiguous_name_lists_candidates(library):
    with pytest.raises(
        custom_items.NoSuchItem, match="Morning smoothie.*Smoothie, large"
    ):
        custom_items.log_custom(library, TODAY, "breakfast", "smoothie", kind="meals")


def test_log_custom_unknown_name_lists_what_exists(library):
    with pytest.raises(custom_items.NoSuchItem, match="Turkey Chili"):
        custom_items.log_custom(library, TODAY, "dinner", "lasagna", kind="recipes")


def test_log_custom_refuses_an_empty_name(library):
    with pytest.raises(custom_items.NoSuchItem, match="name is required"):
        custom_items.log_custom(library, TODAY, "lunch", " ", kind="meals")
    assert not [c for c in library.session.calls if c[0] == "POST"]


def test_log_custom_refuses_a_quantity_that_is_not_positive(library):
    with pytest.raises(ValueError, match="quantity must be above 0"):
        custom_items.log_custom(library, TODAY, "lunch", "Turkey Chili", quantity=0)
    assert not [c for c in library.session.calls if c[0] == "POST"]


def test_log_custom_refuses_grams_passed_as_quantity(library):
    with pytest.raises(ValueError, match="pass amount='150 g'"):
        custom_items.log_custom(
            library,
            TODAY,
            "lunch",
            "Corner Cafe - Veggie Bowl",
            quantity=150,
            serving="100 g",
        )
    assert not food_adds(library)


def test_log_custom_converts_an_amount_with_the_serving_it_fits(library):
    result = custom_items.log_custom(
        library, TODAY, "lunch", "Corner Cafe - Veggie Bowl", amount="150 g"
    )
    data = food_adds(library)[-1][2]["data"]
    assert data["food_entry[weight_id]"] == "7012"
    assert data["food_entry[quantity]"] == "1.5"
    assert result["total"] == "150 g"


def test_log_custom_refuses_an_amount_no_serving_can_measure(library):
    with pytest.raises(ValueError, match="none of this food's servings"):
        custom_items.log_custom(library, TODAY, "lunch", "Turkey Chili", amount="150 g")
    assert not food_adds(library)


def test_log_custom_refuses_quantity_with_amount_before_any_request(library):
    with pytest.raises(ValueError, match="not both"):
        custom_items.log_custom(
            library, TODAY, "lunch", "Turkey Chili", quantity=2, amount="150 g"
        )
    assert not library.session.calls


def test_no_such_item_never_triggers_a_session_refresh():
    assert not mfp_client.is_auth_error(
        custom_items.NoSuchItem("nothing matches 'session smoothie'")
    )


@pytest.fixture
def connected_library(library, tmp_path, monkeypatch):
    monkeypatch.setattr(server, "_store", Store(tmp_path / "cache.db"))
    monkeypatch.setattr(server.mfp_client, "get_client", lambda: library)
    monkeypatch.setattr(server.sync, "refresh_day", lambda store, client, day: None)
    return library


@pytest.fixture
def refreshed_days(connected_library, monkeypatch):
    days = []
    monkeypatch.setattr(
        server.sync, "refresh_day", lambda store, client, day: days.append(day)
    )
    return days


def test_log_custom_tool_logs_and_refreshes_the_day(connected_library, refreshed_days):
    result = asyncio.run(
        server.fitness_log_custom(name="Turkey Chili", meal="dinner", date="2026-07-08")
    )
    assert result["ok"] is True
    assert result["kind"] == "recipe"
    assert result["added_entries"]
    assert "refresh_warning" not in result
    assert refreshed_days == [datetime.date(2026, 7, 8)]


def test_log_custom_tool_refreshes_the_day_when_nothing_was_added(
    connected_library, refreshed_days, diary_html, make_response
):
    connected_library.session.route(
        "GET", "food/diary?date=", make_response(text=diary_html)
    )
    with pytest.raises(food_logging.NothingLogged):
        asyncio.run(
            server.fitness_log_custom(
                name="Turkey Chili", meal="dinner", date="2026-07-08"
            )
        )
    assert refreshed_days == [datetime.date(2026, 7, 8)]


@pytest.mark.parametrize("kind", ["foods", "meals"])
def test_a_lapsed_website_session_is_an_auth_error(client, lapsed_session, kind):
    client.session.route("GET", f"users/{kind}/mine", lapsed_session)
    with pytest.raises(RuntimeError, match="session has expired") as excinfo:
        custom_items.details(client, kind)
    assert mfp_client.is_auth_error(excinfo.value)
