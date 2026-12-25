import math
import re

_MEASURE = re.compile(r"(\d+(?:\.\d+)?|\.\d+)\s*([a-z]+(?: [a-z]+)?)(?:\(s\))?")

_UNIT_FAMILIES = (
    (("g", "gram", "grams"), "weight", 1.0),
    (("kg", "kilogram", "kilograms"), "weight", 1000.0),
    (("oz", "ounce", "ounces"), "weight", 28.3495),
    (("lb", "lbs", "pound", "pounds"), "weight", 453.592),
    (("ml", "milliliter", "milliliters", "millilitre", "millilitres"), "volume", 1.0),
    (("l", "liter", "liters", "litre", "litres"), "volume", 1000.0),
    (("cup", "cups"), "volume", 236.588),
    (("tbsp", "tbsps", "tablespoon", "tablespoons"), "volume", 14.7868),
    (("tsp", "tsps", "teaspoon", "teaspoons"), "volume", 4.92892),
    (
        (
            "fl oz",
            "floz",
            "fl ounce",
            "fl ounces",
            "fluid oz",
            "fluid ounce",
            "fluid ounces",
        ),
        "volume",
        29.5735,
    ),
)
_UNITS = {
    name: (dimension, factor, names[0])
    for names, dimension, factor in _UNIT_FAMILIES
    for name in names
}
_HOW_TO_RECOVER = (
    "Pass quantity (the number of servings, e.g. 5 slices), never the number of grams."
)


# A single entry over 2.5 kg or 2.5 L is almost always a model passing grams as
# quantity (#67).
MAX_ENTRY_BASE_AMOUNT = 2500.0
_BASE_UNIT = {"weight": "g", "volume": "ml"}


def measure(text: str) -> tuple[float, str] | None:
    match = _MEASURE.fullmatch(text.strip().lower())
    unit = _UNITS.get(match.group(2)) if match else None
    if unit is None or float(match.group(1)) <= 0:
        return None
    return float(match.group(1)), unit[2]


def _parse(text: str) -> tuple[str, float, str] | None:
    measured = measure(text)
    if measured is None:
        return None
    value, canonical = measured
    dimension, factor, _ = _UNITS[canonical]
    return dimension, value * factor, canonical


def _as_text(amount: str | float) -> str:
    return amount if isinstance(amount, str) else f"{amount:g}"


def serving_index_for_amount(amount: str | float, labels: list[str]) -> int | None:
    wanted = _parse(_as_text(amount))
    if wanted is None or not labels:
        return None
    parsed_labels = [_parse(label) for label in labels]
    for same_unit in (True, False):
        for index, parsed in enumerate(parsed_labels):
            if parsed is None or parsed[0] != wanted[0]:
                continue
            if not same_unit or parsed[2] == wanted[2]:
                return index
    listed = ", ".join(f"{index}: {label!r}" for index, label in enumerate(labels))
    raise ValueError(
        f"amount {_as_text(amount)!r} is a {wanted[0]} but none of this food's "
        f"servings is measured in {wanted[0]} units ({listed}). " + _HOW_TO_RECOVER
    )


def entry_total(quantity: float, serving_label: str | None) -> str | None:
    if serving_label is None:
        return None
    parsed = _parse(serving_label)
    if parsed is None:
        return f"{quantity:g} × {serving_label}"
    _, base_amount, canonical = parsed
    per_serving = base_amount / _UNITS[canonical][1]
    return f"{quantity * per_serving:g} {canonical}"


def check_quantity_is_plausible(quantity: float, serving_label: str | None) -> None:
    measured = _parse(serving_label) if serving_label else None
    if measured is None:
        return
    dimension, per_serving, _ = measured
    total = quantity * per_serving
    if total <= MAX_ENTRY_BASE_AMOUNT:
        return
    unit = _BASE_UNIT[dimension]
    raise ValueError(
        f"quantity {quantity:g} of {serving_label!r} is {total:g} {unit}, over "
        f"the {MAX_ENTRY_BASE_AMOUNT:g} {unit} limit for one entry. quantity is "
        f"the number of servings, not {unit}: if you meant {quantity:g} {unit}, "
        f"pass amount={f'{quantity:g} {unit}'!r} instead of quantity."
    )


def check_quantity_or_amount(
    quantity: float | None, amount: str | float | None = None
) -> None:
    if quantity is not None and not (math.isfinite(quantity) and quantity > 0):
        raise ValueError(f"quantity must be above 0, not {quantity:g}")
    if amount is None:
        return
    if quantity is not None:
        raise ValueError("pass quantity or amount, not both")
    if _parse(_as_text(amount)) is None:
        raise ValueError(_unreadable_amount(amount))


def _unreadable_amount(amount: str | float) -> str:
    return (
        f"could not read amount {_as_text(amount)!r}: it needs a positive number "
        "and a unit, like '150 g', '250 ml' or '4 oz' (a bare number is "
        "ambiguous). " + _HOW_TO_RECOVER
    )


def weight_unit(unit: str) -> str | None:
    known = _UNITS.get(unit.strip().lower())
    return known[2] if known is not None and known[0] == "weight" else None


def convert_weight(value: float, unit: str, target: str) -> float:
    return round(value * _UNITS[unit][1] / _UNITS[target][1], 4)


def converts_to_servings(amount: str | float, serving_label: str | None) -> bool:
    wanted = _parse(_as_text(amount))
    per_serving = _parse(serving_label) if serving_label else None
    return bool(wanted and per_serving and wanted[0] == per_serving[0])


def quantity_for_amount(amount: str | float, serving_label: str | None) -> float:
    amount = _as_text(amount)
    wanted = _parse(amount)
    if wanted is None:
        raise ValueError(_unreadable_amount(amount))
    if serving_label is None:
        raise ValueError(
            f"amount {amount!r} needs a serving size to divide by, and this food "
            "has none on record. " + _HOW_TO_RECOVER
        )
    per_serving = _parse(serving_label)
    if per_serving is None:
        raise ValueError(
            f"amount {amount!r} cannot be converted: the serving is "
            f"{serving_label!r}, which is not a weight or volume. Pick a serving "
            "measured in g, oz or ml, or: " + _HOW_TO_RECOVER
        )
    if wanted[0] != per_serving[0]:
        raise ValueError(
            f"amount {amount!r} is a {wanted[0]} but the serving "
            f"{serving_label!r} is a {per_serving[0]}. Pick a serving measured in "
            "the same kind of unit, or: " + _HOW_TO_RECOVER
        )
    quantity = round(wanted[1] / per_serving[1], 4)
    if quantity == 0:
        raise ValueError(
            f"amount {amount!r} is too small to log as part of a {serving_label!r} "
            "serving. Pick a smaller serving, or: " + _HOW_TO_RECOVER
        )
    return quantity
