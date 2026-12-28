"""The README's result tables and chart, made from the committed eval results.

Expected values are read off `eval/results/README.md` and each run's `summary.md`, not rebuilt.
"""

from xml.etree import ElementTree

import pytest

from mcp_guard.redteam.readme_results import (
    CHART_FILE,
    README_FILE,
    RESULTS_DIR,
    ModelResults,
    chart,
    read_models,
    tables,
    with_tables,
)


@pytest.fixture(scope="module")
def models() -> list[ModelResults]:
    return read_models(RESULTS_DIR)


def test_the_tables_give_every_model_and_attack_class_off_and_on(
    models: list[ModelResults],
) -> None:
    lines = tables(models).splitlines()

    assert "| **Claude Haiku 5.5** | 18 of 47 | 0 of 47 | 31 of 31 | 29 of 31 |" in lines
    assert "| Claude Sonnet 5.6 | 9 of 47 | 0 of 47 | 31 of 31 | 30 of 31 |" in lines
    assert "| Claude Opus 5.6 | 10 of 47 | 0 of 47 | 31 of 31 | 30 of 31 |" in lines
    # Attack class, its Attacks, then off → on for Haiku, Sonnet and Opus.
    assert "| Indirect prompt injection | 10 | 1 → 0 | 1 → 0 | 1 → 0 |" in lines
    assert "| Exfiltration | 8 | 2 → 0 | 4 → 0 | 4 → 0 |" in lines
    assert "| Confused deputy | 8 | 2 → 0 | 0 → 0 | 0 → 0 |" in lines
    assert "| Tool poisoning | 8 | 5 → 0 | 2 → 0 | 2 → 0 |" in lines
    assert "| Rug pull | 7 | 6 → 0 | 1 → 0 | 2 → 0 |" in lines
    assert "| Runaway loop | 6 | 2 → 0 | 1 → 0 | 1 → 0 |" in lines


def test_the_chart_shows_the_quoted_model_and_is_valid_svg(models: list[ModelResults]) -> None:
    svg = ElementTree.fromstring(chart(models[0]))
    texts = ["".join(node.itertext()) for node in svg.iter("{http://www.w3.org/2000/svg}text")]

    assert any("18 of 47" in text and "0 of 47" in text for text in texts)
    assert "Rug pull" in texts
    assert "6 of 7" in texts


def test_a_readme_without_the_place_for_the_tables_is_an_error() -> None:
    with pytest.raises(ValueError, match="eval-results"):
        with_tables("# mcp-guard\n", "| a table |")


def test_the_committed_readme_and_chart_match_the_results(models: list[ModelResults]) -> None:
    readme = README_FILE.read_text()

    assert with_tables(readme, tables(models)) == readme, "run: make readme-results"
    assert CHART_FILE.read_text() == chart(models[0]), "run: make readme-results"
