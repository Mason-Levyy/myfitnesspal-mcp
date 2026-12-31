import asyncio
import datetime
import math

import pytest
from conftest import FIXTURES, FakeClient, FakeResponse
from lxml import html as lh
from mcp.server.mcpserver.exceptions import ToolError

from myfitnesspal_mcp import diary, food_logging, quick_add, server
from myfitnesspal_mcp.entry_matching import AmbiguousEntry
from myfitnesspal_mcp.store import Store

DAY = datetime.date(2026, 7, 8)
NEW_ROW = (
    '<tr><td><a href="/food/quick_add/9000{n}?meal={meal}">'
    "Quick Add Calories, 1 serving</a></td><td>250</td></tr>"
)


def quick_add_html():
    return (FIXTURES / "diary_quick_add.html").read_text()


def diary_after_quick_add(before_html, *, meal_header="Déjeuner", adds_entry=True):
    """Each POST to /api/services/diary puts one new Quick Add row under
    meal_header, the way MyFitnessPal's diary shows them."""

    def respond(calls):
        posts = sum(1 for m, url, _ in calls if m == "POST" and "services/diary" in url)
        if not adds_entry:
            posts = 0
        rows = "".join(NEW_ROW.format(n=n, meal=1) for n in range(posts))
        anchor = f'<tr class="meal_header"><td>{meal_header}</td></tr>'
        return FakeResponse(text=before_html.replace(anchor, anchor + rows))

    return respond


@pytest.fixture
def qa_client():
    fake = FakeClient()
    fake.session.route(
        "GET", "food/diary?date=", diary_after_quick_add(quick_add_html())
    )
    fake.session.route("POST", "api/services/diary", FakeResponse(status_code=200))
    return fake


def amounts(**overrides):
    return quick_add.validate(**{"calories": 250, **overrides})


def posted_bodies(client):
    return [
        kwargs["json"]
        for method, url, kwargs in client.session.calls
        if method == "POST" and "api/services/diary" in url
    ]


def test_posts_the_web_apps_quick_add_request(qa_client):
    result = quick_add.quick_add(
        qa_client, DAY, "lunch", amounts(carbs=30, fat=7.5, protein=12)
    )
    [body] = posted_bodies(qa_client)
    assert body == {
        "items": [
            {
                "meal_name": "Lunch",
                "date": "2026-07-08",
                "nutritional_contents": {
                    "fat": "7.5",
                    "carbohydrates": "30",
                    "protein": "12",
                    "energy": {"value": 250, "unit": "calories"},
                },
                "type": "quick_add",
            }
        ]
    }
    _, url, kwargs = next(c for c in qa_client.session.calls if c[0] == "POST")
    assert url == "https://www.myfitnesspal.com/api/services/diary"
    assert kwargs["headers"]["Content-Type"].startswith("application/json")
    assert kwargs["headers"]["Authorization"] == "Bearer fake-token"
    assert result["meal"] == "Déjeuner"
    assert result["added_entries"] == [
        {
            "meal": "déjeuner",
            "name": "Quick Add Calories, 1 serving (250 calories)",
        }
    ]
    assert "warning" not in result


def test_quick_add_saves_the_time_eaten(qa_client):
    result = quick_add.quick_add(
        qa_client, DAY, "lunch", amounts(), eaten_at=datetime.time(12, 5)
    )
    [body] = posted_bodies(qa_client)
    assert body["items"][0]["consumed_at"] == "12:05:00"
    assert result["time"] == "12:05"


def test_calories_only_sends_zero_macros(qa_client):
    result = quick_add.quick_add(qa_client, DAY, "breakfast", amounts(calories=90.5))
    [body] = posted_bodies(qa_client)
    contents = body["items"][0]["nutritional_contents"]
    assert contents == {
        "fat": "0",
        "carbohydrates": "0",
        "protein": "0",
        "energy": {"value": 90.5, "unit": "calories"},
    }
    assert body["items"][0]["meal_name"] == "Breakfast"
    assert result["carbs"] is None


def test_translated_meal_labels_resolve_to_stored_names(qa_client):
    quick_add.quick_add(qa_client, DAY, "Dîner", amounts())
    assert posted_bodies(qa_client)[0]["items"][0]["meal_name"] == "Dinner"


def test_custom_meal_beyond_the_defaults_uses_its_label():
    labels = ["Breakfast", "Lunch", "dinner", "Snacks", "Supplements"]
    assert quick_add.api_meal_name(4, labels) == "Supplements"
    assert quick_add.api_meal_name(2, labels) == "Dinner"


@pytest.mark.parametrize(
    ("labels", "position"),
    [
        (["Breakfast", "Morning Snack", "Lunch", "Dinner"], 1),
        (["Pre-workout", "Breakfast", "Lunch", "Dinner"], 0),
        (["Breakfast", "Lunch", "Dinner", "Dessert"], 3),
        (["Breakfast", "Morning Snack", "Lunch", "Afternoon Snack", "Dinner"], 3),
    ],
)
def test_custom_meal_among_the_defaults_uses_its_label(labels, position):
    assert quick_add.api_meal_name(position, labels) == labels[position]


def test_a_translated_diary_that_shows_lunch_still_sends_the_stored_names():
    labels = ["Ontbijt", "Lunch", "Avondeten", "Snacks"]
    sent = [quick_add.api_meal_name(position, labels) for position in range(4)]
    assert sent == ["Breakfast", "Lunch", "Dinner", "Snacks"]


def test_quick_add_sends_a_custom_meal_that_sits_before_lunch(qa_client):
    page = (
        quick_add_html()
        .replace("Petit-déjeuner", "Breakfast")
        .replace("Déjeuner", "Morning Snack")
        .replace("Dîner", "Lunch")
    )
    qa_client.session.route(
        "GET",
        "food/diary?date=",
        diary_after_quick_add(page, meal_header="Morning Snack"),
    )
    result = quick_add.quick_add(qa_client, DAY, "morning snack", amounts())
    assert posted_bodies(qa_client)[0]["items"][0]["meal_name"] == "Morning Snack"
    assert "warning" not in result


def test_unknown_meal_posts_nothing(qa_client):
    with pytest.raises(
        Exception, match="Configured meals: Petit-déjeuner, Déjeuner, Dîner"
    ):
        quick_add.quick_add(qa_client, DAY, "brunch", amounts())
    assert posted_bodies(qa_client) == []


def test_entry_landing_in_another_meal_is_reported(qa_client):
    qa_client.session.route(
        "GET",
        "food/diary?date=",
        diary_after_quick_add(quick_add_html(), meal_header="Dîner"),
    )
    result = quick_add.quick_add(qa_client, DAY, "lunch", amounts())
    assert (
        result["warning"] == "MyFitnessPal put the entry in dîner instead of Déjeuner"
    )


def test_accepted_but_missing_entry_raises_nothing_logged(qa_client):
    qa_client.session.route(
        "GET",
        "food/diary?date=",
        diary_after_quick_add(quick_add_html(), adds_entry=False),
    )
    with pytest.raises(food_logging.NothingLogged, match="no new entry appeared"):
        quick_add.quick_add(qa_client, DAY, "lunch", amounts())
    assert len(posted_bodies(qa_client)) == 1


def test_unreadable_read_back_says_check_before_retrying(qa_client):
    pages = iter([FakeResponse(text=quick_add_html()), FakeResponse(status_code=502)])
    qa_client.session.route("GET", "food/diary?date=", lambda calls: next(pages))
    with pytest.raises(food_logging.UnverifiedAdd, match="before adding it again"):
        quick_add.quick_add(qa_client, DAY, "lunch", amounts())
    assert len(posted_bodies(qa_client)) == 1


def test_refused_macros_explain_premium_and_are_not_an_auth_error(qa_client):
    qa_client.session.route("POST", "api/services/diary", FakeResponse(status_code=400))
    with pytest.raises(quick_add.QuickAddRefused, match="calories only") as excinfo:
        quick_add.quick_add(qa_client, DAY, "lunch", amounts(protein=20))
    assert not server.mfp_client.is_auth_error(excinfo.value)


def test_other_http_errors_surface_the_status(qa_client):
    qa_client.session.route("POST", "api/services/diary", FakeResponse(status_code=500))
    with pytest.raises(RuntimeError, match="returned HTTP 500"):
        quick_add.quick_add(qa_client, DAY, "lunch", amounts())


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"calories": 0}, "calories must be greater than 0"),
        ({"calories": -5}, "calories must be greater than 0"),
        ({"calories": 10001}, "at most 10000"),
        ({"calories": math.nan}, "finite"),
        ({"calories": math.inf}, "finite"),
        ({"calories": True}, "must be a number"),
        ({"calories": "200"}, "must be a number"),
        ({"calories": 100, "protein": -1}, "protein must be 0"),
        ({"calories": 100, "fat": 1001}, "at most 1000"),
        ({"calories": 100, "carbs": math.nan}, "finite"),
    ],
)
def test_validation(kwargs, message):
    with pytest.raises(ValueError, match=message):
        quick_add.validate(**kwargs)


def test_quick_add_rows_are_read_with_their_ids_and_calories():
    entries = diary.diary_entries(lh.fromstring(quick_add_html()))
    assert entries == [
        {
            "entry_id": "f1",
            "meal": "petit-déjeuner",
            "name": "Sample Food, 1 serving",
        },
        {
            "entry_id": "123456",
            "meal": "petit-déjeuner",
            "name": "Quick Add Calories, 1 serving (350 calories)",
        },
    ]


def test_delete_food_removes_a_quick_add_entry(qa_client):
    qa_client.session.route("POST", "food/remove/123456", FakeResponse())
    removed = diary.delete_food(qa_client, DAY, "Quick Add")
    assert removed["removed"] == "Quick Add Calories, 1 serving (350 calories)"


def test_delete_food_never_guesses_between_different_quick_adds(qa_client):
    row = (
        '<tr><td><a href="/food/quick_add/777?meal=0">'
        "Quick Add Calories, 1 serving</a></td><td>900</td></tr>"
    )
    second_meal = '<tr class="meal_header"><td>Déjeuner</td></tr>'
    page = quick_add_html().replace(second_meal, row + second_meal)
    qa_client.session.route("GET", "food/diary?date=", FakeResponse(text=page))
    qa_client.session.route("POST", "food/remove/777", FakeResponse())
    with pytest.raises(AmbiguousEntry, match="350 calories.*900 calories"):
        diary.delete_food(qa_client, DAY, "Quick Add Calories, 1 serving")
    assert not [c for c in qa_client.session.calls if c[0] == "POST"]
    removed = diary.delete_food(qa_client, DAY, "900 calories")
    assert removed["removed"] == "Quick Add Calories, 1 serving (900 calories)"


@pytest.fixture
def connected(qa_client, tmp_path, monkeypatch):
    monkeypatch.setattr(server, "_store", Store(tmp_path / "server.db"))
    monkeypatch.setattr(server.mfp_client, "get_client", lambda: qa_client)
    monkeypatch.setattr(server.sync, "refresh_day", lambda store, client, day: None)
    return qa_client


class FakeContext:
    async def info(self, message):
        pass


def test_tool_logs_once_and_returns_the_entry(connected):
    result = asyncio.run(
        server.fitness_quick_add(
            calories=300, meal="lunch", date="2026-07-08", protein=25, ctx=FakeContext()
        )
    )
    assert result["ok"] is True
    assert result["calories"] == 300
    assert result["protein"] == 25
    assert result["added_entries"][0]["meal"] == "déjeuner"
    assert result["day"]["day"] == "2026-07-08"
    assert len(posted_bodies(connected)) == 1


def test_tool_validates_before_touching_myfitnesspal(monkeypatch):
    def no_client():
        raise AssertionError("validation must run before connecting")

    monkeypatch.setattr(server.mfp_client, "get_client", no_client)
    with pytest.raises(ToolError, match="calories must be greater than 0"):
        asyncio.run(
            server.mcp.call_tool("fitness_quick_add", {"calories": 0, "meal": "lunch"})
        )
    with pytest.raises(ToolError, match="dates must be YYYY-MM-DD"):
        asyncio.run(
            server.mcp.call_tool(
                "fitness_quick_add",
                {"calories": 100, "meal": "lunch", "date": "08/07/2026"},
            )
        )


def test_tool_does_not_retry_a_refused_write(connected, monkeypatch):
    def explode():
        raise AssertionError("refresh must not run")

    monkeypatch.setattr(server.refresh, "refresh_session", explode)
    connected.session.route("POST", "api/services/diary", FakeResponse(status_code=500))
    with pytest.raises(RuntimeError, match="HTTP 500"):
        asyncio.run(
            server.fitness_quick_add(
                calories=100, meal="lunch", date="2026-07-08", ctx=FakeContext()
            )
        )
    assert len(posted_bodies(connected)) == 1


def test_tool_schema_and_annotations():
    tools = {tool.name: tool for tool in asyncio.run(server.mcp.list_tools())}
    tool = tools["fitness_quick_add"]
    assert tool.annotations.read_only_hint is False
    assert tool.annotations.destructive_hint is False
    assert tool.annotations.idempotent_hint is False
    schema = tool.input_schema
    assert set(schema["required"]) == {"calories", "meal"}
    assert set(schema["properties"]) == {
        "calories",
        "meal",
        "date",
        "carbs",
        "fat",
        "protein",
        "time",
    }


@pytest.mark.parametrize("macros", [{}, {"protein": 20}])
def test_a_lapsed_website_session_is_an_auth_error(qa_client, lapsed_session, macros):
    qa_client.session.route("POST", "api/services/diary", lapsed_session)
    with pytest.raises(RuntimeError, match="session has expired") as excinfo:
        quick_add.quick_add(qa_client, DAY, "lunch", amounts(**macros))
    assert server.mfp_client.is_auth_error(excinfo.value)
