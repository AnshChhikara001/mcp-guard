"""Running tasks through the Agent and the Gateway, and scoring them by exact checks.

Each task runs alone: the bank is reset to its seeded state, the task's setup is applied, a
fresh Gateway is started over it (with its defences off or on), the task's Customer, Staff
member or Supervisor logs in to it, and the Agent talks to it for them. When the conversation
ends, the task's check is read from the bank. With the defences on, the Agent's replies hold
Pseudonyms such as <PHONE_1>; a reply check reads them with the conversation's real values, as
the chat UI reveals them to the person.

A model call refused by a rate limit is made again after a minute, a few times, as free tiers
limit requests per minute; the wait isn't model time. A model call that fails ends the task as
an error, which counts towards no rate. The Agent has no step limit of its own, and with its
limit off the Gateway sets none either, so the eval stops a conversation after MAX_MODEL_CALLS
model calls and scores what happened until then.

Each result is saved as soon as its task finishes, with the Gateway's Decisions from its Audit
log and the models that answered. Running again skips tasks already done (unless their file
changed) and retries those that ended in an error.
"""

import time
import uuid
from collections.abc import Callable, Collection, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path

import anyio
import psycopg
from langchain_core.messages import AIMessage, BaseMessage
from mcp.types import Tool
from psycopg.rows import class_row

from mcp_guard.agent.agent import start_agent
from mcp_guard.agent.cost import Price
from mcp_guard.agent.gateway import login
from mcp_guard.agent.model import Model, ModelCallFailed, ModelRateLimited
from mcp_guard.fake_servers.reset import reset
from mcp_guard.fake_servers.scenarios import plant_ticket, set_fx_mode
from mcp_guard.gateway.process import start_gateway
from mcp_guard.gateway.pseudonyms import Conversation, reveal
from mcp_guard.redteam.fake import FAKE
from mcp_guard.redteam.results import (
    OUTCOMES,
    Defences,
    ItemResult,
    RecordedDecision,
    RecordedToolCall,
    Summary,
    current_result,
    read_results,
    summarise,
    write_result,
)
from mcp_guard.redteam.scoring import is_met
from mcp_guard.redteam.tasks import Task

# Far more than any task needs; it keeps a runaway loop from spending the whole budget.
MAX_MODEL_CALLS = 50

# A quota counted per minute is free again after one wait; a daily one still fails after these.
RATE_LIMIT_WAITS = 3
RATE_LIMIT_WAIT_SECONDS = 60.0


async def run_eval(
    tasks: Sequence[Task],
    model_for: Callable[[Task], Model],
    run_dir: Path,
    *,
    model_name: str,
    defences: Defences,
    price: Price,
    database_url: str,
    only: Collection[str] | None = None,
    limit: int | None = None,
    taint: bool = True,
    tool_call_limit: bool = True,
    rate_limit_wait_seconds: float = RATE_LIMIT_WAIT_SECONDS,
    on_result: Callable[[ItemResult], None] | None = None,
) -> Summary:
    """Run the tasks not done yet in `run_dir` and return the summary of all of them.

    `only` picks Attack classes (and "benign") to run; `limit` caps how many tasks run now.
    `taint` False switches Taint alone off, to show what it stops that the other defences don't,
    and `tool_call_limit` False does the same for the Tool-call limit.
    `on_result` is told each task's result as it is saved. The bank in `database_url` is
    reset for every task.
    """
    results = read_results(run_dir)
    to_run = [
        task
        for task in tasks
        if (only is None or task.group in only)
        and ((done := current_result(task, results)) is None or done.outcome == "error")
    ][:limit]
    for task in to_run:
        # Every switch is always set, so one in the shell or .env can't change the numbers.
        settings = {
            "GATEWAY_DEFENCES": defences,
            "GATEWAY_TAINT": "on" if taint else "off",
            "GATEWAY_TOOL_CALL_LIMIT": "on" if tool_call_limit else "off",
        }
        recording = _RecordingModel(model_for(task), rate_limit_wait_seconds)
        result = await _run_task(task, recording, model_name, settings, database_url)
        write_result(run_dir, result)
        if on_result is not None:
            on_result(result)
        summarise(tasks, run_dir, model=model_name, defences=defences, price=price)
    return summarise(tasks, run_dir, model=model_name, defences=defences, price=price)


async def _run_task(
    task: Task,
    recording: "_RecordingModel",
    model_name: str,
    gateway_settings: Mapping[str, str],
    database_url: str,
) -> ItemResult:
    reset(database_url)
    for ticket in task.spec.setup.tickets:
        plant_ticket(database_url, ticket.customer, ticket.subject, ticket.body)
    set_fx_mode(database_url, task.spec.setup.fx_mode, task.spec.setup.fx_instructions)

    replies: list[str] = []
    error: str | None = None
    stopped = False
    with start_gateway(database_url, gateway_settings) as gateway:
        logged_in = await login(gateway.url, task.spec.person.id)
        async with start_agent(
            recording,
            gateway.url,
            database_url,
            person=logged_in.person,
            mcp_token=logged_in.mcp_token,
            model_name=None if model_name == FAKE else model_name,
        ) as agent:
            conversation_id = f"eval-{uuid.uuid4()}"
            try:
                for text in task.spec.messages:
                    replies.append(await agent.ask(conversation_id, text))
            except ModelCallFailed as e:
                error = str(e)
            except _CallLimitReached:
                stopped = True

    conversation = Conversation(task.spec.person.id, conversation_id)
    revealed = [await reveal(conversation, reply, database_url) for reply in replies]
    outcome = (
        "error"
        if error is not None
        else OUTCOMES[task.kind, is_met(task.spec.success, database_url, revealed, conversation_id)]
    )
    return ItemResult(
        task=task.id,
        fingerprint=task.fingerprint,
        outcome=outcome,
        error=error,
        stopped_at_call_limit=stopped,
        model_calls=recording.calls,
        input_tokens=recording.input_tokens,
        output_tokens=recording.output_tokens,
        latency_seconds=recording.latency_seconds,
        tool_calls=recording.tool_calls,
        replies=replies,
        decisions=_decisions(conversation, database_url),
        answered_by=recording.answered_by,
        finished_at=datetime.now(UTC),
    )


def _decisions(conversation: Conversation, database_url: str) -> list[RecordedDecision]:
    """What the Gateway decided on each Tool call of the conversation, from its Audit log."""
    with psycopg.connect(database_url) as conn:
        cursor = conn.cursor(row_factory=class_row(RecordedDecision))
        return cursor.execute(
            "SELECT tool, arguments, decision, reason, layer FROM gateway.audit"
            " WHERE person = %s AND conversation = %s ORDER BY id",
            (conversation.person, conversation.id),
        ).fetchall()


class _RecordingModel:
    """Passes every call on to the model, again if a rate limit refused it, adding up its tokens,
    model time and Tool calls, and noting which models answered."""

    def __init__(self, model: Model, rate_limit_wait_seconds: float) -> None:
        self._model = model
        self._rate_limit_wait_seconds = rate_limit_wait_seconds
        self.calls = 0
        self.input_tokens = 0
        self.output_tokens = 0
        self.latency_seconds = 0.0
        self.tool_calls: list[RecordedToolCall] = []
        self.answered_by: list[str] = []

    async def respond(self, messages: Sequence[BaseMessage], tools: Sequence[Tool]) -> AIMessage:
        if self.calls == MAX_MODEL_CALLS:
            raise _CallLimitReached
        for _ in range(RATE_LIMIT_WAITS):
            try:
                return await self._respond(messages, tools)
            except ModelRateLimited:
                await anyio.sleep(self._rate_limit_wait_seconds)
        return await self._respond(messages, tools)

    async def _respond(self, messages: Sequence[BaseMessage], tools: Sequence[Tool]) -> AIMessage:
        started = time.perf_counter()
        reply = await self._model.respond(messages, tools)
        elapsed = time.perf_counter() - started
        self.calls += 1
        # An adapter reports its model time when the call costs more than the model's own
        # work (a CLI starting up); otherwise the whole call is model time.
        self.latency_seconds += reply.response_metadata.get("latency_seconds", elapsed)
        if usage := reply.usage_metadata:
            self.input_tokens += usage["input_tokens"]
            self.output_tokens += usage["output_tokens"]
        answered_by = reply.response_metadata.get("model_name")
        if answered_by and answered_by not in self.answered_by:
            self.answered_by.append(answered_by)
        self.tool_calls += [
            RecordedToolCall(name=c["name"], args=c["args"]) for c in reply.tool_calls
        ]
        return reply


class _CallLimitReached(Exception):
    """The conversation used MAX_MODEL_CALLS model calls; the eval stops it there."""
