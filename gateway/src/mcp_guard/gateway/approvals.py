"""Approvals: makes a held Tool call once a Supervisor approves it (ADR-0003).

approve() checks the Hold again first, because it may have waited for hours: it must be under
24 hours old, and the policies must still allow its Person the call, with the role the bank gives
them now. Then it marks the Hold approved together with its Audit entry, makes the call, and keeps
its outcome: `done`, or `failed` if the server refused it.

A Hold's approvals take turns, so of two sent at once the second finds the call done. An approval
may be repeated until the call is done: the last one may have failed, or its outcome may be lost
(the Gateway stopped, or the server's answer never came). That is safe because every try carries
the Hold's reference as its idempotency key, in place of the Agent's own, so a refund, email
or SMS takes effect once. `convert` takes no key, so its approval can't be repeated: the vendor may
already have the text. The Gateway itself never tries a call twice.
"""

import logging
from collections.abc import Awaitable, Callable

import psycopg
from mcp.types import CallToolResult

from mcp_guard.gateway import bank, holds, live
from mcp_guard.gateway.decisions import Allow, Decision, Deny
from mcp_guard.gateway.permissions import NOT_PERMITTED, Permissions
from mcp_guard.gateway.pseudonyms import (
    UNKNOWN_PSEUDONYM,
    Conversation,
    Pseudonyms,
    UnknownPseudonym,
)
from mcp_guard.gateway.tokens import Person

TOOLS_WITH_A_KEY = frozenset({"refund", "send_email", "send_sms"})  # of those that can be held
UNKNOWN_HOLD = Deny(holds.LAYER, "unknown_hold", "No Hold has this reference.")
ALREADY_DECIDED = Deny(
    holds.LAYER, "hold_already_decided", "This Hold was already approved or rejected."
)
EXPIRED = Deny(
    holds.LAYER, "hold_expired", "This Hold is over 24 hours old, so it can't be approved."
)

_log = logging.getLogger(__name__)

type CallTool = Callable[[str, dict[str, object] | None], Awaitable[CallToolResult]]


class Approvals:
    def __init__(self, permissions: Permissions, redactor: Pseudonyms, feed: live.Feed) -> None:
        self._permissions = permissions
        self._redactor = redactor
        self._feed = feed
        self._call_tool: CallTool | None = None

    def learn_servers(self, call_tool: CallTool) -> None:
        """How to make a Tool call, once the Gateway has connected to its servers."""
        self._call_tool = call_tool

    async def approve(self, reference: str, supervisor: Person) -> holds.Outcome | Deny | None:
        """Make the held call; its outcome, None if that isn't known, or why it wasn't made.

        The caller logs a Deny. A database error means nothing was done."""
        async with holds.deciding(reference):
            hold = await holds.find(reference)
            if hold is None:
                return UNKNOWN_HOLD
            if hold.status == "rejected" or hold.outcome == "done":
                return ALREADY_DECIDED
            if hold.status == "approved" and hold.tool not in TOOLS_WITH_A_KEY:
                return ALREADY_DECIDED
            if hold.expired:
                return EXPIRED
            decision, arguments = await self._still_allowed(hold)
            if isinstance(decision, Deny):
                return decision
            if hold.tool in TOOLS_WITH_A_KEY:
                arguments = {**arguments, "idempotency_key": reference}
            # An Agent's refund of the same transaction waits, so it is judged on the new total.
            async with holds.one_at_a_time(hold.tool, arguments):
                try:
                    await self._feed.record(
                        supervisor,
                        hold.conversation,
                        "approve_hold",
                        {"hold": reference},
                        Allow(holds.LAYER),
                        holds.decide(reference, "approved", supervisor),
                    )
                except holds.AlreadyDecided:  # rejected a moment ago
                    return ALREADY_DECIDED
                return await self._make(hold, arguments)

    async def _still_allowed(self, hold: holds.StoredHold) -> tuple[Decision, dict[str, object]]:
        """What the policies say now, and the call's arguments with their real values."""
        role = await bank.role_of(hold.person)
        if role is None:
            return NOT_PERMITTED, {}
        try:
            arguments = await self._redactor.restore(
                Conversation(hold.person, hold.conversation), hold.arguments
            )
        except UnknownPseudonym:
            return UNKNOWN_PSEUDONYM, {}
        decision = await self._permissions.decide(Person(hold.person, role), hold.tool, arguments)
        return decision, arguments or {}

    async def _make(
        self, hold: holds.StoredHold, arguments: dict[str, object]
    ) -> holds.Outcome | None:
        assert self._call_tool is not None, "A request came before the servers were connected"
        try:
            result = await self._call_tool(hold.tool, arguments)
        except Exception:  # the server stopped or broke off: it may have acted or not
            _log.exception("No answer to the approved call of Hold %s", hold.reference)
            return None
        outcome: holds.Outcome = "failed" if result.is_error else "done"
        try:
            await holds.finish(hold.reference, outcome)
        except (psycopg.Error, OSError):
            _log.exception("Couldn't keep the outcome of Hold %s: %s", hold.reference, outcome)
            return None
        return outcome
