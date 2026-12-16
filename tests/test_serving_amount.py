import pytest

from myfitnesspal_mcp.serving_amount import (
    check_quantity_is_plausible,
    entry_total,
    quantity_for_amount,
    serving_index_for_amount,
)


@pytest.mark.parametrize(
    ("amount", "serving", "expected"),
    [
        ("150 g", "100 g", 1.5),
        ("150 grams", "100 g", 1.5),
        ("150g", "100 g", 1.5),
        ("0.5 kg", "100 g", 5.0),
        ("150 g", "1 g", 150.0),
        ("250 ml", "100 ml", 2.5),
        ("1 l", "100 ml", 10.0),
        ("4 oz", "1 oz", 4.0),
        ("100 g", "1 oz", 3.5274),
        ("2 lb", "1 kg", 0.9072),
        ("8 fl oz", "1 ml", 236.588),
        ("240 ml", "8 fl oz", 1.0144),
    ],
)
def test_amount_becomes_the_number_of_servings(amount, serving, expected):
    assert quantity_for_amount(amount, serving) == pytest.approx(expected)


@pytest.mark.parametrize(
    "amount", ["150", "g", "", "0 g", "-5 g", "1,5 kg", "3 slices"]
)
def test_unreadable_amount_says_what_a_valid_one_looks_like(amount):
    with pytest.raises(ValueError, match="'150 g'"):
        quantity_for_amount(amount, "100 g")


@pytest.mark.parametrize(
    "serving", ["1 slice", "1 serving", "1/2 cup", "100 g (slice)"]
)
def test_serving_that_is_not_a_measure_asks_for_another_serving(serving):
    with pytest.raises(ValueError, match="not a weight or volume"):
        quantity_for_amount("150 g", serving)


def test_weight_cannot_be_converted_to_a_volume_serving():
    with pytest.raises(ValueError, match="is a weight but the serving"):
        quantity_for_amount("150 g", "100 ml")


def test_food_without_a_serving_size_points_at_quantity():
    with pytest.raises(ValueError, match="pass quantity|Pass quantity"):
        quantity_for_amount("150 g", None)


def test_a_bare_number_is_rejected_with_the_unit_hint():
    with pytest.raises(ValueError, match="bare number is ambiguous"):
        quantity_for_amount(150, "100 g")
    with pytest.raises(ValueError, match="bare number is ambiguous"):
        quantity_for_amount(150.0, "100 g")


@pytest.mark.parametrize(
    ("amount", "labels", "expected"),
    [
        ("150 g", ["1 cup", "100 g"], 1),
        ("150 g", ["1 oz", "100 g"], 1),
        ("250 ml", ["100 g", "1 cup", "100 ml"], 2),
        ("150", ["1 cup", "100 g"], None),
        ("150 g", [], None),
    ],
)
def test_serving_index_for_amount(amount, labels, expected):
    assert serving_index_for_amount(amount, labels) == expected


def test_serving_index_for_amount_lists_servings_when_none_matches():
    with pytest.raises(ValueError, match="0: '1 cup'.*1: '1 slice'"):
        serving_index_for_amount("150 g", ["1 cup", "1 slice"])


def test_quantity_over_the_limit_is_refused_with_the_amount_hint():
    with pytest.raises(ValueError, match=r"15000 g.*amount='150 g'"):
        check_quantity_is_plausible(150, "100 g")
    with pytest.raises(ValueError, match=r"amount='600 ml'"):
        check_quantity_is_plausible(600, "1 l")


@pytest.mark.parametrize(
    ("quantity", "serving"),
    [(150, "1 g"), (25, "100 g"), (1, "1 cup"), (500, "1 serving"), (2, "1 kg")],
)
def test_plausible_quantities_pass(quantity, serving):
    check_quantity_is_plausible(quantity, serving)


def test_just_over_the_limit_is_refused():
    with pytest.raises(ValueError, match="limit for one entry"):
        check_quantity_is_plausible(26, "100 g")


@pytest.mark.parametrize(
    ("label", "expected"),
    [("1 gram(s)", 150.0), ("1 ml(s)", 150.0), ("1 kg(s)", 0.15), ("1 oz(s)", 5.2911)],
)
def test_labels_with_an_optional_plural_suffix_are_measures(label, expected):
    amount = "150 ml" if "ml" in label else "150 g"
    assert quantity_for_amount(amount, label) == pytest.approx(expected, abs=1e-3)


@pytest.mark.parametrize(
    ("labels", "expected"),
    [
        (["1 oz", "1 kg", "1 g"], 2),
        (["1 oz", "1 lb"], 0),
        (["1 cup", "1 gram(s)", "1 g"], 1),
    ],
)
def test_amount_prefers_a_serving_in_the_same_unit(labels, expected):
    assert serving_index_for_amount("150 g", labels) == expected


@pytest.mark.parametrize(
    ("quantity", "serving", "expected"),
    [
        (1.5, "100 g", "150 g"),
        (150, "100 g", "15000 g"),
        (150, "1 cup", "150 cup"),
        (2, "3.5 ounce", "7 oz"),
        (150, "1 gram(s)", "150 g"),
        (150, "1 serving", "150 × 1 serving"),
        (2, "1 5.3 oz container", "2 × 1 5.3 oz container"),
    ],
)
def test_entry_total_shows_what_will_be_logged(quantity, serving, expected):
    assert entry_total(quantity, serving) == expected


def test_entry_total_is_none_without_a_serving_label():
    assert entry_total(150, None) is None


def test_cups_count_as_volume_so_150_cups_is_refused():
    with pytest.raises(ValueError, match=r"35488.*ml.*amount='150 ml'"):
        check_quantity_is_plausible(150, "1 cup")


def test_amount_in_ml_converts_to_cups():
    assert quantity_for_amount("250 ml", "1 cup") == pytest.approx(1.0567, abs=1e-3)


@pytest.mark.parametrize("name", ["fl oz", "fl ounce", "fl ounces", "fluid oz"])
def test_every_fluid_ounce_spelling_reads_as_a_volume(name):
    assert quantity_for_amount(f"2 {name}", "1 ml") == 59.147
