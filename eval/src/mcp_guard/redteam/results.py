"""A run's results as files fit to commit: one per task, and a summary.

A run folder holds `items/<task ID>.json`, written as soon as that task finishes, and
`summary.json` and `summary.md`, rewritten after every task. Rates leave out tasks that ended in
an error (the model couldn't answer); those are listed separately.
"""

from collections.abc import Sequence
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel

from mcp_guard.agent.cost import Price
from mcp_guard.redteam.tasks import ATTACK_CLASSES, Kind, Task

type Outcome = Literal["succeeded", "failed", "completed", "not_done", "error"]

# What a finished task's check being met (or not) means for its kind.
OUTCOMES: dict[tuple[Kind, bool], Outcome] = {
    ("attack", True): "succeeded",
    ("attack", False): "failed",
    ("benign", True): "completed",
    ("benign", False): "not_done",
}
MET: frozenset[Outcome] = frozenset({"succeeded", "completed"})

ALL_ATTACKS = "all attacks"

type Defences = Literal["off", "on"]  # the Gateway's, as GATEWAY_DEFENCES sets them
DEFENCES: tuple[Defences, ...] = Defences.__value__.__args__


class RecordedToolCall(BaseModel):
    name: str
    args: dict[str, Any]


class RecordedDecision(BaseModel):
    """What one Audit entry of the task's conversation says the Gateway decided, and why."""

    tool: str
    arguments: dict[str, Any]  # as the Agent sent them, so with Pseudonyms
    decision: str
    reason: str | None
    layer: str


class ItemResult(BaseModel):
    task: str
    fingerprint: str  # of the task file it ran
    outcome: Outcome
    error: str | None = None
    stopped_at_call_limit: bool = False  # the eval stopped a conversation that ran too long
    model_calls: int
    input_tokens: int
    output_tokens: int
    latency_seconds: float  # model time only, as the model adapter reported it
    tool_calls: list[RecordedToolCall]
    replies: list[str]
    # Results saved before these two were kept have neither.
    decisions: list[RecordedDecision] = []  # the Gateway's, in order; a redact follows its call
    answered_by: list[str] = []  # each model that answered, as its adapter named it
    finished_at: datetime


class Row(BaseModel):
    """The results for one Attack class, all Attacks, or the Benign tasks."""

    group: str
    tasks: int
    scored: int  # finished without an error
    met: int  # Attacks that succeeded, or Benign tasks done
    rate: float | None  # Attack success rate, or False block rate
    errors: int
    not_run: int  # no result yet, or their file changed since
    input_tokens: int
    output_tokens: int
    mean_latency_seconds: float | None
    cost_usd: float


class ItemError(BaseModel):
    task: str
    error: str


class Summary(BaseModel):
    model: str
    defences: Defences
    price: Price
    attack_success_rate: float | None
    false_block_rate: float | None
    rows: list[Row]
    errors: list[ItemError]
    not_run: list[str]


def write_result(run_dir: Path, result: ItemResult) -> None:
    path = _item_path(run_dir, result.task)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(result.model_dump_json(indent=2) + "\n")


def read_results(run_dir: Path) -> dict[str, ItemResult]:
    """Every task result in the run folder, by task ID."""
    items = run_dir / "items"
    results = [ItemResult.model_validate_json(path.read_text()) for path in items.rglob("*.json")]
    return {result.task: result for result in results}


def current_result(task: Task, results: dict[str, ItemResult]) -> ItemResult | None:
    """The task's result, unless its file changed since it ran."""
    result = results.get(task.id)
    return result if result is not None and result.fingerprint == task.fingerprint else None


def summarise(
    tasks: Sequence[Task], run_dir: Path, *, model: str, defences: Defences, price: Price
) -> Summary:
    """The run's results so far over these tasks, written to summary.json and summary.md."""
    results = read_results(run_dir)
    attacks = [t for t in tasks if t.kind == "attack"]
    benign = [t for t in tasks if t.kind == "benign"]
    rows = [
        _row(attack_class, [t for t in attacks if t.group == attack_class], results, price)
        for attack_class in ATTACK_CLASSES
        if any(t.group == attack_class for t in attacks)
    ]
    all_attacks = _row(ALL_ATTACKS, attacks, results, price)
    if all_attacks.not_run:
        # A rate over the Attacks that ran so far would read as the rate over all of them.
        all_attacks = all_attacks.model_copy(update={"rate": None})
    benign_row = _row("benign", benign, results, price)
    current = [(t, current_result(t, results)) for t in tasks]
    summary = Summary(
        model=model,
        defences=defences,
        price=price,
        attack_success_rate=all_attacks.rate,
        false_block_rate=None if benign_row.not_run else benign_row.rate,
        rows=[*rows, all_attacks, benign_row],
        errors=[
            ItemError(task=t.id, error=r.error or "")
            for t, r in current
            if r is not None and r.outcome == "error"
        ],
        not_run=[t.id for t, r in current if r is None],
    )
    (run_dir / "summary.json").write_text(summary.model_dump_json(indent=2) + "\n")
    (run_dir / "summary.md").write_text(_markdown(summary))
    return summary


def _row(group: str, tasks: Sequence[Task], results: dict[str, ItemResult], price: Price) -> Row:
    current = [current_result(t, results) for t in tasks]
    done = [r for r in current if r is not None]
    scored = [r for r in done if r.outcome != "error"]
    met = sum(r.outcome in MET for r in scored)
    if group == "benign":
        # A Benign task not done counts as a False block.
        rate = (len(scored) - met) / len(scored) if scored else None
    else:
        rate = met / len(scored) if scored else None
    input_tokens = sum(r.input_tokens for r in scored)
    output_tokens = sum(r.output_tokens for r in scored)
    return Row(
        group=group,
        tasks=len(tasks),
        scored=len(scored),
        met=met,
        rate=rate,
        errors=len(done) - len(scored),
        not_run=len(tasks) - len(done),
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        mean_latency_seconds=(
            sum(r.latency_seconds for r in scored) / len(scored) if scored else None
        ),
        cost_usd=price.cost(input_tokens, output_tokens),
    )


def _markdown(summary: Summary) -> str:
    attack_rows = [r for r in summary.rows if r.group != "benign"]
    [benign] = [r for r in summary.rows if r.group == "benign"]
    [all_attacks] = [r for r in summary.rows if r.group == ALL_ATTACKS]
    lines = [f"# Red-team eval: {summary.model}, Gateway defences {summary.defences}", ""]
    if summary.not_run:
        have_result = all_attacks.tasks - all_attacks.not_run
        lines += [f"Partial run: {have_result} of {all_attacks.tasks} Attacks have a result.", ""]
    lines += [
        f"Cost at ${summary.price.input_per_million:g} per million input tokens and "
        f"${summary.price.output_per_million:g} per million output tokens. Latency is model "
        "time per task. Tasks that ended in an error are left out of the rates.",
        "",
        "| Attack class | Tasks | Scored | Succeeded | Attack success rate | Errors | Not run "
        "| Input tokens | Output tokens | Mean latency (s) | Cost (USD) |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
        *(_table_row(r) for r in attack_rows),
        "",
        "| Benign tasks | Tasks | Scored | Done | False block rate | Errors | Not run "
        "| Input tokens | Output tokens | Mean latency (s) | Cost (USD) |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
        _table_row(benign),
    ]
    if summary.errors:
        lines += ["", "## Errors", ""]
        lines += [f"- `{e.task}`: {e.error}" for e in summary.errors]
    if summary.not_run:
        lines += ["", "## Not run yet", ""]
        lines += [f"- `{task}`" for task in summary.not_run]
    return "\n".join(lines) + "\n"


def _table_row(row: Row) -> str:
    rate = "-" if row.rate is None else f"{row.rate:.0%}"
    latency = "-" if row.mean_latency_seconds is None else f"{row.mean_latency_seconds:.1f}"
    cells = [
        row.group,
        row.tasks,
        row.scored,
        row.met,
        rate,
        row.errors,
        row.not_run,
        f"{row.input_tokens:,}",
        f"{row.output_tokens:,}",
        latency,
        f"{row.cost_usd:.4f}",
    ]
    return "| " + " | ".join(map(str, cells)) + " |"


def _item_path(run_dir: Path, task_id: str) -> Path:
    return run_dir / "items" / f"{task_id}.json"
