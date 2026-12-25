import datetime
import json
from pathlib import Path

import pytest
from lxml import html as lh

from myfitnesspal_mcp import measurements, mfp_client

TODAY = datetime.date(2026, 7, 8)
FIXTURES = Path(__file__).parent / "fixtures"


def route_weight_put(client, make_response, account_unit="kilograms"):
    client.session.route(
        "GET", "api/auth/csrf", make_response(json_data={"csrfToken": "csrf-1"})
    )
    client.session.route(
        "GET",
        "v2/users/user-1",
        make_response(
            json_data={"item": {"unit_preferences": {"weight": account_unit}}}
        ),
    )
    saved = {"type": "Weight", "value": 80.0, "date": "2026-07-08", "unit": "kilograms"}
    client.session.route(
        "PUT",
        "api/user-measurements/measurements",
        make_response(json_data={"items": [saved]}),
    )


def sent_weight(client):
    method, url, kwargs = client.session.calls[-1]
    assert (method, url) == (
        "PUT",
        "https://www.myfitnesspal.com/api/user-measurements/measurements",
    )
    assert kwargs["headers"]["X-CSRF-Token"] == "csrf-1"
    return kwargs["json"]["items"]


def test_set_weight_sends_the_given_unit(client, make_response):
    route_weight_put(client, make_response)
    result = measurements.set_weight(client, TODAY, 176.4, "LBS")
    assert result == {"day": "2026-07-08", "weight": 80.0, "unit": "kilograms"}
    assert sent_weight(client) == [
        {"type": "Weight", "date": "2026-07-08", "value": 176.4, "unit": "lbs"}
    ]
    assert not [c for c in client.session.calls if "v2/users" in c[1]]


def test_set_weight_defaults_to_the_accounts_unit(client, make_response):
    route_weight_put(client, make_response, account_unit="kilograms")
    measurements.set_weight(client, TODAY, 80.0)
    assert sent_weight(client)[0]["unit"] == "kg"


def test_set_weight_lets_an_expired_session_reach_the_refresh(client, make_response):
    route_weight_put(client, make_response)
    client.session.route("GET", "v2/users/user-1", make_response(status_code=401))
    with pytest.raises(RuntimeError, match="401") as raised:
        measurements.set_weight(client, TODAY, 80.0)
    assert mfp_client.is_auth_error(raised.value)


def test_set_weight_treats_a_missing_csrf_token_as_an_auth_failure(
    client, make_response
):
    route_weight_put(client, make_response)
    client.session.route(
        "GET", "api/auth/csrf", make_response(text="<html>Just a moment...</html>")
    )
    with pytest.raises(RuntimeError, match="csrf") as raised:
        measurements.set_weight(client, TODAY, 80.0, "kg")
    assert mfp_client.is_auth_error(raised.value)
    assert not [c for c in client.session.calls if c[0] == "PUT"]


@pytest.mark.parametrize(
    "profile",
    [
        {"status_code": 500},
        {"json_data": {"item": {}}},
        {"json_data": {"item": {"unit_preferences": None}}},
        {"json_data": {"item": {"unit_preferences": {"weight": None}}}},
    ],
)
def test_set_weight_asks_for_a_unit_when_the_profile_is_unreadable(
    client, make_response, profile
):
    route_weight_put(client, make_response)
    client.session.route("GET", "v2/users/user-1", make_response(**profile))
    with pytest.raises(ValueError, match="nothing was logged; pass unit"):
        measurements.set_weight(client, TODAY, 80.0)
    assert not [c for c in client.session.calls if c[0] == "PUT"]


@pytest.mark.parametrize("account_unit", ["pounds", "stones"])
def test_set_weight_logs_pound_and_stone_accounts_in_pounds(
    client, make_response, account_unit
):
    route_weight_put(client, make_response, account_unit=account_unit)
    measurements.set_weight(client, TODAY, 176.4)
    assert sent_weight(client)[0]["unit"] == "lbs"


@pytest.mark.parametrize(
    ("value", "unit", "sent"),
    [
        (80000, "g", (80.0, "kg")),
        (80, "Kilograms", (80.0, "kg")),
        (2822.4, "oz", (176.4, "lbs")),
        (176.4, "pounds", (176.4, "lbs")),
    ],
)
def test_set_weight_sends_metric_as_kg_and_imperial_as_lbs(
    client, make_response, value, unit, sent
):
    route_weight_put(client, make_response)
    measurements.set_weight(client, TODAY, value, unit)
    item = sent_weight(client)[0]
    assert (item["value"], item["unit"]) == sent


@pytest.mark.parametrize("unit", ["st", "ml", "cup"])
def test_set_weight_refuses_a_unit_that_isnt_a_weight(client, make_response, unit):
    route_weight_put(client, make_response)
    with pytest.raises(ValueError, match="g, kg, oz or lb"):
        measurements.set_weight(client, TODAY, 12.5, unit)
    assert not [c for c in client.session.calls if c[0] == "PUT"]


def next_data_page(items):
    data = {
        "queryKey": ["measurements", "Weight", 1],
        "state": {"data": {"items": items}},
    }
    payload = {"props": {"pageProps": {"dehydratedState": {"queries": [data]}}}}
    return f'<script id="__NEXT_DATA__">{json.dumps(payload)}</script>'


def test_page_weights_skip_empty_weigh_ins():
    doc = lh.fromstring((FIXTURES / "measurements.html").read_text())
    assert measurements.page_weights(doc) == {
        datetime.date(2026, 7, 8): 80.4,
        datetime.date(2026, 7, 5): 80.9,
        datetime.date(2026, 6, 28): 81.6,
    }


def test_weight_history_pages_back_until_the_start(client, make_response):
    older = [{"date": "2026-06-20", "value": 82.0}, {"date": "2026-06-01", "value": 83}]
    client.session.route(
        "GET",
        "measurements/edit?page=1&type=Weight",
        make_response(text=(FIXTURES / "measurements.html").read_text()),
    )
    client.session.route(
        "GET",
        "measurements/edit?page=2&type=Weight",
        make_response(text=next_data_page(older)),
    )
    since = datetime.date(2026, 6, 10)
    history = measurements.weight_history(
        client, since, until=datetime.date(2026, 7, 6)
    )
    assert history == {
        datetime.date(2026, 7, 5): 80.9,
        datetime.date(2026, 6, 28): 81.6,
        datetime.date(2026, 6, 20): 82.0,
    }
    pages = [url for _, url, _ in client.session.calls]
    assert len(pages) == 2


def test_weight_history_stops_on_an_empty_page(client, make_response):
    client.session.route(
        "GET", "measurements/edit", make_response(text=next_data_page([]))
    )
    assert measurements.weight_history(client, datetime.date(2026, 1, 1), TODAY) == {}
    assert len(client.session.calls) == 1


def test_weight_history_stops_when_a_page_repeats(client, make_response):
    client.session.route(
        "GET",
        "measurements/edit",
        make_response(text=(FIXTURES / "measurements.html").read_text()),
    )
    history = measurements.weight_history(client, datetime.date(2026, 1, 1), TODAY)
    assert len(history) == 3
    assert len(client.session.calls) == 2


def test_set_weight_treats_a_lapsed_website_session_as_an_auth_failure(
    client, make_response, lapsed_session
):
    route_weight_put(client, make_response)
    client.session.route("PUT", "api/user-measurements/measurements", lapsed_session)
    with pytest.raises(RuntimeError, match="session has expired") as excinfo:
        measurements.set_weight(client, TODAY, 80, "kg")
    assert mfp_client.is_auth_error(excinfo.value)
