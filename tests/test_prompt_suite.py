"""Intégrité de la suite de prompts utilisée pour les comparaisons."""
import json
from pathlib import Path

from legocad.brief import Brief


SUITE = Path(__file__).with_name("prompts.jsonl")
CATEGORIES = {
    "house", "castle", "rocket", "spaceship", "car", "tree", "robot",
    "animal", "diorama", "brick", "unknown",
}


def load_prompts():
    return [json.loads(line) for line in SUITE.read_text().splitlines() if line.strip()]


def test_prompt_suite_integrity():
    rows = load_prompts()
    assert len(rows) == 37
    assert len({row["id"] for row in rows}) == len(rows)
    for row in rows:
        assert row["prompt"].strip()
        assert row["expect"]["category"] in CATEGORIES
        assert row["features"]
        expected = row["expect"]
        assert all(code.isdigit() for code in expected.get("colors", []))
        for key in ("max_width", "max_height", "max_depth", "min_pieces", "max_pieces"):
            if key in expected:
                assert isinstance(expected[key], int) and expected[key] > 0
        if "symmetry" in expected:
            assert isinstance(expected["symmetry"], bool)


def test_prompt_suite_correspond_au_parsing_brief():
    """37/37 prompts et 116/116 attentes respectés par ``Brief.from_prompt``."""
    rows = load_prompts()
    assert len(rows) == 37
    checks = 0
    for row in rows:
        brief = Brief.from_prompt(row["prompt"])
        expected = row["expect"]
        actual = {
            "category": brief.category,
            "colors": list(brief.colors),
            "max_width": brief.max_width,
            "max_height": brief.max_height,
            "max_depth": brief.max_depth,
            "min_pieces": brief.min_pieces,
            "max_pieces": brief.max_pieces,
            "symmetry": brief.symmetry,
        }
        for key, value in expected.items():
            assert actual[key] == value, f"{row['id']} : {key}={actual[key]!r} != {value!r}"
            checks += 1
        # Aucune contrainte objective parasite hors des attentes déclarées.
        for key, value in actual.items():
            if key in expected:
                continue
            if key == "colors":
                assert value == [], f"{row['id']} : couleurs inattendues {value}"
            else:
                assert value is None, f"{row['id']} : {key} inattendu = {value!r}"
    assert checks == 116
