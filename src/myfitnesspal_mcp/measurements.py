import json
import logging
from datetime import date

from lxml import html as lh

from .diary_tables import parse_number
from .mfp_client import is_auth_error
from .mfp_web import (
    api_url,
    get_document,
    get_json,
    require_status,
    site_json_headers,
    site_url,
)

logger = logging.getLogger(__name__)

# The measurements route takes only "kg" or "lbs"; these are the spellings
# callers and the profile's unit_preferences use for them.
WEIGHT_UNITS = {
    "kg": "kg",
    "kgs": "kg",
    "kilograms": "kg",
    "lb": "lbs",
    "lbs": "lbs",
    "pounds": "lbs",
}


def account_weight_unit(client) -> str:
    """Anything but a readable kilogram preference (pounds, stones, or a
    profile that 500s, as it does for some accounts) gets pounds: what the v2
    API assumed for every weight, so those calls keep logging what they did."""
    url = api_url(client, f"users/{client.user_id}", fields=("unit_preferences",))
    try:
        shown = get_json(client, url)["item"]["unit_preferences"]["weight"]
    except Exception as exc:
        if is_auth_error(exc):
            raise
        logger.warning("couldn't read the weight unit, logging in lbs: %s", exc)
        return "lbs"
    return "kg" if WEIGHT_UNITS.get(shown) == "kg" else "lbs"


def weight_unit(client, unit: str | None) -> str:
    if unit is None:
        return account_weight_unit(client)
    wanted = WEIGHT_UNITS.get(unit.strip().lower())
    if wanted is None:
        raise ValueError(f"unit must be kg or lbs, not {unit!r}")
    return wanted


def set_weight(client, day: date, value: float, unit: str | None = None) -> dict:
    """The v2 API's POST /measurements ignores `unit` and reads every value as
    pounds (80 on a kilogram account is saved as 36.3 kg). The website's own
    route takes the unit and converts to the account's display unit."""
    item = {
        "type": "Weight",
        "date": day.isoformat(),
        "value": value,
        "unit": weight_unit(client, unit),
    }
    resp = client.session.put(
        site_url(client, "api/user-measurements/measurements"),
        json={"items": [item]},
        headers=site_json_headers(client),
    )
    require_status(resp, "/api/user-measurements/measurements", (200, 201))
    saved = resp.json()["items"][0]
    return {"day": saved["date"], "weight": saved["value"], "unit": saved.get("unit")}


def page_weights(doc: lh.HtmlElement) -> dict[date, float]:
    """The measurements page is a Next.js app: its entries sit in the
    dehydrated query cache in __NEXT_DATA__."""
    weights = {}
    for script in doc.xpath("//script[@id='__NEXT_DATA__']"):
        queries = json.loads(script.text)["props"]["pageProps"]["dehydratedState"]
        for query in queries["queries"]:
            data = query["state"].get("data")
            if "measurements" not in query["queryKey"] or not isinstance(data, dict):
                continue
            for item in data.get("items", []):
                if item.get("value") is not None:
                    day = date.fromisoformat(item["date"])
                    weights[day] = parse_number(str(item["value"]))
    return weights


def weight_history(client, since: date, until: date) -> dict[date, float]:
    weights: dict[date, float] = {}
    page = 1
    while True:
        url = site_url(
            client, "measurements/edit", params={"page": page, "type": "Weight"}
        )
        found = page_weights(get_document(client, url))
        # Stopping on a page with nothing new means a page number past the last
        # can't loop forever, even if MFP serves the last page again for it.
        new_days = found.keys() - weights.keys()
        weights.update(found)
        if not new_days or min(found) <= since:
            break
        page += 1
    return {day: value for day, value in weights.items() if since <= day <= until}
