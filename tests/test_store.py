import datetime
import sqlite3
import threading
from pathlib import Path

import pytest

from myfitnesspal_mcp.store import Store


def test_reads_never_see_a_half_replaced_diary():
    store = Store(Path(":memory:"))
    day = "2026-07-01"
    entries = [{"meal": "Lunch", "name": f"Item {index}"} for index in range(3)]
    store.replace_diary(day, entries)
    writing = threading.Event()
    writing.set()

    def rewrite_repeatedly():
        while writing.is_set():
            store.replace_diary(day, entries)

    writer = threading.Thread(target=rewrite_repeatedly)
    writer.start()
    try:
        observed_sizes = {len(store.diary(day)) for _ in range(500)}
    finally:
        writing.clear()
        writer.join(5)

    assert observed_sizes == {3}


def test_upsert_nutrition_partial_updates(store):
    store.upsert_nutrition("2026-07-01", calories=1800.0, protein=120.0)
    store.upsert_nutrition("2026-07-01", weight=80.5)
    row = store.day_record("2026-07-01")["nutrition"]
    assert row["calories"] == 1800.0
    assert row["protein"] == 120.0
    assert row["weight"] == 80.5


def test_upsert_nutrition_rejects_unknown_fields(store):
    with pytest.raises(ValueError, match="unknown nutrition fields"):
        store.upsert_nutrition("2026-07-01", steps=10000)


def test_replace_diary(store):
    store.replace_diary(
        "2026-07-01", [{"meal": "Breakfast", "name": "Egg", "calories": 70}]
    )
    store.replace_diary(
        "2026-07-01",
        [
            {"meal": "Breakfast", "name": "Oats", "calories": 300},
            {"meal": "Lunch", "name": "Salad", "calories": 250},
        ],
    )
    entries = store.diary("2026-07-01")
    assert [e["name"] for e in entries] == ["Oats", "Salad"]


def test_feel_upsert(store):
    store.set_feel("2026-07-01", "tired", 2)
    store.set_feel("2026-07-01", "better after coffee", 4)
    assert store.feel("2026-07-01") == {
        "day": "2026-07-01",
        "note": "better after coffee",
        "rating": 4,
    }
    assert store.feel("2026-07-02") is None


def test_note_upsert(store):
    store.set_note("2026-07-01", "first draft")
    store.set_note("2026-07-01", "final note")
    assert store.note("2026-07-01") == "final note"
    assert store.note("2026-07-02") is None


def test_trend_filters_nulls_and_orders(store):
    store.upsert_nutrition("2026-07-02", weight=81.0)
    store.upsert_nutrition("2026-07-01", weight=80.0)
    store.upsert_nutrition("2026-07-03", calories=2000.0)
    points = store.trend("weight", "2026-07-01", "2026-07-31")
    assert points == [
        {"day": "2026-07-01", "value": 80.0},
        {"day": "2026-07-02", "value": 81.0},
    ]


def test_trend_unknown_metric(store):
    with pytest.raises(ValueError, match="unknown metric"):
        store.trend("steps", "2026-07-01", "2026-07-31")


def test_days_with_synced_diary(store):
    store.mark_diary_synced("2026-07-01")
    store.mark_diary_synced("2026-07-05")
    assert store.days_with_synced_diary("2026-07-01", "2026-07-04") == {"2026-07-01"}


def test_partial_row_is_not_a_synced_diary(store):
    """A weigh-in creates a row before the diary is ever fetched; that row must
    not hide the day from gap-fill."""
    store.upsert_nutrition("2026-07-01", weight=80.0)
    assert store.days_with_synced_diary("2026-07-01", "2026-07-01") == set()

    store.mark_diary_synced("2026-07-01")
    store.upsert_nutrition("2026-07-01", weight=79.5)
    assert store.days_with_synced_diary("2026-07-01", "2026-07-01") == {"2026-07-01"}


def test_nutrition_hides_sync_bookkeeping(store):
    store.upsert_nutrition("2026-07-01", calories=1800.0)
    store.mark_diary_synced("2026-07-01")
    assert "diary_synced" not in store.day_record("2026-07-01")["nutrition"]


def test_migrates_pre_diary_synced_database(tmp_path):
    path = tmp_path / "old.db"
    legacy = sqlite3.connect(str(path))
    legacy.executescript(
        """
        CREATE TABLE day_nutrition (
            day TEXT PRIMARY KEY, calories REAL, protein REAL, carbs REAL,
            fat REAL, water_ml REAL, weight REAL, goal_calories REAL
        );
        INSERT INTO day_nutrition (day, calories) VALUES ('2026-07-01', 2000.0);
        INSERT INTO day_nutrition (day, water_ml) VALUES ('2026-07-02', 500.0);
        INSERT INTO day_nutrition (day, weight) VALUES ('2026-07-03', 80.0);
        """
    )
    legacy.commit()
    legacy.close()

    store = Store(path)
    assert store.days_with_synced_diary("2026-07-01", "2026-07-03") == set()
    assert store.day_record("2026-07-01")["nutrition"]["calories"] == 2000.0
    assert store.day_record("2026-07-03")["nutrition"]["weight"] == 80.0


def test_export_range_unions_sources(store):
    store.upsert_nutrition("2026-07-01", calories=2000.0)
    store.replace_diary("2026-07-02", [{"meal": "Lunch", "name": "Soup"}])
    store.set_feel("2026-07-03", "good", 5)
    store.set_note("2026-07-04", "walked 10k steps")
    days = store.export_range("2026-07-01", "2026-07-31")
    assert [d["day"] for d in days] == [
        "2026-07-01",
        "2026-07-02",
        "2026-07-03",
        "2026-07-04",
    ]
    assert days[1]["diary"][0]["name"] == "Soup"
    assert days[2]["feel"]["rating"] == 5
    assert days[3]["note"] == "walked 10k steps"


def test_export_range_ignores_empty_notes(store):
    store.set_note("2026-07-05", None)
    store.set_note("2026-07-06", "")
    assert store.export_range("2026-07-01", "2026-07-31") == []


def test_mark_synced_roundtrip(store):
    assert store.last_synced_on() is None
    store.mark_synced(datetime.date(2026, 7, 1))
    assert store.last_synced_on() == "2026-07-01"


def test_pin_roundtrip_normalizes_query(store):
    store.set_pin("  Greek   Yogurt ", "111", "10", "Greek Yogurt", "1 cup")
    pin = store.pin("greek yogurt")
    assert pin["food_id"] == "111"
    assert pin["weight_id"] == "10"
    assert pin["serving"] == "1 cup"
    assert pin["query"] == "greek yogurt"


def test_pin_overwrites_previous_choice(store):
    store.set_pin("banana", "111", "10", "Banana", "1 medium")
    store.set_pin("Banana", "222", "30", "Banana, organic", "1 large")
    assert [p["food_id"] for p in store.pins()] == ["222"]


def test_clear_pin_and_clear_all(store):
    store.set_pin("banana", "111", "10", "Banana", None)
    store.set_pin("oats", "333", "40", "Oats", None)
    assert store.clear_pin("BANANA") is True
    assert store.clear_pin("banana") is False
    assert store.pin("banana") is None
    assert store.clear_pins() == 1
    assert store.pins() == []


def test_draft_roundtrip_and_expiry(store):
    created = datetime.datetime(2026, 9, 28, 12, tzinfo=datetime.timezone.utc)
    draft_id = store.save_draft({"query": "banana", "options": [1]}, now=created)
    later = created + datetime.timedelta(hours=23)
    assert store.draft(draft_id, now=later) == {"query": "banana", "options": [1]}
    expired = created + datetime.timedelta(hours=25)
    assert store.draft(draft_id, now=expired) is None
    assert store.draft("missing") is None


def test_save_draft_purges_expired_drafts(store):
    created = datetime.datetime(2026, 9, 28, 12, tzinfo=datetime.timezone.utc)
    old_id = store.save_draft({"query": "old"}, now=created)
    store.save_draft({"query": "new"}, now=created + datetime.timedelta(days=2))
    row = store.conn.execute(
        "SELECT 1 FROM food_draft WHERE draft_id = ?", (old_id,)
    ).fetchone()
    assert row is None


def test_existing_database_gains_pin_and_draft_tables(tmp_path):
    path = tmp_path / "legacy.db"
    legacy = sqlite3.connect(path)
    legacy.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT)")
    legacy.commit()
    legacy.close()
    store = Store(path)
    store.set_pin("banana", "111", "10", "Banana", None)
    assert store.pin("banana")["food_id"] == "111"


def test_migration_adds_goal_columns_and_keeps_data(tmp_path):
    path = tmp_path / "v043.db"
    legacy = sqlite3.connect(str(path))
    legacy.executescript(
        """
        CREATE TABLE day_nutrition (
            day TEXT PRIMARY KEY, calories REAL, protein REAL, carbs REAL,
            fat REAL, water_ml REAL, weight REAL, goal_calories REAL,
            diary_synced INTEGER NOT NULL DEFAULT 0
        );
        INSERT INTO day_nutrition (day, calories, goal_calories, diary_synced)
        VALUES ('2026-07-01', 1800.0, 2000.0, 1);
        """
    )
    legacy.commit()
    legacy.close()

    store = Store(path)
    assert store.day_record("2026-07-01")["goals"] == {
        "calories": 2000.0,
        "protein": None,
        "carbs": None,
        "fat": None,
    }
    store.upsert_nutrition("2026-07-01", goal_protein=150.0)
    assert store.day_record("2026-07-01")["goals"]["protein"] == 150.0


def test_days_synced_by_an_older_release_are_refetched_once(tmp_path):
    path = tmp_path / "v060.db"
    older = Store(path)
    older.upsert_nutrition("2026-07-01", calories=200.0)
    older.mark_diary_synced("2026-07-01")
    older.mark_synced(datetime.date(2026, 7, 1))
    older.conn.execute("PRAGMA user_version = 0")
    older.conn.commit()

    upgraded = Store(path)
    assert upgraded.days_with_synced_diary("2026-07-01", "2026-07-01") == set()
    assert upgraded.last_synced_on() is None
    assert upgraded.day_record("2026-07-01")["nutrition"]["calories"] == 200.0

    upgraded.mark_diary_synced("2026-07-01")
    reopened = Store(path)
    assert reopened.days_with_synced_diary("2026-07-01", "2026-07-01") == {"2026-07-01"}


def test_day_record_reports_goals_and_remaining():
    store = Store(Path(":memory:"))
    store.upsert_nutrition(
        "2026-07-01",
        calories=1850.0,
        protein=171.5,
        carbs=100.0,
        goal_calories=2000.0,
        goal_protein=160.0,
        goal_carbs=200.0,
    )
    record = store.day_record("2026-07-01")
    assert record["goals"] == {
        "calories": 2000.0,
        "protein": 160.0,
        "carbs": 200.0,
        "fat": None,
    }
    assert record["remaining"] == {
        "calories": 150.0,
        "protein": -11.5,
        "carbs": 100.0,
        "fat": None,
    }


def test_day_record_of_an_unknown_day_has_no_goals():
    record = Store(Path(":memory:")).day_record("2026-07-01")
    assert record["nutrition"] is None
    assert record["goals"] == dict.fromkeys(("calories", "protein", "carbs", "fat"))
    assert set(record["remaining"].values()) == {None}
