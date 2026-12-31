import asyncio
import datetime

import pytest
from mcp.server.mcpserver.exceptions import ToolError

from myfitnesspal_mcp import diary, food_logging, mfp_client, server
from myfitnesspal_mcp.entry_matching import NoMatchingEntry
from myfitnesspal_mcp.store import Store


class FakeContext:
    def __init__(self):
        self.messages = []

    async def info(self, message):
        self.messages.append(message)


def test_is_auth_error_patterns():
    assert mfp_client.is_auth_error(mfp_client.ProfileUnavailable("x"))
    assert mfp_client.is_auth_error(mfp_client.NotConnectedError("x"))
    assert mfp_client.is_auth_error(RuntimeError("HTTP 403 returned"))
    assert mfp_client.is_auth_error(RuntimeError("couldn't read the csrf token"))
    assert not mfp_client.is_auth_error(RuntimeError("no food found for 'kale'"))
    assert not mfp_client.is_auth_error(ValueError("bad date"))


def test_run_with_refresh_retries_auth_failures(monkeypatch):
    refreshed = []
    monkeypatch.setattr(
        server.refresh, "refresh_session", lambda: refreshed.append(True)
    )

    attempts = []

    def op():
        attempts.append(1)
        if len(attempts) == 1:
            raise mfp_client.NotConnectedError("session expired")
        return "second try"

    ctx = FakeContext()
    result = asyncio.run(server.run_with_refresh(ctx, op))
    assert result == "second try"
    assert refreshed == [True]
    assert len(attempts) == 2
    assert "refreshing" in ctx.messages[0]
    assert "succeeded" in ctx.messages[1]


def test_run_with_refresh_saves_the_session_after_a_call(monkeypatch):
    saved = []
    monkeypatch.setattr(
        mfp_client, "persist_cached_session", lambda: saved.append(True)
    )
    assert asyncio.run(server.run_with_refresh(FakeContext(), lambda: "ok")) == "ok"
    assert saved == [True]


def test_run_with_refresh_gives_clear_error_when_retry_fails(monkeypatch):
    monkeypatch.setattr(server.refresh, "refresh_session", lambda: None)

    def op():
        raise mfp_client.NotConnectedError("still expired")

    ctx = FakeContext()
    with pytest.raises(RuntimeError, match="uvx mfp-mcp auth"):
        asyncio.run(server.run_with_refresh(ctx, op))
    assert "Session refresh failed." in ctx.messages


def test_run_with_refresh_states_reconnect_hint_once(monkeypatch):
    monkeypatch.setattr(server.refresh, "refresh_session", lambda: None)

    def op():
        raise mfp_client.NotConnectedError(mfp_client.RECONNECT_HINT)

    with pytest.raises(RuntimeError) as excinfo:
        asyncio.run(server.run_with_refresh(FakeContext(), op))
    assert str(excinfo.value) == mfp_client.RECONNECT_HINT


def _expired_then(error):
    attempts = []

    def op(*_):
        attempts.append(1)
        if len(attempts) == 1:
            raise mfp_client.NotConnectedError("session expired")
        raise error

    return op


def test_an_error_after_a_successful_refresh_is_reported_as_itself(monkeypatch):
    monkeypatch.setattr(server.refresh, "refresh_session", lambda: None)
    error = NoMatchingEntry("no diary entry matching 'bananna'")
    ctx = FakeContext()
    with pytest.raises(NoMatchingEntry) as excinfo:
        asyncio.run(server.run_with_refresh(ctx, _expired_then(error)))
    assert excinfo.value is error
    assert "Session refresh failed." not in ctx.messages


def test_a_failed_refresh_asks_to_reconnect(monkeypatch):
    def browser_fails():
        raise TimeoutError("page load timed out")

    monkeypatch.setattr(server.refresh, "refresh_session", browser_fails)
    op = _expired_then(AssertionError("the call must not be retried"))
    with pytest.raises(RuntimeError, match="uvx mfp-mcp auth.*page load timed out"):
        asyncio.run(server.run_with_refresh(FakeContext(), op))


def test_an_unconfirmed_add_after_a_refresh_still_updates_the_cached_day(monkeypatch):
    day = datetime.date(2026, 7, 8)
    refreshed_days = []

    async def record_refresh(ctx, refreshed_day):
        refreshed_days.append(refreshed_day)
        return {}

    monkeypatch.setattr(server.refresh, "refresh_session", lambda: None)
    monkeypatch.setattr(server.mfp_client, "get_client", lambda: None)
    monkeypatch.setattr(server, "get_store", lambda: None)
    monkeypatch.setattr(server, "refresh_after_write", record_refresh)
    error = food_logging.UnverifiedAdd("look at the day before logging again", day)
    with pytest.raises(food_logging.UnverifiedAdd):
        asyncio.run(server.add_with_session(FakeContext(), _expired_then(error)))
    assert refreshed_days == [day]


def test_run_with_refresh_does_not_retry_other_errors(monkeypatch):
    def explode():
        raise AssertionError("refresh must not run")

    monkeypatch.setattr(server.refresh, "refresh_session", explode)

    attempts = []

    def op():
        attempts.append(1)
        raise ValueError("no match for that food name")

    ctx = FakeContext()
    with pytest.raises(ValueError):
        asyncio.run(server.run_with_refresh(ctx, op))
    assert len(attempts) == 1
    assert ctx.messages == []


@pytest.fixture
def local_store(tmp_path, monkeypatch):
    test_store = Store(tmp_path / "server.db")
    monkeypatch.setattr(server, "_store", test_store)
    return test_store


def test_log_feel_tool(local_store):
    result = server.fitness_log_feel(note="strong", rating=5, date="2026-07-08")
    assert result == {"day": "2026-07-08", "note": "strong", "rating": 5}
    assert local_store.feel("2026-07-08")["rating"] == 5


def test_day_record_includes_note(local_store):
    local_store.set_note("2026-07-08", "long run, felt strong")
    assert local_store.day_record("2026-07-08")["note"] == "long run, felt strong"


def test_bulk_export_includes_note(local_store):
    local_store.set_note("2026-07-05", "rest day")
    result = asyncio.run(
        server.fitness_bulk_export(start="2026-07-01", end="2026-07-08")
    )
    assert result["count"] == 1
    assert result["days"][0]["note"] == "rest day"


def test_trends_rejects_unknown_metric(local_store):
    with pytest.raises(ValueError, match="unknown metric"):
        asyncio.run(server.fitness_get_trends(metric="steps"))


def test_bulk_export_validates_range(local_store):
    with pytest.raises(ValueError, match="start must be on or before end"):
        asyncio.run(server.fitness_bulk_export(start="2026-07-08", end="2026-07-01"))


@pytest.fixture
def connected(local_store, client, monkeypatch):
    monkeypatch.setattr(server.mfp_client, "get_client", lambda: client)
    monkeypatch.setattr(server.sync, "refresh_day", lambda store, client, day: None)
    return client


def test_draft_then_log_by_option(connected, local_store):
    draft = asyncio.run(
        server.fitness_draft_food(query="banana", meal="lunch", date="2026-07-08")
    )
    result = asyncio.run(server.fitness_log_food(draft_id=draft["draft_id"], option=1))
    assert result["ok"] is True
    assert result["logged"] == "Banana"
    assert result["meal"] == "lunch"
    assert result["date"] == "2026-07-08"
    assert local_store.pin("banana")["food_id"] == "111"


def test_log_food_requires_option_with_draft(connected):
    with pytest.raises(ValueError, match="option is required"):
        asyncio.run(server.fitness_log_food(draft_id="abc"))


def test_log_food_ambiguous_query_returns_choices(connected):
    result = asyncio.run(server.fitness_log_food(query="bread"))
    assert result["ok"] is True
    assert result["needs_choice"] is True
    assert not any(call[0] == "POST" for call in connected.session.calls)


def test_log_food_with_explicit_ids(connected):
    result = asyncio.run(
        server.fitness_log_food(
            query="Banana", food_id="111", weight_id="20", date="2026-07-08"
        )
    )
    assert result["source"] == "ids"
    adds = [c for c in connected.session.calls if c[0] == "POST" and "food/add" in c[1]]
    _, _, kwargs = adds[-1]
    assert kwargs["data"]["food_entry[weight_id]"] == "20"


def test_log_food_with_explicit_ids_refuses_a_zero_quantity(connected):
    with pytest.raises(ValueError, match="quantity must be above 0"):
        asyncio.run(
            server.fitness_log_food(
                food_id="111", weight_id="20", quantity=0, date="2026-07-08"
            )
        )
    assert not any(call[0] == "POST" for call in connected.session.calls)


def posts_to(client, fragment):
    return [
        url
        for method, url, _ in client.session.calls
        if method == "POST" and fragment in url
    ]


@pytest.fixture
def refresh_expires_once(connected, monkeypatch):
    monkeypatch.setattr(server.refresh, "refresh_session", lambda: None)
    refresh_calls = []

    def flaky_refresh(store, client, day):
        refresh_calls.append(day)
        if len(refresh_calls) == 1:
            raise mfp_client.NotConnectedError("session expired")

    monkeypatch.setattr(server.sync, "refresh_day", flaky_refresh)
    return refresh_calls


def test_log_food_retry_after_lapsed_refresh_logs_once(connected, refresh_expires_once):
    result = asyncio.run(
        server.fitness_log_food(
            query="Banana",
            food_id="111",
            weight_id="20",
            date="2026-07-08",
            ctx=FakeContext(),
        )
    )
    assert result["ok"] is True
    assert "refresh_warning" not in result
    assert len(posts_to(connected, "food/add")) == 1
    assert len(refresh_expires_once) == 2


def test_delete_food_retry_after_lapsed_refresh_removes_once(
    connected, refresh_expires_once
):
    asyncio.run(
        server.fitness_delete_food(query="coffee", date="2026-07-08", ctx=FakeContext())
    )
    assert len(posts_to(connected, "food/remove")) == 1


def test_modify_food_retry_after_lapsed_refresh_writes_once(
    connected, refresh_expires_once
):
    asyncio.run(
        server.fitness_modify_food(
            query="coffee", new_query="banana", date="2026-07-08", ctx=FakeContext()
        )
    )
    assert len(posts_to(connected, "food/remove")) == 1
    assert len(posts_to(connected, "food/add")) == 1


def test_failed_refresh_after_write_warns_instead_of_raising(connected, monkeypatch):
    monkeypatch.setattr(server.refresh, "refresh_session", lambda: None)

    def always_expired(store, client, day):
        raise mfp_client.NotConnectedError("session expired")

    monkeypatch.setattr(server.sync, "refresh_day", always_expired)
    result = asyncio.run(
        server.fitness_delete_food(query="coffee", date="2026-07-08", ctx=FakeContext())
    )
    assert result["ok"] is True
    assert "don't repeat" in result["refresh_warning"]
    assert len(posts_to(connected, "food/remove")) == 1


@pytest.fixture
def refreshed_days(connected, monkeypatch):
    days = []
    monkeypatch.setattr(
        server.sync, "refresh_day", lambda store, client, day: days.append(day)
    )
    return days


def test_modify_food_refreshes_the_day_when_the_replacement_adds_nothing(
    connected, refreshed_days, diary_html, make_response
):
    connected.session.route("GET", "food/diary?date=", make_response(text=diary_html))
    with pytest.raises(food_logging.NothingLogged, match="Removed 'Coffee"):
        asyncio.run(
            server.fitness_modify_food(
                query="coffee", new_query="banana", date="2026-07-08", ctx=FakeContext()
            )
        )
    assert refreshed_days == [datetime.date(2026, 7, 8)]


def test_log_food_refreshes_the_day_when_the_read_back_fails(
    connected, refreshed_days, diary_html, make_response
):
    def diary_page(calls):
        if any(m == "POST" and "food/add" in url for m, url, _ in calls):
            raise RuntimeError("diary page did not load")
        return make_response(text=diary_html)

    connected.session.route("GET", "food/diary?date=", diary_page)
    with pytest.raises(food_logging.UnverifiedAdd):
        asyncio.run(
            server.fitness_log_food(
                query="Banana",
                food_id="111",
                weight_id="20",
                date="2026-07-08",
                ctx=FakeContext(),
            )
        )
    assert refreshed_days == [datetime.date(2026, 7, 8)]
    assert len(posts_to(connected, "food/add")) == 1


def test_pin_tools(local_store):
    local_store.set_pin("banana", "111", "10", "Banana", "1 medium")
    local_store.set_pin("oats", "333", "40", "Oats", None)
    assert [p["query"] for p in server.fitness_list_food_pins()["pins"]] == [
        "banana",
        "oats",
    ]
    assert server.fitness_clear_food_pin(query="Banana") == {"cleared": 1}
    assert server.fitness_clear_food_pin(clear_all=True) == {"cleared": 1}
    with pytest.raises(ValueError, match="pass query"):
        server.fitness_clear_food_pin()


def test_bulk_export_reads_cache_without_client(local_store):
    local_store.upsert_nutrition("2026-07-05", calories=1500.0)
    result = asyncio.run(
        server.fitness_bulk_export(start="2026-07-01", end="2026-07-08")
    )
    assert result["count"] == 1
    assert result["days"][0]["nutrition"]["calories"] == 1500.0


def test_log_water_tool_updates_remote_and_local_total(
    local_store, client, make_response, monkeypatch
):
    client.session.route(
        "GET", "food/water", make_response(json_data={"item": {"milliliters": 480}})
    )
    client.session.route("POST", "food/water", make_response(status_code=200))
    monkeypatch.setattr(server.mfp_client, "get_client", lambda: client)

    result = asyncio.run(
        server.fitness_log_water(amount=3, unit="cup", date="2026-07-08")
    )

    assert result["ok"] is True
    assert result["water_ml"] == 1200.0
    assert local_store.day_record("2026-07-08")["nutrition"]["water_ml"] == 1200.0


def test_bad_input_naming_an_auth_word_reports_the_input_not_the_session(
    connected, monkeypatch
):
    def explode():
        raise AssertionError("refresh must not run")

    monkeypatch.setattr(server.refresh, "refresh_session", explode)
    with pytest.raises(ValueError, match="unknown water unit 'token'"):
        asyncio.run(server.fitness_log_water(amount=1, unit="token", ctx=FakeContext()))
    with pytest.raises(food_logging.DraftNotFound, match="'session'"):
        asyncio.run(
            server.fitness_log_food(draft_id="session", option=1, ctx=FakeContext())
        )


def test_tools_list_without_a_session(monkeypatch):
    def no_session():
        raise mfp_client.NotConnectedError("not connected")

    monkeypatch.setattr(mfp_client, "get_client", no_session)
    tools = asyncio.run(server.mcp.list_tools())
    assert tools
    for tool in tools:
        assert tool.title, tool.name
        assert tool.annotations.read_only_hint is not None, tool.name
        assert tool.annotations.open_world_hint is not None, tool.name
        if not tool.annotations.read_only_hint:
            assert tool.annotations.destructive_hint is not None, tool.name
            assert tool.annotations.idempotent_hint is not None, tool.name


def test_tools_that_remove_or_overwrite_are_marked_destructive():
    tools = {tool.name: tool for tool in asyncio.run(server.mcp.list_tools())}
    for name in [
        "fitness_delete_food",
        "fitness_delete_exercise",
        "fitness_modify_food",
        "fitness_delete_custom",
    ]:
        assert tools[name].annotations.destructive_hint, name
    assert not tools["fitness_log_food"].annotations.destructive_hint
    assert not tools["fitness_log_food"].annotations.idempotent_hint


def test_read_only_tools_are_explicitly_non_destructive():
    tools = asyncio.run(server.mcp.list_tools())
    read_only = [tool for tool in tools if tool.annotations.read_only_hint]
    assert read_only
    for tool in read_only:
        assert tool.annotations.destructive_hint is False, tool.name


def test_tool_errors_reach_the_model_with_their_message():
    with pytest.raises(ToolError, match="pass query, or clear_all=True"):
        asyncio.run(server.mcp.call_tool("fitness_clear_food_pin", {}))


def test_unknown_meal_error_lists_the_configured_meals(monkeypatch):
    def unknown_meal(*args, **kwargs):
        raise diary.UnknownMeal(
            "no MyFitnessPal meal named 'brunch'. Configured meals: Breakfast"
        )

    monkeypatch.setattr(server, "with_session", unknown_meal)
    with pytest.raises(ToolError, match="Configured meals: Breakfast"):
        asyncio.run(
            server.mcp.call_tool("fitness_log_food", {"query": "egg", "meal": "brunch"})
        )


def test_bulk_export_sync_first_backfills_the_requested_range(
    local_store, client, monkeypatch
):
    monkeypatch.setattr(server.mfp_client, "get_client", lambda: client)
    backfilled = []
    monkeypatch.setattr(
        server.sync,
        "backfill",
        lambda store, mfp, start, end: backfilled.append((mfp, start, end)),
    )
    asyncio.run(
        server.fitness_bulk_export(
            start="2025-01-01", end="2025-01-31", sync_first=True
        )
    )
    assert backfilled == [
        (client, datetime.date(2025, 1, 1), datetime.date(2025, 1, 31))
    ]


def test_modify_food_rejected_add_never_reruns_the_delete(
    connected, make_response, monkeypatch
):
    def explode():
        raise AssertionError("a refresh would re-run the delete")

    monkeypatch.setattr(server.refresh, "refresh_session", explode)
    connected.session.route("POST", "food/add", make_response(status_code=403))
    with pytest.raises(food_logging.ReplacementFailed, match="no longer in the diary"):
        asyncio.run(
            server.fitness_modify_food(
                query="coffee", new_query="banana", date="2026-07-08"
            )
        )
    removes = [c for c in connected.session.calls if "food/remove" in c[1]]
    assert len(removes) == 1


@pytest.mark.parametrize("value", ["07/08/2026", "yesterday", "2026-13-01"])
def test_bad_dates_name_the_expected_format(value):
    with pytest.raises(ValueError, match="YYYY-MM-DD") as raised:
        server.parse_day(value)
    assert repr(value) in str(raised.value)
    assert not mfp_client.is_auth_error(raised.value)


def _logged_times(client):
    return [
        kwargs["data"].get("food_entry[consumed_at]")
        for method, url, kwargs in client.session.calls
        if method == "POST" and "food/add" in url
    ]


def test_every_way_of_logging_a_food_can_save_the_time_eaten(connected, local_store):
    local_store.set_pin("shake", "555", "77", "Whey Shake", "1 scoop")
    draft = asyncio.run(server.fitness_draft_food(query="banana"))
    for choice in (
        {"draft_id": draft["draft_id"], "option": 1},
        {"food_id": "111", "weight_id": "20"},
        {"query": "shake"},
    ):
        result = asyncio.run(server.fitness_log_food(**choice, time="15:30"))
        assert result["time"] == "15:30"
    replaced = asyncio.run(
        server.fitness_modify_food(query="coffee", new_query="shake", time="07:05")
    )
    assert replaced["time"] == "07:05"
    replaced = asyncio.run(
        server.fitness_modify_food(
            query="coffee", draft_id=draft["draft_id"], option=1, time="00:00"
        )
    )
    assert replaced["time"] == "00:00"
    assert _logged_times(connected) == [
        "15:30:00",
        "15:30:00",
        "15:30:00",
        "07:05:00",
        "00:00:00",
    ]


def test_logging_without_a_time_sends_none(connected):
    result = asyncio.run(server.fitness_log_food(food_id="111", weight_id="20"))
    assert "time" not in result
    assert _logged_times(connected) == [None]


@pytest.mark.parametrize("value", ["25:00", "3:15 PM", "15", "15:30:00", ""])
def test_a_bad_time_is_refused_before_the_diary_is_touched(connected, value):
    with pytest.raises(ValueError, match="24-hour HH:MM") as raised:
        asyncio.run(
            server.fitness_modify_food(query="coffee", new_query="banana", time=value)
        )
    assert not mfp_client.is_auth_error(raised.value)
    with pytest.raises(ValueError, match="24-hour HH:MM"):
        asyncio.run(server.fitness_log_food(food_id="111", weight_id="20", time=value))
    assert connected.session.calls == []


def test_amount_schema_accepts_numbers_so_the_server_can_explain_the_unit():
    tools = {tool.name: tool for tool in asyncio.run(server.mcp.list_tools())}
    for name in ("fitness_log_food", "fitness_modify_food"):
        kinds = {
            option.get("type")
            for option in tools[name].input_schema["properties"]["amount"]["anyOf"]
        }
        assert {"string", "number"} <= kinds
