import json
from datetime import date

from lxml import html as lh

from .diary_tables import parse_number
from .mfp_client import fetch_profile, is_auth_error
from .mfp_web import get_document, require_status, site_json_headers, site_url
from .serving_amount import convert_weight, weight_unit

# The measurements route only accepts kg and lbs.
SENT_WEIGHT_UNIT = {"g": "kg", "kg": "kg", "oz": "lbs", "lb": "lbs"}
ACCOUNT_WEIGHT_UNIT = {"kilograms": "kg", "pounds": "lbs", "stones": "lbs"}


def account_weight_unit(client) -> str:
    """Raises when the profile can't be read (it 500s for some accounts),
    because guessing wrong would save 80 kg as 36.3 kg."""
    try:
        profile = fetch_profile(client, ("unit_preferences",))
        return ACCOUNT_WEIGHT_UNIT[profile["unit_preferences"]["weight"]]
    except Exception as exc:
        if is_auth_error(exc):
            raise
        raise ValueError(
            "couldn't read the account's weight unit, so nothing was logged; "
            "pass unit (g, kg, oz or lb)"
        ) from exc


def weight_to_send(client, value: float, unit: str | None) -> tuple[float, str]:
    if unit is None:
        return value, account_weight_unit(client)
    canonical = weight_unit(unit)
    if canonical is None:
        raise ValueError(f"unit must be g, kg, oz or lb, not {unit!r}")
    sent_unit = SENT_WEIGHT_UNIT[canonical]
    return convert_weight(value, canonical, sent_unit), sent_unit


def set_weight(client, day: date, value: float, unit: str | None = None) -> dict:
    """Uses the website's route because the v2 API ignores `unit` and saves
    everything as pounds."""
    sent_value, sent_unit = weight_to_send(client, value, unit)
    item = {
        "type": "Weight",
        "date": day.isoformat(),
        "value": sent_value,
        "unit": sent_unit,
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
