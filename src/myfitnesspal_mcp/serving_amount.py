import re

_MEASURE = re.compile(r"(\d+(?:\.\d+)?|\.\d+)\s*([a-z]+)(?:\(s\))?")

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
)
_UNITS = {
    name: (dimension, factor, names[0])
    for names, dimension, factor in _UNIT_FAMILIES
    for name in names
}
_HOW_TO_RECOVER = "Pass quantity (the number of servings) instead."
MAX_ENTRY_BASE_AMOUNT = 2500.0
_BASE_UNIT = {"weight": "g", "volume": "ml"}


def _parse(text: str) -> tuple[str, float, str] | None:
    match = _MEASURE.fullmatch(text.strip().lower())
    unit = _UNITS.get(match.group(2)) if match else None
    if unit is None:
        return None
    dimension, factor, canonical = unit
    base_amount = float(match.group(1)) * factor
    return (dimension, base_amount, canonical) if base_amount > 0 else None


def _measure(text: str) -> tuple[str, float] | None:
    parsed = _parse(text)
    return parsed[:2] if parsed else None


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
    match = _MEASURE.fullmatch(serving_label.strip().lower())
    unit = _UNITS.get(match.group(2)) if match else None
    if unit is None:
        return f"{quantity:g} × {serving_label}"
    return f"{quantity * float(match.group(1)):g} {unit[2]}"


def check_quantity_is_plausible(quantity: float, serving_label: str | None) -> None:
    measured = _measure(serving_label) if serving_label else None
    if measured is None:
        return
    dimension, per_serving = measured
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


def quantity_for_amount(amount: str | float, serving_label: str | None) -> float:
    amount = _as_text(amount)
    wanted = _measure(amount)
    if wanted is None:
        raise ValueError(
            f"could not read amount {amount!r}: it needs a positive number and a "
            "unit, like '150 g', '250 ml' or '4 oz' (a bare number is ambiguous). "
            + _HOW_TO_RECOVER
        )
    if serving_label is None:
        raise ValueError(
            f"amount {amount!r} needs a serving size to divide by, and this food "
            "has none on record. " + _HOW_TO_RECOVER
        )
    per_serving = _measure(serving_label)
    if per_serving is None:
        raise ValueError(
            f"amount {amount!r} cannot be converted: the serving is "
            f"{serving_label!r}, which is not a weight or volume. Pick a serving "
            "measured in g, oz or ml, or pass quantity (the number of servings)."
        )
    if wanted[0] != per_serving[0]:
        raise ValueError(
            f"amount {amount!r} is a {wanted[0]} but the serving "
            f"{serving_label!r} is a {per_serving[0]}. Pick a serving measured in "
            f"the same kind of unit, or pass quantity (the number of servings)."
        )
    return round(wanted[1] / per_serving[1], 4)
