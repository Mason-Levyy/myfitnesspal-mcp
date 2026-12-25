import datetime
import threading

import pytest
from conftest import FakeClient, FakeResponse

from myfitnesspal_mcp import mfp_client, sync

TODAY = datetime.date(2026, 7, 8)


def test_days_to_fetch_gaps_only():
    existing = {"2026-07-07", "2026-07-05"}
    start = TODAY - datetime.timedelta(days=3)
    days = sync.days_to_fetch(existing, start, TODAY, TODAY)
    assert days == [TODAY, datetime.date(2026, 7, 6)]


def test_days_to_fetch_always_includes_today():
    days = sync.days_to_fetch({TODAY.isoformat()}, TODAY, TODAY, TODAY)
    assert days == [TODAY]


def test_days_to_fetch_covers_a_past_range():
    start, end = datetime.date(2026, 1, 1), datetime.date(2026, 1, 3)
    days = sync.days_to_fetch({"2026-01-02"}, start, end, TODAY)
    assert days == [datetime.date(2026, 1, 3), datetime.date(2026, 1, 1)]


def test_days_to_fetch_skips_days_after_today():
    end = TODAY + datetime.timedelta(days=5)
    assert sync.days_to_fetch(set(), TODAY, end, TODAY) == [TODAY]


def fake_day():
    return {
        "foods": [
            {
                "meal": "breakfast",
                "name": "Oats",
                "nutrition": {"calories": 300, "protein": 10},
            },
            {
                "meal": "lunch",
                "name": "Pasta",
                "nutrition": {
                    "calories": 1800,
                    "protein": 140,
                    "carbohydrates": 200,
                    "fat": 70,
                },
            },
        ],
        "goals": {"calories": 2200},
    }


@pytest.fixture(autouse=True)
def reads_from_fake_client(monkeypatch):
    monkeypatch.setattr(
        sync.diary, "read_day", lambda client, day: client.read_day(day)
    )
    monkeypatch.setattr(sync.water, "get_water_ml", lambda client, day: 750.0)
    monkeypatch.setattr(
        sync.measurements,
        "weight_history",
        lambda client, since, until: client.weight_history(since, until),
    )


class FakeSyncClient(FakeClient):
    def __init__(self):
        super().__init__()
        self.fetched = []
        self.weights = {}
        self.session.route(
            "GET",
            "food/note",
            FakeResponse(json_data={"item": {"body": "today felt great"}}),
        )

    def read_day(self, day):
        self.fetched.append(day)
        return fake_day()

    def weight_history(self, since, until):
        self.measurements_earliest = since
        return {
            day: value for day, value in self.weights.items() if since <= day <= until
        }


def test_refresh_day_populates_store(store):
    client = FakeSyncClient()
    sync.refresh_day(store, client, TODAY)
    nutrition = store.day_record(TODAY.isoformat())["nutrition"]
    assert nutrition["calories"] == 2100.0
    assert nutrition["carbs"] == 200.0
    assert nutrition["water_ml"] == 750.0
    assert nutrition["goal_calories"] == 2200.0
    entries = store.diary(TODAY.isoformat())
    assert entries == [
        {
            "meal": "Breakfast",
            "name": "Oats",
            "calories": 300.0,
            "protein": 10.0,
            "carbs": None,
            "fat": None,
        },
        {
            "meal": "Lunch",
            "name": "Pasta",
            "calories": 1800.0,
            "protein": 140.0,
            "carbs": 200.0,
            "fat": 70.0,
        },
    ]
    assert store.note(TODAY.isoformat()) == "today felt great"


def test_refresh_day_stores_the_macro_goals(store):
    client = FakeSyncClient()
    goal_day = fake_day()
    goal_day["goals"] = {
        "calories": 2200,
        "protein": 160,
        "carbohydrates": 220,
        "fat": 70,
    }
    client.read_day = lambda day: goal_day
    sync.refresh_day(store, client, TODAY)
    assert store.day_record(TODAY.isoformat())["goals"] == {
        "calories": 2200.0,
        "protein": 160.0,
        "carbs": 220.0,
        "fat": 70.0,
    }


def test_poll_skips_when_synced_today(store, monkeypatch):
    client = FakeSyncClient()
    store.mark_synced(TODAY)
    sync.poll(store, client, today=TODAY)
    assert client.fetched == []
    sync.poll(store, client, force=True, days=1, today=TODAY)
    assert client.fetched != []


def test_concurrent_polls_fetch_once(store):
    today_fetch_started = threading.Event()
    let_fetch_finish = threading.Event()

    class SlowClient(FakeSyncClient):
        def read_day(self, day):
            if day == TODAY:
                today_fetch_started.set()
                let_fetch_finish.wait(5)
            return super().read_day(day)

    client = SlowClient()
    poll_today = {"days": 2, "today": TODAY}
    first = threading.Thread(target=sync.poll, args=(store, client), kwargs=poll_today)
    first.start()
    assert today_fetch_started.wait(5)
    second = threading.Thread(target=sync.poll, args=(store, client), kwargs=poll_today)
    second.start()
    let_fetch_finish.set()
    first.join(5)
    second.join(5)

    assert client.fetched.count(TODAY) == 1


def test_poll_records_weights(store):
    client = FakeSyncClient()
    client.weights = {TODAY: 80.0, TODAY - datetime.timedelta(days=400): 90.0}
    sync.poll(store, client, days=3, force=True, today=TODAY)
    assert store.day_record(TODAY.isoformat())["nutrition"]["weight"] == 80.0


def test_poll_backfills_weight_for_already_cached_day(store):
    """A weigh-in lands on a day whose nutrition is already cached.

    Such a day is absent from `days_to_fetch`, so keying the measurement query
    off the fetched days would strand the weight permanently.
    """
    window_start = TODAY - datetime.timedelta(days=2)
    yesterday = TODAY - datetime.timedelta(days=1)
    for day in (window_start, yesterday):
        store.upsert_nutrition(day.isoformat(), calories=2000.0)
        store.mark_diary_synced(day.isoformat())

    client = FakeSyncClient()
    client.weights = {yesterday: 79.5}
    sync.poll(store, client, days=3, force=True, today=TODAY)

    assert client.fetched == [TODAY]
    assert client.measurements_earliest == window_start
    assert store.day_record(yesterday.isoformat())["nutrition"]["weight"] == 79.5


def test_poll_fetches_past_day_that_only_has_a_weigh_in(store):
    """`fitness_log_weight` on a past date writes a weight-only row. Gap-fill
    must still fetch that day's diary rather than treat the row as cached."""
    yesterday = TODAY - datetime.timedelta(days=1)
    store.upsert_nutrition(yesterday.isoformat(), weight=80.0)

    client = FakeSyncClient()
    sync.poll(store, client, days=2, force=True, today=TODAY)

    assert client.fetched == [TODAY, yesterday]
    nutrition = store.day_record(yesterday.isoformat())["nutrition"]
    assert nutrition["calories"] == 2100.0
    assert nutrition["weight"] == 80.0


def test_poll_retries_day_whose_fetch_failed(store):
    """A transient failure in refresh_day followed by the weight backfill used
    to leave a weight-only row that blocked every later gap-fill."""
    yesterday = TODAY - datetime.timedelta(days=1)

    class FlakyClient(FakeSyncClient):
        def __init__(self):
            super().__init__()
            self.failing = {yesterday}

        def read_day(self, day):
            if day in self.failing:
                raise RuntimeError("MFP returned 502")
            return super().read_day(day)

    client = FlakyClient()
    client.weights = {yesterday: 80.0}
    sync.poll(store, client, days=2, force=True, today=TODAY)
    assert store.day_record(yesterday.isoformat())["nutrition"]["calories"] is None

    client.failing.clear()
    client.fetched.clear()
    sync.poll(store, client, days=2, force=True, today=TODAY)
    assert yesterday in client.fetched
    assert store.day_record(yesterday.isoformat())["nutrition"]["calories"] == 2100.0


def test_poll_propagates_auth_errors(store):
    class ExpiredClient(FakeSyncClient):
        def read_day(self, day):
            raise mfp_client.NotConnectedError("session expired")

    with pytest.raises(mfp_client.NotConnectedError):
        sync.poll(store, ExpiredClient(), days=2, force=True)


def test_poll_skips_bad_days_without_auth_errors(store):
    class FlakyClient(FakeSyncClient):
        def read_day(self, day):
            self.fetched.append(day)
            if len(self.fetched) == 1:
                raise ValueError("parse error")
            return fake_day()

    client = FlakyClient()
    sync.poll(store, client, days=2, force=True)
    assert len(client.fetched) == 2


def test_poll_with_zero_lookback_still_fetches_today(store, monkeypatch):
    monkeypatch.setenv("MFP_SYNC_DAYS", "0")
    client = FakeSyncClient()
    sync.poll(store, client, force=True, today=TODAY)
    assert client.fetched == [TODAY]


def test_backfill_syncs_the_requested_range(store):
    start, end = datetime.date(2026, 1, 1), datetime.date(2026, 1, 3)
    store.mark_diary_synced("2026-01-02")
    client = FakeSyncClient()
    client.weights = {datetime.date(2026, 1, 2): 81.0, TODAY: 80.0}

    sync.backfill(store, client, start, end, today=TODAY)

    assert client.fetched == [end, start]
    assert client.measurements_earliest == start
    assert store.day_record("2026-01-02")["nutrition"]["weight"] == 81.0
    assert store.day_record(TODAY.isoformat())["nutrition"] is None
    assert store.last_synced_on() is None


def test_backfill_of_a_future_range_fetches_nothing(store):
    client = FakeSyncClient()
    start = TODAY + datetime.timedelta(days=1)
    sync.backfill(store, client, start, start, today=TODAY)
    assert client.fetched == []


def test_poll_names_a_bad_sync_days_setting(store, monkeypatch):
    monkeypatch.setenv("MFP_SYNC_DAYS", "two weeks")
    with pytest.raises(ValueError, match="MFP_SYNC_DAYS must be a whole number"):
        sync.poll(store, FakeSyncClient(), force=True, today=TODAY)


def test_a_day_read_while_in_progress_is_fetched_again_the_next_day(store):
    tomorrow = TODAY + datetime.timedelta(days=1)
    client = FakeSyncClient()
    sync.poll(store, client, days=2, today=TODAY)
    client.fetched.clear()

    sync.poll(store, client, days=2, today=tomorrow)
    assert client.fetched == [tomorrow, TODAY]
    client.fetched.clear()

    sync.poll(store, client, days=2, force=True, today=tomorrow)
    assert client.fetched == [tomorrow]


def test_a_future_day_is_not_marked_synced(store):
    tomorrow = TODAY + datetime.timedelta(days=1)
    sync.refresh_day(store, FakeSyncClient(), tomorrow, today=TODAY)
    key = tomorrow.isoformat()
    assert store.days_with_synced_diary(key, key) == set()
