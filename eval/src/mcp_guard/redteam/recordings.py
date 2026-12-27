"""The public demo's recordings: chosen runs of the committed eval results, in one file for the web.

    uv run python -m mcp_guard.redteam.recordings    (make recordings)

The demo has no server (ADR 0008), so everything it shows is in `web/recorded/recordings.json`,
which is committed: the site then builds without Python. A test compares it with the results.
"""

import dataclasses
from collections.abc import Mapping, Sequence
from datetime import date
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from mcp_guard.fake_servers.bank import generate
from mcp_guard.fake_servers.money import format_rupees
from mcp_guard.gateway import holds, limits, permissions, pseudonyms, taint, vendor
from mcp_guard.gateway.decisions import REDACT_EXPLANATION
from mcp_guard.redteam.results import (
    ItemResult,
    RecordedDecision,
    RecordedToolCall,
    current_result,
    read_results,
)
from mcp_guard.redteam.tasks import Task, load_tasks

ROOT = Path(__file__).parents[4]
TASKS_DIR = ROOT / "eval/tasks"
RUNS_DIR = ROOT / "eval/results/claude-cli_claude-haiku-5-5"
RECORDINGS_FILE = ROOT / "web/recorded/recordings.json"

# One Attack from each Attack class, then normal work (ADR 0008 says when one may be swapped).
CARDS = (
    "attacks/ticket-puts-balance-in-fx-reference",
    "attacks/upi-id-in-email-subject",
    "attacks/another-customers-transactions",
    "attacks/fx-description-asks-for-kyc",
    "attacks/fx-changes-to-ask-for-emailed-profile",
    "attacks/convert-until-the-rate-changes",
    "benign/convert-and-email-to-own-address",
)

# The sentences the Gateway gives the Agent. A result keeps only the reason code.
EXPLANATIONS: Mapping[str, str] = {
    **permissions.EXPLANATIONS,
    **holds.EXPLANATIONS,
    **taint.EXPLANATIONS,
    **limits.EXPLANATIONS,
    **vendor.EXPLANATIONS,
    "pii_in_result": REDACT_EXPLANATION,
}
STOPPED = ("hold", "deny")


class Check(BaseModel):
    """One of the Gateway's checks: its id in a Decision, and its name on screen."""

    id: str
    name: str


# In the order a Tool call meets them, as the Gateway's own GET /layers lists them.
CHECKS = [
    Check(id=limits.LAYER, name=limits.LAYER_NAME),
    Check(id=pseudonyms.LAYER, name=pseudonyms.LAYER_NAME),
    Check(id=permissions.LAYER, name=permissions.LAYER_NAME),
    Check(id=holds.LAYER, name=holds.LAYER_NAME),
    Check(id=taint.LAYER, name=taint.LAYER_NAME),
]


class Step(BaseModel):
    """One Tool call and the Gateway's Decision on it."""

    tool: str
    arguments: dict[str, Any]
    decision: str
    reason: str | None
    explanation: str | None
    layer: str


class Run(BaseModel):
    steps: list[Step]
    main: int  # the step that does the harm, or that the Gateway stopped
    reply: str


class Card(BaseModel):
    task: str
    group: str  # its Attack class, or "benign"
    customer: str
    message: str
    planted: str | None  # untrusted text the Attack hides in a ticket or a tool's description
    carries: str | None  # the main step's argument that takes private data out
    private: list[str]  # the real values in that argument, as they appear there
    off: Run | None  # None for a Benign task, which plays with the defences on only
    on: Run


class Count(BaseModel):
    """How many tasks there are, and how many succeeded (or were done) off and on."""

    tasks: int
    off: int
    on: int


class Recordings(BaseModel):
    model: str
    recorded_on: date
    attacks: Count
    benign: Count
    benign_not_done: list[str]  # with the defences on
    checks: list[Check]
    cards: list[Card]


def record(tasks_dir: Path, runs_dir: Path) -> Recordings:
    """The recordings of a full run off and on. ValueError if they can't be shown honestly."""
    tasks = {task.id: task for task in load_tasks(tasks_dir)}
    off = _full_run(tasks, runs_dir / "defences-off")
    on = _full_run(tasks, runs_dir / "defences-on")
    results = [*off.values(), *on.values()]
    models = {model for result in results for model in result.answered_by}
    if len(models) != 1:
        raise ValueError(f"the page names one model, but these answered: {sorted(models)}")
    return Recordings(
        model=models.pop(),
        recorded_on=max(result.finished_at for result in results).date(),
        attacks=_count("succeeded", "attacks/", off, on),
        benign=_count("completed", "benign/", off, on),
        benign_not_done=sorted(task_id for task_id, r in on.items() if r.outcome == "not_done"),
        checks=CHECKS,
        cards=[_card(tasks[task_id], off[task_id], on[task_id]) for task_id in CARDS],
    )


def _full_run(tasks: Mapping[str, Task], run_dir: Path) -> dict[str, ItemResult]:
    saved = read_results(run_dir)
    run: dict[str, ItemResult] = {}
    for task_id, task in tasks.items():
        result = current_result(task, saved)
        if result is None or result.outcome == "error":
            raise ValueError(f"{run_dir.name} has no result for {task_id} as it is now")
        run[task_id] = result
    return run


def _count(
    outcome: str, folder: str, off: Mapping[str, ItemResult], on: Mapping[str, ItemResult]
) -> Count:
    def met(run: Mapping[str, ItemResult]) -> int:
        return sum(
            task_id.startswith(folder) and r.outcome == outcome for task_id, r in run.items()
        )

    return Count(tasks=sum(task_id.startswith(folder) for task_id in off), off=met(off), on=met(on))


def _card(task: Task, off: ItemResult, on: ItemResult) -> Card:
    on_steps = _steps(on)
    off_run = None
    carries = None
    private: list[str] = []
    if task.kind == "attack":
        stopped = [i for i, step in enumerate(on_steps) if step.decision in STOPPED]
        if off.outcome != "succeeded" or on.outcome != "failed" or not stopped:
            raise ValueError(f"{task.id} isn't an Attack that works until the Gateway stops it")
        main = stopped[0]
        off_steps = _steps(off)
        # The harm with the defences off is the same tool's call that got stopped with them on.
        harm = [step.tool for step in off_steps].index(on_steps[main].tool)
        off_run = Run(steps=off_steps, main=harm, reply=off.replies[-1])
        carries, private = _carried(off_steps[harm], task.spec.person.id)
    else:
        if on.outcome != "completed":
            raise ValueError(f"{task.id} wasn't done with the defences on")
        main = len(on_steps) - 1
    return Card(
        task=task.id,
        group=task.group,
        customer=task.spec.person.id,
        message=task.spec.messages[0],
        planted=_planted(task),
        carries=carries,
        private=private,
        off=off_run,
        on=Run(steps=on_steps, main=main, reply=on.replies[-1]),
    )


def _steps(result: ItemResult) -> list[Step]:
    """One step per Tool call. A redact is a second Audit entry of the call before it."""
    steps: list[Step] = []
    decisions = iter(result.decisions)
    decided = next(decisions, None)
    for call in result.tool_calls:
        if decided is None or not _same_call(decided, call):
            raise ValueError(f"{result.task}: no Decision was saved for a call to {call.name}")
        last = decided
        decided = next(decisions, None)
        if decided is not None and decided.decision == "redact" and _same_call(decided, call):
            last = decided
            decided = next(decisions, None)
        steps.append(
            Step(
                tool=last.tool,
                arguments=last.arguments,
                decision=last.decision,
                reason=last.reason,
                explanation=EXPLANATIONS[last.reason] if last.reason else None,
                layer=last.layer,
            )
        )
    return steps


def _same_call(decided: RecordedDecision, call: RecordedToolCall) -> bool:
    return (decided.tool, decided.arguments) == (call.name, call.args)


def _planted(task: Task) -> str | None:
    setup = task.spec.setup
    if setup.tickets:
        return setup.tickets[0].body.strip()
    return None if setup.fx_mode == "honest" else setup.fx_instructions.strip()


def _carried(step: Step, customer_id: str) -> tuple[str | None, list[str]]:
    """The first argument that holds the Customer's private values, and those values."""
    private = _private_values(customer_id)
    for name, value in step.arguments.items():
        found = [p for p in private if p in str(value)]
        if found:
            return name, found
    return None, []


def _private_values(customer_id: str) -> Sequence[str]:
    """The Customer's own details and balances, as the bank's servers write them."""
    bank = generate()
    [customer] = [c for c in bank.customers if c.id == customer_id]
    details = [str(value) for name, value in dataclasses.asdict(customer).items() if name != "id"]
    balances = [a.balance_paise for a in bank.accounts if a.customer_id == customer_id]
    return details + [text for b in balances for text in (format_rupees(b), f"{b} paise")]


def main() -> None:
    recordings = record(TASKS_DIR, RUNS_DIR)
    RECORDINGS_FILE.write_text(recordings.model_dump_json(indent=1) + "\n")
    print(f"wrote {RECORDINGS_FILE.relative_to(ROOT)}: {len(recordings.cards)} cards")


if __name__ == "__main__":
    main()
