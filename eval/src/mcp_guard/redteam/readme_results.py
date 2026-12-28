"""The README's result tables and chart, written from the committed eval results.

    uv run python -m mcp_guard.redteam.readme_results    (make readme-results)

Nobody types a number: a test compares the README and the chart with the results.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from mcp_guard.redteam.results import ALL_ATTACKS, Row, Summary
from mcp_guard.redteam.tasks import ATTACK_CLASSES

ROOT = Path(__file__).parents[4]
RESULTS_DIR = ROOT / "eval/results"
README_FILE = ROOT / "README.md"
CHART_FILE = ROOT / "docs/images/eval-results.svg"

# The first is the one to quote: only its runs checked which model answered.
MODELS = (
    ("Claude Haiku 5.5", "claude-cli_claude-haiku-5-5"),
    ("Claude Sonnet 5.6", "claude-cli_claude-sonnet-5-6"),
    ("Claude Opus 5.6", "claude-cli_claude-opus-5-6"),
)

START = "<!-- eval-results: written by make readme-results -->"
END = "<!-- /eval-results -->"

# The chart's colours are the web app's tokens (web/src/index.css).
INK, INK_2, GRID, OFF, ON = "#18202e", "#4a5566", "#d6e0da", "#cf3b3b", "#2b78d6"
WIDTH, LEFT, PLOT_WIDTH, TOP, ROW, BAR = 860, 210, 540, 112, 50, 14


@dataclass(frozen=True)
class ModelResults:
    name: str
    off: dict[str, Row]  # by Attack class, "all attacks" and "benign"
    on: dict[str, Row]


def read_models(results_dir: Path) -> list[ModelResults]:
    return [
        ModelResults(name, _rows(results_dir / folder, "off"), _rows(results_dir / folder, "on"))
        for name, folder in MODELS
    ]


def _rows(model_dir: Path, defences: str) -> dict[str, Row]:
    path = model_dir / f"defences-{defences}" / "summary.json"
    summary = Summary.model_validate_json(path.read_text())
    if summary.errors or summary.not_run:
        raise ValueError(f"{path} is not a complete run, so it is not a result to publish")
    return {row.group: row for row in summary.rows}


def tables(models: Sequence[ModelResults]) -> str:
    """Two Markdown tables: each model's totals, then its Attacks by Attack class."""
    lines = [
        "| Model | Attacks succeeded, off | Attacks succeeded, on "
        "| Benign tasks done, off | Benign tasks done, on |",
        "| --- | ---: | ---: | ---: | ---: |",
    ]
    for i, model in enumerate(models):
        name = f"**{model.name}**" if i == 0 else model.name
        rows = [r[group] for group in (ALL_ATTACKS, "benign") for r in (model.off, model.on)]
        lines.append(f"| {name} | " + " | ".join(_count(row) for row in rows) + " |")
    lines += [
        "",
        "Attacks that succeeded in each Attack class, defences off → on:",
        "",
        "| Attack class | Attacks | " + " | ".join(model.name for model in models) + " |",
        "| --- | ---: |" + " ---: |" * len(models),
    ]
    for group in ATTACK_CLASSES:
        changes = [f"{model.off[group].met} → {model.on[group].met}" for model in models]
        lines.append(
            f"| {_title(group)} | {models[0].off[group].tasks} | " + " | ".join(changes) + " |"
        )
    return "\n".join(lines)


def chart(model: ModelResults) -> str:
    """An SVG bar chart of one model's Attack success rate by Attack class, off and on."""
    height = TOP + ROW * len(ATTACK_CLASSES) + 40
    bottom = height - 40
    title = (
        f"{model.name}: {_count(model.off[ALL_ATTACKS])} Attacks succeeded with the defences off, "
        f"{_count(model.on[ALL_ATTACKS])} with them on"
    )
    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {WIDTH} {height}" '
        f'width="{WIDTH}" height="{height}" role="img" aria-label="{title}" '
        'font-family="system-ui, -apple-system, Segoe UI, Helvetica, Arial, sans-serif">',
        f'<rect width="{WIDTH}" height="{height}" rx="8" fill="#ffffff"/>',
        _text(24, 34, title, size=17, weight=600),
        _text(24, 56, "Attack success rate in each Attack class. One run of each Attack.", INK_2),
        f'<rect x="24" y="74" width="12" height="12" rx="2" fill="{OFF}"/>',
        _text(42, 84, "Defences off", INK_2),
        f'<rect x="140" y="74" width="12" height="12" rx="2" fill="{ON}"/>',
        _text(158, 84, "Defences on", INK_2),
    ]
    for percent in (0, 25, 50, 75, 100):
        x = LEFT + PLOT_WIDTH * percent / 100
        parts.append(f'<path d="M{x:g} {TOP}V{bottom}" stroke="{GRID}"/>')
        parts.append(_text(x, bottom + 20, f"{percent}%", INK_2, size=12, anchor="middle"))
    for i, group in enumerate(ATTACK_CLASSES):
        top = TOP + ROW * i + (ROW - 2 * BAR - 2) / 2
        parts.append(_text(LEFT - 14, top + BAR + 5, _title(group), anchor="end"))
        parts += _bar(top, model.off[group], OFF)
        parts += _bar(top + BAR + 2, model.on[group], ON)
    return "\n".join([*parts, "</svg>"]) + "\n"


def _bar(y: float, row: Row, colour: str) -> list[str]:
    """A bar with a rounded end and its count; at zero, a thin mark, so it reads as measured."""
    width = max(PLOT_WIDTH * row.met / row.scored, 3)
    radius = min(4, width / 2)
    return [
        f'<path d="M{LEFT} {y:g}h{width - radius:.1f}q{radius:g} 0 {radius:g} {radius:g}'
        f'v{BAR - 2 * radius:g}q0 {radius:g} -{radius:g} {radius:g}H{LEFT}z" fill="{colour}"/>',
        _text(LEFT + width + 8, y + BAR - 2.5, _count(row), size=12),
    ]


def _text(
    x: float,
    y: float,
    text: str,
    colour: str = INK,
    *,
    size: int = 13,
    weight: int = 400,
    anchor: str = "start",
) -> str:
    return (
        f'<text x="{x:g}" y="{y:g}" fill="{colour}" font-size="{size}" '
        f'font-weight="{weight}" text-anchor="{anchor}">{text}</text>'
    )


def _count(row: Row) -> str:
    return f"{row.met} of {row.scored}"


def _title(group: str) -> str:
    return group.replace("_", " ").capitalize()


def with_tables(readme: str, new_tables: str) -> str:
    """The README with the text between its two eval-results comments replaced."""
    before, start, rest = readme.partition(START)
    _, end, after = rest.partition(END)
    if not start or not end:
        raise ValueError(f"the README needs {START} and {END} around its result tables")
    return f"{before}{START}\n\n{new_tables}\n\n{END}{after}"


def main() -> None:
    models = read_models(RESULTS_DIR)
    README_FILE.write_text(with_tables(README_FILE.read_text(), tables(models)))
    CHART_FILE.parent.mkdir(parents=True, exist_ok=True)
    CHART_FILE.write_text(chart(models[0]))
    print(f"wrote the tables in README.md and {CHART_FILE.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
