import pytest

from app.coach.catalog import Rule, load_catalog

IDS = ["v_b", "p_b", "short_i", "th", "z", "schwa", "final_consonant", "ed_ending", "epenthesis",
       "h", "sh_ch", "j_dz", "omitted_syllable", "initial_consonant"]


def test_catalog_loads_the_fourteen_categories_with_english_default_and_spanish():
    catalog = load_catalog()
    assert list(catalog.categories) == IDS
    for category in catalog.categories.values():
        assert category.name and category.explanation and category.example
    assert catalog.names(["th", "short_i"]) == ["/θ/ and /ð/", "short i /ɪ/"]
    assert load_catalog(locale="es").names(["th", "short_i"]) == ["/θ/ y /ð/", "i corta /ɪ/"]


def test_rules_parse_scalars_and_lists():
    categories = load_catalog().categories
    assert categories["v_b"].rules[0] == Rule(("v",), ("b", "β"))
    assert categories["final_consonant"].rules[0] == Rule("consonant", (), "final")
    assert categories["short_i"].rules[0].isolated_vowel is True
    assert categories["ed_ending"].kind == "ed_ending"
    assert categories["ed_ending"].rules == ()


def test_only_initial_consonant_is_only_in_corrections():
    categories = load_catalog().categories
    assert [c.id for c in categories.values() if c.only_in_corrections] == ["initial_consonant"]
    assert categories["initial_consonant"].rules == (Rule("consonant", (), "initial"),)


GOOD = "categories:\n  - id: a\n    name: n\n    explanation: e\n    example: x\n"


@pytest.mark.parametrize("content", [
    "categories: [unclosed",
    "other: 1\n",
    "categories:\n  - name: n\n    explanation: e\n    example: x\n",
    GOOD + GOOD.split("\n", 1)[1],
    GOOD + "    kind: nope\n",
    GOOD + "    rules:\n      - {expected: v}\n",
    GOOD + "    only_in_corrections: sí\n",
])
def test_broken_catalog_is_a_spanish_value_error(tmp_path, content):
    path = tmp_path / "catalog.yaml"
    path.write_text(content, encoding="utf-8")
    with pytest.raises(ValueError, match="catalog.yaml"):
        load_catalog(path)
