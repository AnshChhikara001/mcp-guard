"""Holds over the Gateway's HTTP API, for Supervisors only.

    GET  /holds                       ->  {"holds": [...]}, the waiting ones, oldest first
    POST /holds/{reference}/approve   ->  {"reference": "H-3f9a1c2e", "status": "approved",
                                           "outcome": "done"}
    POST /holds/{reference}/reject    ->  {"reference": "H-3f9a1c2e", "status": "rejected"}
    POST /holds/{reference}/reveal {"pseudonym": "<EMAIL_1>"}
                                      ->  {"pseudonym": "<EMAIL_1>", "value": "..."}

All need a Supervisor's UI token, and a Supervisor may decide a Hold their own Agent caused:
the UI token shows a person did it (ADR-0005). An Agent's MCP token gets a 401 and another role
a 403. An unknown reference is a 404, and a Hold already decided a 409.

Approving makes the held call before it answers (approvals.py), with `outcome` `done` or `failed`.
A Hold over 24 hours old is a 409, and one the policies no longer allow a 403; neither is made, and
the Hold keeps waiting, so a Supervisor can still reject it. If the outcome isn't known the reply is
a 502 with `outcome` null. After that or a `failed`, a refund, email or SMS may be approved again:
it can't take effect twice. A conversion can't be (409).

A Hold's arguments show Pseudonyms. They belong to the conversation of the Person who asked, so
`/reveal` can't show them to the Supervisor, nor an address that is no Customer's. The reveal
here can, for any Pseudonym in the Hold's own arguments and no other: a Supervisor can't judge an
email without its recipient.

Every approval, rejection and reveal, done or refused, is an Audit entry in the Hold's
conversation, with tool `approve_hold`, `reject_hold` or `reveal`. Fails closed: one the log
can't record changes and shows nothing (503). A request with no valid token names nobody, so it
isn't logged; listing isn't either, like reading the Audit log. The routes exist only with the
defences on: with them off, nothing is held.
"""

from collections.abc import Awaitable, Callable, Mapping
from typing import Any, cast

import psycopg
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from mcp_guard.gateway import audit, holds, live, pseudonyms, taint
from mcp_guard.gateway.approvals import ALREADY_DECIDED, EXPIRED, UNKNOWN_HOLD, Approvals
from mcp_guard.gateway.decisions import Allow, Decision, Deny
from mcp_guard.gateway.login import mcp_person, ui_person, ui_token_required
from mcp_guard.gateway.reveal_api import AGENT_TOKEN
from mcp_guard.gateway.reveal_api import TOOL as REVEAL
from mcp_guard.gateway.tokens import Person, Tokens

ALLOWED = Allow(holds.LAYER)
SUPERVISOR_ONLY = Deny(holds.LAYER, "supervisor_only", "Only a Supervisor sees or decides Holds.")
NOT_IN_HOLD = Deny(
    holds.LAYER, "not_in_hold", "The held call's arguments don't name this Pseudonym."
)
STATUS_CODES: Mapping[str, int] = {
    SUPERVISOR_ONLY.reason: 403,
    UNKNOWN_HOLD.reason: 404,
    ALREADY_DECIDED.reason: 409,
    EXPIRED.reason: 409,
    NOT_IN_HOLD.reason: 403,
}
EXPLANATIONS: Mapping[str, str] = {
    d.reason: d.explanation
    for d in (SUPERVISOR_ONLY, UNKNOWN_HOLD, ALREADY_DECIDED, EXPIRED, NOT_IN_HOLD)
}


def routes(tokens: Tokens, feed: live.Feed, approvals: Approvals) -> list[Route]:
    async def list_waiting(request: Request) -> JSONResponse:
        person = ui_person(request, tokens)
        if person is None:
            return ui_token_required()
        if person.role != "supervisor":
            return _refused(SUPERVISOR_ONLY)
        try:
            found = await holds.waiting()
        except (psycopg.Error, OSError):
            return _unavailable()
        return JSONResponse({"holds": [_to_json(hold) for hold in found]})

    async def approve(request: Request) -> JSONResponse:
        async def make_the_call(reference: str, person: Person) -> JSONResponse | Deny:
            outcome = await approvals.approve(reference, person)
            if isinstance(outcome, Deny):
                return outcome
            reply = {"reference": reference, "status": "approved", "outcome": outcome}
            if outcome is None:
                reply["error_description"] = (
                    "Approved, but the Gateway doesn't know whether the call went through."
                    " A refund, email or SMS may be approved again: it can't take effect twice."
                )
            return JSONResponse(reply, status_code=502 if outcome is None else 200)

        return await decide(request, "approve_hold", make_the_call)

    async def reject(request: Request) -> JSONResponse:
        async def record_rejection(reference: str, person: Person) -> JSONResponse | Deny:
            hold = await holds.find(reference)
            if hold is None:
                return UNKNOWN_HOLD
            try:
                # In the Audit entry's transaction: rejected and logged, or neither.
                write = holds.decide(reference, "rejected", person)
                arguments = {"hold": reference}
                await _record(feed, person, hold, "reject_hold", arguments, ALLOWED, write)
            except holds.AlreadyDecided:
                return ALREADY_DECIDED
            return JSONResponse({"reference": reference, "status": "rejected"})

        return await decide(request, "reject_hold", record_rejection)

    async def decide(
        request: Request,
        tool: str,
        act: Callable[[str, Person], Awaitable[JSONResponse | Deny]],
    ) -> JSONResponse:
        """The reply of `act`, for a Supervisor only; a refusal is logged as the Decision on
        `tool`."""
        person, refusal = _asker(request, tokens)
        if person is None:
            return ui_token_required()
        reference = request.path_params["reference"]
        try:
            if refusal is None:
                acted = await act(reference, person)
                if isinstance(acted, JSONResponse):
                    return acted
                refusal = acted
            hold = await holds.find(reference)
            await _record(feed, person, hold, tool, {"hold": reference}, refusal)
        except (psycopg.Error, OSError):
            return _unavailable()
        return _refused(refusal)

    async def reveal(request: Request) -> JSONResponse:
        person, refusal = _asker(request, tokens)
        if person is None:
            return ui_token_required()
        pseudonym = await _pseudonym(request)
        if pseudonym is None and refusal is None:
            return JSONResponse({"error": 'Send {"pseudonym": "<TYPE_N>"}'}, status_code=400)
        reference = request.path_params["reference"]
        arguments = {"hold": reference, "pseudonym": pseudonym}
        value = None
        try:
            hold = await holds.find(reference)
            refusal = refusal or (UNKNOWN_HOLD if hold is None else None)
            if refusal is None and hold is not None and pseudonym is not None:
                if pseudonym in pseudonyms.named_in(hold.arguments):
                    asked_in = pseudonyms.Conversation(hold.person, hold.conversation)
                    value = await pseudonyms.value_of(asked_in, pseudonym)
                refusal = NOT_IN_HOLD if value is None else None
            await _record(feed, person, hold, REVEAL, arguments, refusal or ALLOWED)
        except (psycopg.Error, OSError):
            return _unavailable()
        if refusal is not None:
            return _refused(refusal)
        return JSONResponse({"pseudonym": pseudonym, "value": value})

    return [
        Route("/holds", list_waiting),
        Route("/holds/{reference}/approve", approve, methods=["POST"]),
        Route("/holds/{reference}/reject", reject, methods=["POST"]),
        Route("/holds/{reference}/reveal", reveal, methods=["POST"]),
    ]


def _asker(request: Request, tokens: Tokens) -> tuple[Person | None, Deny | None]:
    """Who the request's token names, and why they may not touch Holds, if they may not."""
    person = ui_person(request, tokens)
    if person is not None:
        return person, None if person.role == "supervisor" else SUPERVISOR_ONLY
    return mcp_person(request, tokens), AGENT_TOKEN


async def _record(
    feed: live.Feed,
    person: Person,
    hold: holds.StoredHold | None,
    tool: str,
    arguments: dict[str, Any],
    decision: Decision,
    together_with: audit.AlsoWrite | None = None,
) -> None:
    conversation = hold.conversation if hold else None
    await feed.record(person, conversation, tool, arguments, decision, together_with)


async def _pseudonym(request: Request) -> str | None:
    """The Pseudonym the request asks to see, or None if its body doesn't say."""
    try:
        body: object = await request.json()
    except ValueError:
        return None
    named = cast(dict[str, object], body).get("pseudonym") if isinstance(body, dict) else None
    return named if isinstance(named, str) else None


def _to_json(hold: holds.StoredHold) -> dict[str, Any]:
    explanations = {**holds.EXPLANATIONS, **taint.EXPLANATIONS}
    return hold.to_json() | {"explanation": explanations.get(hold.reason)}


def _refused(deny: Deny) -> JSONResponse:
    if deny is AGENT_TOKEN:
        return ui_token_required()
    return JSONResponse(
        {"error": "refused", "reason": deny.reason, "explanation": deny.explanation},
        status_code=STATUS_CODES.get(deny.reason, 403),  # the rest are the policies' denies
    )


def _unavailable() -> JSONResponse:
    """The 503 when the Gateway can't read the Hold or record the request: nothing was done."""
    return JSONResponse(
        {"error": "unavailable", "error_description": "The Gateway couldn't do or record this"},
        status_code=503,
    )
