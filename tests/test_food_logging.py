import datetime
import math

import pytest

from myfitnesspal_mcp import diary, food_logging, mfp_client
from myfitnesspal_mcp.food_ranking import MacroTargets

TODAY = datetime.date(2026, 7, 8)


@pytest.fixture
def banana_details(client):
    client.add_food_details(
        999,
        calories=105.0,
        verified=True,
        nutrition={"protein": 1.3, "carbohydrates": 27.0, "fat": 0.4},
        serving_sizes=[
            {"value": 1.0, "unit": "medium", "nutrition_multiplier": 1.0},
            {"value": 1.0, "unit": "large", "nutrition_multiplier": 1.15},
        ],
    )
    return client


def _food_adds(client):
    return [call for call in client.session.calls if call[0] == "POST"]


def test_draft_lists_options_with_every_serving(banana_details, store):
    draft = food_logging.draft_food(banana_details, store, "banana", TODAY)
    assert draft["draft_id"]
    banana = draft["options"][0]
    assert banana["name"] == "Banana"
    assert banana["suggested_serving"] == 0
    assert [s["label"] for s in banana["servings"]] == ["1 medium", "1 large"]
    assert banana["servings"][1]["calories"] == pytest.approx(120.75, abs=0.05)
    assert _food_adds(banana_details) == []


def test_draft_targets_pick_the_fitting_serving(banana_details, store):
    draft = food_logging.draft_food(
        banana_details, store, "banana", TODAY, targets=MacroTargets(min_calories=115)
    )
    banana = next(o for o in draft["options"] if o["name"] == "Banana")
    assert banana["suggested_serving"] == 1
    assert banana["fits_targets"] is True


def test_log_from_draft_posts_chosen_serving_and_pins(banana_details, store):
    draft = food_logging.draft_food(banana_details, store, "banana", TODAY)
    result = food_logging.log_from_draft(
        banana_details, store, draft["draft_id"], option=1, serving=1, quantity=2
    )
    assert result["weight_id"] == "20"
    assert result["serving"] == "1 large"
    _, _, kwargs = _food_adds(banana_details)[-1]
    assert kwargs["data"]["food_entry[weight_id]"] == "20"
    assert kwargs["data"]["food_entry[quantity]"] == "2"
    assert kwargs["data"]["food_entry[food_id]"] == "111"
    assert store.pin("banana")["weight_id"] == "20"


def test_log_from_draft_can_skip_pinning(banana_details, store):
    draft = food_logging.draft_food(banana_details, store, "banana", TODAY)
    food_logging.log_from_draft(
        banana_details, store, draft["draft_id"], option=1, pin=False
    )
    assert store.pin("banana") is None


def test_log_from_draft_rejects_bad_choices(banana_details, store):
    draft = food_logging.draft_food(banana_details, store, "banana", TODAY)
    with pytest.raises(ValueError, match="option must be between 1 and"):
        food_logging.log_from_draft(banana_details, store, draft["draft_id"], 9)
    with pytest.raises(ValueError, match="serving must be between 0 and 1"):
        food_logging.log_from_draft(
            banana_details, store, draft["draft_id"], 1, serving=5
        )
    with pytest.raises(food_logging.DraftNotFound, match="expired"):
        food_logging.log_from_draft(banana_details, store, "nope", 1)
    assert _food_adds(banana_details) == []


def test_option_without_servings_uses_default_weight(banana_details, store):
    draft = food_logging.draft_food(banana_details, store, "banana", TODAY)
    bread = next(o for o in draft["options"] if o["name"] == "Banana Bread")
    result = food_logging.log_from_draft(
        banana_details, store, draft["draft_id"], bread["option"]
    )
    assert result["weight_id"] == "30"


def test_unpaired_food_ranks_on_search_listing_calories(client, store):
    draft = food_logging.draft_food(
        client, store, "banana", TODAY, targets=MacroTargets(max_calories=200)
    )
    bread = next(o for o in draft["options"] if o["name"] == "Banana Bread")
    assert bread["fits_targets"] is True
    assert bread["servings"] == [
        {
            "serving": 0,
            "label": "1 slice",
            "calories": 196.0,
            "protein": None,
            "carbs": None,
            "fat": None,
            "fits_targets": True,
        }
    ]


def test_pin_survives_details_failure_on_confirm(client, store):
    store.set_pin("banana", "111", "20", "Banana", "1 large")
    draft = food_logging.draft_food(client, store, "banana", TODAY)
    banana = draft["options"][0]
    assert banana["pinned"] is True
    assert banana["servings"][banana["suggested_serving"]]["label"] == "1 large"
    result = food_logging.log_from_draft(client, store, draft["draft_id"], option=1)
    assert result["weight_id"] == "20"
    assert store.pin("banana")["weight_id"] == "20"


def test_bare_query_uses_pin_without_searching(client, store):
    store.set_pin("banana", "555", "77", "Banana, organic", "1 small")
    result = food_logging.log_by_query(
        client, store, "Banana", TODAY, meal="lunch", quantity=1.0
    )
    assert result["source"] == "pin"
    assert not any("food/search" in url for _, url, _ in client.session.calls)
    _, _, kwargs = _food_adds(client)[-1]
    assert kwargs["data"]["food_entry[food_id]"] == "555"
    assert kwargs["data"]["food_entry[weight_id]"] == "77"
    assert kwargs["data"]["food_entry[meal_id]"] == "1"


def test_bare_query_logs_single_exact_match(banana_details, store):
    result = food_logging.log_by_query(
        banana_details, store, "banana", TODAY, meal="breakfast", quantity=1.0
    )
    assert result["source"] == "exact_match"
    assert result["weight_id"] == "10"
    assert store.pin("banana") is None


def test_bare_exact_match_skips_details_calls(banana_details, store):
    result = food_logging.log_by_query(
        banana_details, store, "Banana", TODAY, meal="breakfast", quantity=1.0
    )
    assert result["source"] == "exact_match"
    assert result["serving"] == "1 medium"
    urls = [url for _, url, _ in banana_details.session.calls]
    assert len([url for url in urls if "search" in url]) == 1
    assert not [url for url in urls if "v2/foods" in url]


def test_pin_and_exact_paths_report_one_shape(banana_details, store):
    exact = food_logging.log_by_query(
        banana_details, store, "banana", TODAY, meal="breakfast", quantity=1.0
    )
    store.set_pin("banana", "111", "20", "Banana", "1 large")
    pinned = food_logging.log_by_query(
        banana_details, store, "banana", TODAY, meal="breakfast", quantity=1.0
    )
    assert set(exact) == set(pinned)


def test_bare_ambiguous_query_returns_draft_and_logs_nothing(banana_details, store):
    result = food_logging.log_by_query(
        banana_details, store, "bread", TODAY, meal="breakfast", quantity=1.0
    )
    assert result["logged"] is None
    assert result["needs_choice"] is True
    assert result["draft_id"]
    assert _food_adds(banana_details) == []


def test_pinned_food_missing_from_search_still_offered_first(client, store):
    store.set_pin("banana", "555", "77", "Banana, organic", "1 small")
    draft = food_logging.draft_food(client, store, "banana", TODAY)
    first = draft["options"][0]
    assert first["pinned"] is True
    assert first["name"] == "Banana, organic"
    assert first["servings"][0]["label"] == "1 small"


def _posts_to(client, fragment):
    return [call for call in _food_adds(client) if fragment in call[1]]


def test_modify_replaces_with_exact_match_using_one_diary_fetch(banana_details, store):
    result = food_logging.modify_food(
        banana_details, store, TODAY, "breakfast", query="coffee", new_query="banana"
    )
    assert result["removed"] == "Coffee, 1 cup"
    assert result["logged"] == "Banana"
    assert result["source"] == "exact_match"
    assert len(_posts_to(banana_details, "food/remove")) == 1
    assert len(_posts_to(banana_details, "food/add")) == 1
    calls = banana_details.session.calls
    first_add = next(i for i, c in enumerate(calls) if "food/add" in c[1])
    fetches_before_add = [c for c in calls[:first_add] if "food/diary" in c[1]]
    fetches_after_add = [c for c in calls[first_add:] if "food/diary" in c[1]]
    assert len(fetches_before_add) == 1
    assert len(fetches_after_add) == 1


def test_modify_uses_pin_for_replacement(client, store):
    store.set_pin("protein shake", "555", "77", "Whey Shake", "1 scoop")
    result = food_logging.modify_food(
        client, store, TODAY, "breakfast", query="coffee", new_query="Protein  Shake"
    )
    assert result["source"] == "pin"
    _, _, kwargs = _posts_to(client, "food/add")[-1]
    assert kwargs["data"]["food_entry[food_id]"] == "555"
    assert kwargs["data"]["food_entry[weight_id]"] == "77"


def test_modify_ambiguous_replacement_deletes_nothing(banana_details, store):
    result = food_logging.modify_food(
        banana_details, store, TODAY, "breakfast", query="coffee", new_query="bread"
    )
    assert result["needs_choice"] is True
    assert result["removed"] is None
    assert _food_adds(banana_details) == []

    confirmed = food_logging.modify_food(
        banana_details,
        store,
        TODAY,
        "breakfast",
        query="coffee",
        draft_id=result["draft_id"],
        option=1,
    )
    assert confirmed["removed"] == "Coffee, 1 cup"
    assert confirmed["source"] == "draft"
    assert len(_posts_to(banana_details, "food/remove")) == 1
    assert len(_posts_to(banana_details, "food/add")) == 1


@pytest.mark.parametrize(
    ("choice", "error", "message"),
    [
        ({"draft_id": "gone", "option": 1}, food_logging.DraftNotFound, "expired"),
        ({"option": 99}, ValueError, "option must be between"),
        ({"option": 1, "serving": 9}, ValueError, "serving must be between"),
    ],
)
def test_modify_checks_the_draft_choice_before_touching_the_diary(
    banana_details, store, choice, error, message
):
    draft = food_logging.draft_food(banana_details, store, "banana", TODAY)
    with pytest.raises(error, match=message):
        food_logging.modify_food(
            banana_details,
            store,
            TODAY,
            "breakfast",
            query="coffee",
            **{"draft_id": draft["draft_id"], **choice},
        )
    assert _food_adds(banana_details) == []


EXACT_FOOD = {
    "food_id": "111",
    "weight_id": "10",
    "name": "Banana",
    "serving": "1 medium",
}


def test_log_exact_reports_the_entries_mfp_added(client):
    result = food_logging.log_exact(client, EXACT_FOOD, TODAY, "snacks", quantity=1.0)
    assert result["logged"] == "Banana"
    assert result["added_entries"] == [
        {"meal": "snacks", "name": "Added Food, 1 serving"}
    ]


def test_log_exact_raises_when_the_diary_did_not_change(
    client, diary_html, make_response
):
    client.session.route("GET", "food/diary?date=", make_response(text=diary_html))
    with pytest.raises(food_logging.NothingLogged, match="added no entry"):
        food_logging.log_exact(client, EXACT_FOOD, TODAY, "snacks", quantity=1.0)


def test_modify_says_the_original_is_gone_when_the_replacement_adds_nothing(
    banana_details, store, diary_html, make_response
):
    banana_details.session.route(
        "GET", "food/diary?date=", make_response(text=diary_html)
    )
    with pytest.raises(food_logging.NothingLogged) as raised:
        food_logging.modify_food(
            banana_details,
            store,
            TODAY,
            "breakfast",
            query="coffee",
            new_query="banana",
        )
    assert "Removed 'Coffee, 1 cup' from breakfast" in str(raised.value)
    assert "log it again to restore it" in str(raised.value)


def test_modify_says_the_original_is_gone_when_the_read_back_fails(
    banana_details, store, diary_html, make_response
):
    def diary_page(calls):
        if any(m == "POST" and "food/add" in url for m, url, _ in calls):
            raise diary.DiarySignedOut("diary page has no meal sections")
        return make_response(text=diary_html)

    banana_details.session.route("GET", "food/diary?date=", diary_page)
    with pytest.raises(food_logging.UnverifiedAdd) as raised:
        food_logging.modify_food(
            banana_details,
            store,
            TODAY,
            "breakfast",
            query="coffee",
            new_query="banana",
        )
    assert "Removed 'Coffee, 1 cup' from breakfast" in str(raised.value)
    assert "before logging it again" in str(raised.value)
    assert not mfp_client.is_auth_error(raised.value)
    assert len(_posts_to(banana_details, "food/add")) == 1


def test_log_exact_does_not_retry_when_the_read_back_fails(
    client, diary_html, make_response
):
    def diary_page(calls):
        if any(m == "POST" and "food/add" in url for m, url, _ in calls):
            raise diary.DiarySignedOut("diary page has no meal sections")
        return make_response(text=diary_html)

    client.session.route("GET", "food/diary?date=", diary_page)
    with pytest.raises(food_logging.UnverifiedAdd) as raised:
        food_logging.log_exact(client, EXACT_FOOD, TODAY, "snacks", quantity=1.0)
    assert "before logging it again" in str(raised.value)
    assert not mfp_client.is_auth_error(raised.value)
    assert len(_posts_to(client, "food/add")) == 1


def test_nothing_logged_never_triggers_a_session_refresh():
    exc = food_logging.NothingLogged("Session Token Shake: added no entry", TODAY)
    assert not mfp_client.is_auth_error(exc)


def test_no_food_found_quoting_an_auth_word_never_triggers_a_session_refresh(
    client, store, make_response
):
    client.session.route("GET", "food/search", make_response(text="<html></html>"))
    with pytest.raises(food_logging.NoFoodFound, match="'session'") as raised:
        food_logging.draft_food(client, store, "session", TODAY)
    assert not mfp_client.is_auth_error(raised.value)


def test_missing_draft_quoting_an_auth_word_never_triggers_a_session_refresh(
    client, store
):
    with pytest.raises(food_logging.DraftNotFound, match="'token'") as raised:
        food_logging.log_from_draft(client, store, "token", 1)
    assert not mfp_client.is_auth_error(raised.value)


@pytest.mark.parametrize("status", [500, 403])
def test_modify_says_the_original_is_gone_when_the_add_fails(
    banana_details, store, make_response, status
):
    banana_details.session.route("POST", "food/add", make_response(status_code=status))
    with pytest.raises(food_logging.ReplacementFailed) as raised:
        food_logging.modify_food(
            banana_details,
            store,
            TODAY,
            "breakfast",
            query="coffee",
            new_query="banana",
        )
    assert "Removed 'Coffee, 1 cup' from breakfast" in str(raised.value)
    assert f"HTTP {status}" in str(raised.value)
    assert "log it again to restore it" in str(raised.value)
    assert not mfp_client.is_auth_error(raised.value)
    assert raised.value.day == TODAY


@pytest.fixture
def banana_in_grams(client):
    client.add_food_details(
        999,
        calories=89.0,
        verified=True,
        nutrition={"protein": 1.1, "carbohydrates": 23.0, "fat": 0.3},
        serving_sizes=[
            {"value": 100.0, "unit": "g", "nutrition_multiplier": 1.0},
            {"value": 1.0, "unit": "cup", "nutrition_multiplier": 2.4},
        ],
    )
    return client


def _logged_quantity(client):
    _, _, kwargs = _posts_to(client, "food/add")[-1]
    return kwargs["data"]["food_entry[quantity]"]


def test_log_from_draft_converts_amount_to_servings(banana_in_grams, store):
    draft = food_logging.draft_food(banana_in_grams, store, "banana", TODAY)
    result = food_logging.log_from_draft(
        banana_in_grams, store, draft["draft_id"], option=1, serving=0, amount="150 g"
    )
    assert result["serving"] == "100 g"
    assert result["quantity"] == 1.5
    assert _logged_quantity(banana_in_grams) == "1.5"


def test_amount_and_quantity_together_log_nothing(banana_in_grams, store):
    draft = food_logging.draft_food(banana_in_grams, store, "banana", TODAY)
    with pytest.raises(ValueError, match="quantity or amount, not both"):
        food_logging.log_from_draft(
            banana_in_grams,
            store,
            draft["draft_id"],
            option=1,
            serving=0,
            quantity=150,
            amount="150 g",
        )
    assert _food_adds(banana_in_grams) == []


def test_amount_with_a_non_weight_serving_logs_nothing(banana_in_grams, store):
    draft = food_logging.draft_food(banana_in_grams, store, "banana", TODAY)
    with pytest.raises(ValueError, match="the serving .1 cup. is a volume"):
        food_logging.log_from_draft(
            banana_in_grams,
            store,
            draft["draft_id"],
            option=1,
            serving=1,
            amount="150 g",
        )
    assert _food_adds(banana_in_grams) == []


def test_bare_query_converts_amount_using_the_pinned_serving(client, store):
    store.set_pin("banana", "555", "77", "Banana", "100 g")
    result = food_logging.log_by_query(
        client, store, "banana", TODAY, meal="lunch", amount="150 g"
    )
    assert result["quantity"] == 1.5
    assert _logged_quantity(client) == "1.5"


def test_bare_query_without_amount_still_logs_one_serving(client, store):
    store.set_pin("banana", "555", "77", "Banana", "100 g")
    food_logging.log_by_query(client, store, "banana", TODAY, meal="lunch")
    assert _logged_quantity(client) == "1.0"


def test_modify_converts_amount_for_a_draft_choice(banana_in_grams, store):
    draft = food_logging.draft_food(banana_in_grams, store, "banana", TODAY)
    result = food_logging.modify_food(
        banana_in_grams,
        store,
        TODAY,
        "breakfast",
        query="coffee",
        draft_id=draft["draft_id"],
        option=1,
        serving=0,
        amount="150 g",
    )
    assert result["quantity"] == 1.5
    assert _logged_quantity(banana_in_grams) == "1.5"


def test_modify_drafts_when_the_pin_cannot_take_the_amount(banana_details, store):
    store.set_pin("banana", "555", "77", "Banana", "1 medium")
    result = food_logging.modify_food(
        banana_details,
        store,
        TODAY,
        "breakfast",
        query="coffee",
        new_query="banana",
        amount="150 g",
    )
    assert result["needs_choice"] is True
    assert "amount='150 g'" in result["next_step"]
    assert _posts_to(banana_details, "food/remove") == []
    assert _food_adds(banana_details) == []


@pytest.fixture
def banana_cup_first(client):
    client.add_food_details(
        999,
        calories=89.0,
        verified=True,
        nutrition={"protein": 1.1, "carbohydrates": 23.0, "fat": 0.3},
        serving_sizes=[
            {"value": 1.0, "unit": "cup", "nutrition_multiplier": 2.4},
            {"value": 100.0, "unit": "g", "nutrition_multiplier": 1.0},
        ],
    )
    return client


def test_amount_picks_the_serving_in_grams_when_none_is_given(banana_cup_first, store):
    draft = food_logging.draft_food(banana_cup_first, store, "banana", TODAY)
    assert draft["options"][0]["servings"][0]["label"] == "1 cup"
    result = food_logging.log_from_draft(
        banana_cup_first, store, draft["draft_id"], option=1, amount="150 g"
    )
    assert result["serving"] == "100 g"
    assert result["quantity"] == 1.5
    assert _logged_quantity(banana_cup_first) == "1.5"


def test_explicit_serving_wins_over_the_automatic_pick(banana_cup_first, store):
    draft = food_logging.draft_food(banana_cup_first, store, "banana", TODAY)
    with pytest.raises(ValueError, match="the serving .1 cup. is a volume"):
        food_logging.log_from_draft(
            banana_cup_first,
            store,
            draft["draft_id"],
            option=1,
            serving=0,
            amount="150 g",
        )
    assert _food_adds(banana_cup_first) == []


def test_amount_lists_the_servings_when_none_matches(banana_details, store):
    draft = food_logging.draft_food(banana_details, store, "banana", TODAY)
    with pytest.raises(ValueError, match="1 medium.*1 large.*Pass quantity"):
        food_logging.log_from_draft(
            banana_details, store, draft["draft_id"], option=1, amount="150 g"
        )
    assert _food_adds(banana_details) == []


def test_modify_picks_the_serving_in_grams(banana_cup_first, store):
    draft = food_logging.draft_food(banana_cup_first, store, "banana", TODAY)
    result = food_logging.modify_food(
        banana_cup_first,
        store,
        TODAY,
        "breakfast",
        query="coffee",
        draft_id=draft["draft_id"],
        option=1,
        amount="150 g",
    )
    assert result["serving"] == "100 g"
    assert _logged_quantity(banana_cup_first) == "1.5"


def test_bare_query_refuses_quantity_that_looks_like_grams(client, store):
    store.set_pin("banana", "555", "77", "Banana", "100 g")
    with pytest.raises(ValueError, match="amount='150 g'"):
        food_logging.log_by_query(
            client, store, "banana", TODAY, meal="lunch", quantity=150
        )
    assert _food_adds(client) == []


def test_bare_query_allows_a_large_quantity_of_a_one_gram_serving(client, store):
    store.set_pin("banana", "555", "77", "Banana", "1 g")
    food_logging.log_by_query(
        client, store, "banana", TODAY, meal="lunch", quantity=150
    )
    assert _logged_quantity(client) == "150"


def test_draft_choice_refuses_quantity_that_looks_like_grams(banana_in_grams, store):
    draft = food_logging.draft_food(banana_in_grams, store, "banana", TODAY)
    with pytest.raises(ValueError, match="amount='150 g'"):
        food_logging.log_from_draft(
            banana_in_grams,
            store,
            draft["draft_id"],
            option=1,
            serving=0,
            quantity=150,
        )
    assert _food_adds(banana_in_grams) == []


def test_an_explicit_large_amount_is_not_refused(banana_in_grams, store):
    draft = food_logging.draft_food(banana_in_grams, store, "banana", TODAY)
    result = food_logging.log_from_draft(
        banana_in_grams, store, draft["draft_id"], option=1, serving=0, amount="6 kg"
    )
    assert result["quantity"] == 60.0


def test_modify_refuses_a_gram_like_quantity_before_removing_anything(client, store):
    store.set_pin("banana", "555", "77", "Banana", "100 g")
    with pytest.raises(ValueError, match="amount='150 g'"):
        food_logging.modify_food(
            client,
            store,
            TODAY,
            "breakfast",
            query="coffee",
            new_query="banana",
            quantity=150,
        )
    assert _posts_to(client, "food/remove") == []
    assert _food_adds(client) == []


def test_unresolved_query_tells_the_model_how_to_finish_with_amount(
    banana_details, store
):
    result = food_logging.log_by_query(
        banana_details, store, "bread", TODAY, meal="breakfast", amount="150 g"
    )
    assert result["needs_choice"] is True
    assert "amount='150 g'" in result["next_step"]
    assert _food_adds(banana_details) == []


def test_logged_result_shows_the_total_so_the_model_can_check_it(
    banana_in_grams, store
):
    draft = food_logging.draft_food(banana_in_grams, store, "banana", TODAY)
    result = food_logging.log_from_draft(
        banana_in_grams, store, draft["draft_id"], option=1, serving=0, amount="150 g"
    )
    assert result["total"] == "150 g"


def test_draft_shows_each_servings_total_when_quantity_is_not_one(
    banana_in_grams, store
):
    draft = food_logging.draft_food(
        banana_in_grams, store, "banana", TODAY, quantity=150
    )
    banana = draft["options"][0]
    assert [s["total"] for s in banana["servings"]] == ["15000 g", "150 cup"]


def test_draft_stays_quiet_about_totals_for_a_single_serving(banana_in_grams, store):
    draft = food_logging.draft_food(banana_in_grams, store, "banana", TODAY)
    assert all("total" not in s for s in draft["options"][0]["servings"])


@pytest.mark.parametrize("bad_amount", [150, "150", "3 cookies"])
def test_unresolved_query_rejects_an_unreadable_amount_before_searching(
    banana_details, store, bad_amount
):
    with pytest.raises(ValueError, match="could not read amount"):
        food_logging.log_by_query(
            banana_details, store, "bread", TODAY, meal="breakfast", amount=bad_amount
        )
    assert _food_adds(banana_details) == []


def test_unresolved_query_rejects_quantity_and_amount_together(banana_details, store):
    with pytest.raises(ValueError, match="not both"):
        food_logging.log_by_query(
            banana_details,
            store,
            "bread",
            TODAY,
            meal="breakfast",
            quantity=1.5,
            amount="150 g",
        )
    assert _food_adds(banana_details) == []


def test_modify_rejects_an_unreadable_amount_before_drafting(banana_details, store):
    with pytest.raises(ValueError, match="could not read amount"):
        food_logging.modify_food(
            banana_details,
            store,
            TODAY,
            "breakfast",
            query="bread",
            amount=150,
        )
    assert _posts_to(banana_details, "food/remove") == []


def test_modify_draft_tells_the_model_how_to_finish_with_amount(banana_details, store):
    result = food_logging.modify_food(
        banana_details,
        store,
        TODAY,
        "breakfast",
        query="coffee",
        new_query="bread",
        amount="150 g",
    )
    assert result["needs_choice"] is True
    assert "amount='150 g'" in result["next_step"]
    assert _posts_to(banana_details, "food/remove") == []


def test_log_from_draft_rejects_quantity_and_amount_before_picking_a_serving(
    banana_in_grams, store
):
    draft = food_logging.draft_food(banana_in_grams, store, "banana", TODAY)
    with pytest.raises(ValueError, match="not both"):
        food_logging.log_from_draft(
            banana_in_grams,
            store,
            draft["draft_id"],
            option=1,
            quantity=1,
            amount="150 ml",
        )
    assert _food_adds(banana_in_grams) == []


@pytest.mark.parametrize("pinned_serving", [None, "1 cup", "1 slice"])
def test_amount_the_pin_cannot_take_returns_a_draft_that_can(
    banana_cup_first, store, pinned_serving
):
    if pinned_serving:
        store.set_pin("banana", "111", "10", "Banana", pinned_serving)
    result = food_logging.log_by_query(
        banana_cup_first, store, "banana", TODAY, meal="lunch", amount="150 g"
    )
    assert result["needs_choice"] is True
    assert _food_adds(banana_cup_first) == []

    logged = food_logging.log_from_draft(
        banana_cup_first, store, result["draft_id"], option=1, amount="150 g"
    )
    assert logged["serving"] == "100 g"
    assert logged["quantity"] == 1.5


@pytest.mark.parametrize("quantity", [0, -1, math.nan, math.inf])
def test_modify_refuses_a_quantity_that_is_not_positive_before_removing_anything(
    client, store, quantity
):
    store.set_pin("banana", "555", "77", "Banana", "100 g")
    with pytest.raises(ValueError, match="quantity must be above 0"):
        food_logging.modify_food(
            client,
            store,
            TODAY,
            "breakfast",
            query="coffee",
            new_query="banana",
            quantity=quantity,
        )
    assert client.session.calls == []


def test_draft_refuses_a_quantity_that_is_not_positive(client, store):
    with pytest.raises(ValueError, match="quantity must be above 0"):
        food_logging.draft_food(client, store, "banana", TODAY, quantity=0)
    assert client.session.calls == []


def test_modify_refuses_an_amount_too_small_to_log(client, store):
    store.set_pin("flour", "555", "77", "Flour", "1 kg")
    with pytest.raises(ValueError, match="'0.01 g' is too small"):
        food_logging.modify_food(
            client,
            store,
            TODAY,
            "breakfast",
            query="coffee",
            new_query="flour",
            amount="0.01 g",
        )
    assert _posts_to(client, "food/remove") == []
