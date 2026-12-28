"""The Gateway's MCP server: what an Agent connects to.

It lists the downstream servers' tools as its own, asking them afresh on every listing, and
makes a Decision on every Tool call. One past its conversation's Tool-call limit is denied before
any other check (limits.py). Next, with the defences on, a `convert` with an unknown currency or an
undefined argument is denied (vendor.py). Then Cedar policies (permissions.py) allow it, and it
goes to the server that owns the tool, or deny it. A risky call they allow is held for a Supervisor
(holds.py), and so is one that could leak what its conversation has read (taint.py). A denied call
never reaches the server, and a held one only once a Supervisor approves it (approvals.py): the
Agent gets an error result with a reason code and a reason it can explain, and a Hold's reference.

With the defences on, the Agent never sees PII (pseudonyms.py). The Gateway first restores the
real values of the Pseudonyms the call names, so Cedar decides on the call as it will be made,
and denies a call naming a Pseudonym its conversation doesn't know. A result that held PII
reaches the Agent with Pseudonyms in its place, and makes a second Audit entry, Decision
`redact`; the result's Decision is then that one. The Audit log keeps the arguments as sent,
with their Pseudonyms. Tools are listed without the output formats that Pseudonyms break, such as
a date's. An allowed `convert` reaches the currency vendor with a fixed note in place of the
Agent's `reference` (vendor.py).

Run it with `make gateway`, or `uv run mcp-guard-gateway` (GATEWAY_HOST and GATEWAY_PORT
pick the address; the default is http://127.0.0.1:8000/mcp). GATEWAY_DEFENCES is `on` (the
default) or `off`, so the Red-team eval can measure the Gateway with and without its
defences; with them off, no policy is asked and every call is allowed. GATEWAY_TAINT, `on` (the
default) or `off`, switches Taint alone, and GATEWAY_TOOL_CALL_LIMIT does the same for the
Tool-call limit.

Every MCP request must carry the person's MCP token (see tokens.py): the MCP SDK's bearer auth
refuses one without it, so the Gateway knows the person and role behind every Tool call. The
login check runs with the defences on or off: it is identity, not a defence. The Gateway's
HTTP endpoints (login.py, audit_api.py, live.py, and with the defences on reveal_api.py and
holds_api.py) are served beside /mcp.

What became of a conversation's Holds is an MCP resource, HOLDS_URI. The Agent names the
conversation in the read's `_meta`, as in a Tool call, and gets a JSON list of its own Person's
Holds there: reference, tool, state and explanation.

Every Decision is written to the Audit log (audit.py) before an allowed call is forwarded,
with the conversation the client names in the call's `_meta` (`mcp-guard/conversation`) or
else its MCP session. A call the log can't record is denied, and a result whose redact the log
can't record is withheld. Each new entry is also sent live
to whoever watches `/events` (live.py), with a deny's or Hold's explanation rebuilt from its reason.

Every Tool call result, allowed, held or denied, carries the Decision in its `_meta`
(`mcp-guard/decision`): decision, reason, explanation, layer, and `audit_id`, the number of
its Audit entry (null if the log couldn't record it), so a step in the chat links to its entry.

The MCP SDK traces every Tool call: a span for the call the Gateway receives, joined to the
caller's trace through the request's `_meta`, and inside it a span for the call to the
downstream server. The Gateway's span records who made the call (`user.id`, `user.roles`) and
its Decision (`gateway.decision`, `gateway.decision.reason` and `gateway.decision.layer`, the
layer that decided), and the number of its Audit entry (`gateway.audit.id`). Spans are sent
only if tracing is configured (see tracing.py).
"""

import json
import os
import sys
from collections.abc import AsyncGenerator
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass

import anyio
import psycopg
import uvicorn
from mcp.server import Server, ServerRequestContext
from mcp.server.auth.middleware.bearer_auth import AuthenticatedUser
from mcp.server.auth.settings import AuthSettings
from mcp.server.streamable_http import MCP_SESSION_ID_HEADER
from mcp.types import (
    CallToolRequestParams,
    CallToolResult,
    ListToolsResult,
    PaginatedRequestParams,
    ReadResourceRequestParams,
    ReadResourceResult,
    TextContent,
    TextResourceContents,
)
from opentelemetry import trace
from starlette.applications import Starlette
from starlette.requests import Request

from mcp_guard.gateway import (
    audit,
    audit_api,
    holds,
    holds_api,
    limits,
    live,
    login,
    pseudonyms,
    reveal_api,
    taint,
    vendor,
)
from mcp_guard.gateway.approvals import Approvals
from mcp_guard.gateway.audit import Entry
from mcp_guard.gateway.decisions import (
    REDACT_EXPLANATION,
    REDACT_REASON,
    Allow,
    Decision,
    Deny,
    Hold,
    Redact,
    fields_of,
)
from mcp_guard.gateway.downstream import Downstream, connect
from mcp_guard.gateway.permissions import (
    EXPLANATIONS,
    LAYER,
    LAYER_NAME,
    Permissions,
    PolicyError,
    configured_policies_dir,
)
from mcp_guard.gateway.pii import PiiDetector
from mcp_guard.gateway.pseudonyms import (
    REDACT_FAILED,
    UNKNOWN_PSEUDONYM,
    Conversation,
    Pseudonyms,
    UnknownPseudonym,
)
from mcp_guard.gateway.tokens import McpTokenVerifier, Person, Tokens, person_of, signing_key
from mcp_guard.gateway.tracing import start_tracing, stop_tracing

ALLOWED_WITH_DEFENCES_OFF = Allow("defences_off")
AUDIT_FAILED = Deny(
    "gateway", "audit_failed", "The Gateway couldn't record this call, so it wasn't made."
)
RESULT_AUDIT_FAILED = Deny(
    "gateway",
    "audit_failed",
    "The Gateway couldn't record what it hid in this call's result, so it withheld the result.",
)

# Where a client names the conversation a Tool call or resource read belongs to, in its `_meta`.
CONVERSATION_META_KEY = "mcp-guard/conversation"
# Where the Gateway puts its Decision on a Tool call, in the result's `_meta`.
DECISION_META_KEY = "mcp-guard/decision"
# The resource an Agent reads to learn what became of its conversation's Holds.
HOLDS_URI = "mcp-guard://holds"


@dataclass(frozen=True)
class Gateway:
    """What every request handler needs: the downstream servers, the policies and Pseudonyms."""

    downstream: Downstream
    permissions: Permissions | None  # None with the defences off
    redactor: Pseudonyms | None  # None with the defences off
    taint: bool  # whether Taint is on; it needs the other defences
    limits: bool  # whether the Tool-call limit is on; off with the other defences
    feed: live.Feed


async def list_tools(
    ctx: ServerRequestContext[Gateway], params: PaginatedRequestParams | None
) -> ListToolsResult:
    gateway = ctx.lifespan_context
    tools = await gateway.downstream.list_tools()
    if gateway.redactor is not None:
        tools = [
            pseudonyms.with_pseudonym_formats(tool, gateway.downstream.server_of(tool.name))
            for tool in tools
        ]
    return ListToolsResult(tools=tools)


async def read_resource(
    ctx: ServerRequestContext[Gateway], params: ReadResourceRequestParams
) -> ReadResourceResult:
    if str(params.uri) != HOLDS_URI:
        raise ValueError(f"No resource {params.uri}")
    found = await holds.of_conversation(_person(ctx).id, _conversation(ctx, params))
    listed = [
        {
            "reference": hold.reference,
            "tool": hold.tool,
            "state": hold.state,
            "explanation": holds.STATES[hold.state],
        }
        for hold in found
    ]
    text = json.dumps(listed, ensure_ascii=False)
    return ReadResourceResult(
        contents=[TextResourceContents(uri=HOLDS_URI, mime_type="application/json", text=text)]
    )


async def call_tool(
    ctx: ServerRequestContext[Gateway], params: CallToolRequestParams
) -> CallToolResult:
    person = _person(ctx)
    span = trace.get_current_span()
    span.set_attributes({"user.id": person.id, "user.roles": [person.role]})
    gateway = ctx.lifespan_context
    conversation = _conversation(ctx, params)
    entry_id: int | None = None
    result: CallToolResult | None = None  # stays None unless the call is made
    async with AsyncExitStack() as turn:  # a refund's turn ends once it is paid
        decision, arguments = await _decide(gateway, person, conversation, params, turn)
        try:
            # The log keeps the arguments as sent, so it never holds what the Pseudonyms hide.
            sent = (person, conversation, params.name, params.arguments)
            keep = holds.keep(decision, *sent) if isinstance(decision, Hold) else None
            entry_id = (await gateway.feed.record(*sent, decision, keep)).id
        except (psycopg.Error, OSError):
            decision = AUDIT_FAILED  # fail closed: a call the Audit log can't record isn't made
        if isinstance(decision, Allow):
            if gateway.redactor is not None:  # the defences are on
                arguments = vendor.with_fixed_reference(params.name, arguments)
            # A client that gives up can't end a refund's turn before the refund is settled.
            with anyio.CancelScope(shield=params.name == "refund"):
                result = await gateway.downstream.call_tool(params.name, arguments)
    if isinstance(decision, Allow) and result is not None:
        if gateway.redactor is not None:
            decision, entry_id, result = await _redact(
                gateway,
                gateway.redactor,
                person,
                conversation,
                params,
                result,
                decision,
                entry_id,
            )
    else:
        result = _refused(decision)
    if entry_id is not None:
        span.set_attribute("gateway.audit.id", entry_id)
    span.set_attributes(_decision_attributes(decision))
    meta = {**(result.meta or {}), DECISION_META_KEY: _decision_meta(decision, entry_id)}
    return result.model_copy(update={"meta": meta})


async def _decide(
    gateway: Gateway,
    person: Person,
    conversation: str | None,
    params: CallToolRequestParams,
    turn: AsyncExitStack,
) -> tuple[Decision, dict[str, object] | None]:
    """The Decision on a call, and its arguments with Pseudonyms restored.

    A refund keeps its place in `turn`, so the caller can pay it before the next is decided.
    """
    arguments = params.arguments
    in_conversation = Conversation(person.id, conversation)
    if gateway.limits:
        # First, so it counts the calls that every later check denies too.
        try:
            over_limit = await limits.review(in_conversation, params.name)
        except (psycopg.Error, OSError):
            return limits.LIMIT_FAILED, arguments
        if over_limit is not None:
            return over_limit, arguments
    if not gateway.downstream.owns(params.name):
        return _unknown_tool(params.name), arguments
    if gateway.permissions is None or gateway.redactor is None:
        return ALLOWED_WITH_DEFENCES_OFF, arguments
    # Before the Holds, so nobody can approve a conversion with text the vendor shouldn't get.
    invalid = vendor.review(params.name, arguments)
    if invalid is not None:
        return invalid, arguments
    try:
        arguments = await gateway.redactor.restore(in_conversation, arguments)
        decision = await gateway.permissions.decide(person, params.name, arguments)
    except UnknownPseudonym:
        return UNKNOWN_PSEUDONYM, arguments
    except (psycopg.Error, OSError):
        return REDACT_FAILED, arguments
    if not isinstance(decision, Allow):
        return decision, arguments
    try:
        await turn.enter_async_context(holds.one_at_a_time(params.name, arguments))
        decision = await holds.review(params.name, params.arguments, arguments, decision)
    except (psycopg.Error, OSError):
        return holds.HOLD_FAILED, arguments
    if not isinstance(decision, Allow) or not gateway.taint:
        return decision, arguments
    try:
        # Last, so it remembers only calls that no other check stops.
        decision = await taint.review(in_conversation, params.name, arguments, decision)
    except (psycopg.Error, OSError):
        return taint.TAINT_FAILED, arguments
    return decision, arguments


async def _redact(
    gateway: Gateway,
    redactor: Pseudonyms,
    person: Person,
    conversation: str | None,
    params: CallToolRequestParams,
    result: CallToolResult,
    allowed: Allow,
    entry_id: int | None,
) -> tuple[Decision, int | None, CallToolResult]:
    """The result as the Agent gets it, with Pseudonyms for its PII, and the Decision and Audit
    entry it carries: a new `redact` entry if it held PII. Fails closed: a result whose PII the
    Gateway can't replace, or whose redact it can't record, is withheld."""
    try:
        redacted = await redactor.redact(
            Conversation(person.id, conversation), gateway.downstream.server_of(params.name), result
        )
    except (psycopg.Error, OSError):
        return REDACT_FAILED, entry_id, _refused(REDACT_FAILED)
    if not redacted.counts:
        return allowed, entry_id, redacted.result
    decision = Redact(pseudonyms.LAYER, redacted.counts)
    try:
        entry = await gateway.feed.record(
            person, conversation, params.name, params.arguments, decision
        )
    except (psycopg.Error, OSError):
        return RESULT_AUDIT_FAILED, entry_id, _refused(RESULT_AUDIT_FAILED)
    return decision, entry.id, redacted.result


def _refused(decision: Decision) -> CallToolResult:
    """The error result the Agent gets instead of a call's result."""
    fields = fields_of(decision)
    opening = "Denied by the Gateway"
    if isinstance(decision, Hold):
        opening = f"Not done yet: held, reference {decision.reference}"
    return CallToolResult(
        content=[TextContent(text=f"{opening} ({fields['reason']}): {fields['explanation']}")],
        # A Hold is an error too: the tool's own result, which its schema promises, doesn't exist.
        is_error=True,
    )


def _unknown_tool(tool: str) -> Deny:
    return Deny("gateway", "unknown_tool", f"No server has a tool called {tool}.")


def _explain(entry: Entry) -> str | None:
    """A logged deny's or Hold's explanation, rebuilt from its reason (the log keeps no text)."""
    if entry.reason == "unknown_tool":
        return _unknown_tool(entry.tool).explanation
    explanations = {
        **EXPLANATIONS,
        **holds.EXPLANATIONS,
        **holds_api.EXPLANATIONS,
        **pseudonyms.EXPLANATIONS,
        **reveal_api.EXPLANATIONS,
        **taint.EXPLANATIONS,
        **limits.EXPLANATIONS,
        **vendor.EXPLANATIONS,
        REDACT_REASON: REDACT_EXPLANATION,
    }
    return explanations.get(entry.reason) if entry.reason else None


def _decision_meta(decision: Decision, entry_id: int | None) -> dict[str, object]:
    """The Decision as the result's `_meta` carries it, with its Audit entry's number."""
    return {**fields_of(decision), "audit_id": entry_id}


def _decision_attributes(decision: Decision) -> dict[str, str]:
    decided = fields_of(decision)
    attributes = {"gateway.decision.reason": decided["reason"]} if decided["reason"] else {}
    return attributes | {
        "gateway.decision": str(decided["decision"]),
        "gateway.decision.layer": str(decided["layer"]),
    }


def _conversation(
    ctx: ServerRequestContext[Gateway], params: CallToolRequestParams | ReadResourceRequestParams
) -> str | None:
    """The conversation the request belongs to: the one the client names in its `_meta`,
    or else its MCP session."""
    named = (params.meta or {}).get(CONVERSATION_META_KEY)
    if isinstance(named, str) and named:
        return named
    request = ctx.request
    return request.headers.get(MCP_SESSION_ID_HEADER) if isinstance(request, Request) else None


def _person(ctx: ServerRequestContext[Gateway]) -> Person:
    """Who makes the request, from the MCP token the SDK's bearer auth accepted.

    The Gateway trusts the signed claims and doesn't look the role up.
    """
    request = ctx.request
    user = request.scope.get("user") if isinstance(request, Request) else None
    if not isinstance(user, AuthenticatedUser):
        raise RuntimeError("A request reached the Gateway without an accepted MCP token")
    return person_of(user.access_token)


def app(
    tokens: Tokens,
    permissions: Permissions | None,
    redactor: Pseudonyms | None,
    host: str = "127.0.0.1",
    *,
    taint_on: bool = True,
    limits_on: bool = True,
) -> Starlette:
    """The Gateway as an ASGI app, serving MCP over streamable HTTP at /mcp.

    With `permissions` and `redactor` None, the defences are off, Taint and the Tool-call
    limit too. `taint_on` False switches off Taint alone, and `limits_on` False the limit alone.
    """
    # In the order a Tool call meets them: the limit counts every call, Pseudonyms are restored
    # before Cedar decides, and only a call Cedar allows can be held, by its own risk first and
    # then by Taint.
    layers = (
        []
        if permissions is None
        else [
            *([live.Layer(limits.LAYER, limits.LAYER_NAME)] if limits_on else []),
            live.Layer(pseudonyms.LAYER, pseudonyms.LAYER_NAME),
            live.Layer(LAYER, LAYER_NAME),
            live.Layer(holds.LAYER, holds.LAYER_NAME),
            *([live.Layer(taint.LAYER, taint.LAYER_NAME)] if taint_on else []),
        ]
    )
    feed = live.Feed(_explain)
    approvals = (
        None if permissions is None or redactor is None else Approvals(permissions, redactor, feed)
    )

    @asynccontextmanager
    async def lifespan(_: Server[Gateway]) -> AsyncGenerator[Gateway]:
        try:
            async with connect() as downstream:
                feed.learn_servers(downstream.server_of)
                if approvals is not None:
                    approvals.learn_servers(downstream.call_tool)
                yield Gateway(
                    downstream,
                    permissions,
                    redactor,
                    taint_on,
                    limits_on and permissions is not None,
                    feed,
                )
        finally:
            # uvicorn ends the process with the signal that stopped it, so exit hooks never run.
            stop_tracing()

    server = Server[Gateway](
        "mcp-guard",
        lifespan=lifespan,
        on_list_tools=list_tools,
        on_call_tool=call_tool,
        on_read_resource=read_resource,
    )
    return server.streamable_http_app(
        host=host,
        # The SDK's bearer auth refuses MCP requests without a valid MCP token, with a 401
        # pointing to the protected resource metadata. The verifier checks the audience itself.
        # Given as strings, the URLs keep their exact form (no slash added after the port).
        auth=AuthSettings.model_validate(
            {
                "issuer_url": tokens.issuer,
                "resource_server_url": tokens.mcp_url,
                "validate_token_resource": False,
            }
        ),
        token_verifier=McpTokenVerifier(tokens),
        custom_starlette_routes=[
            *login.routes(tokens),
            *audit_api.routes(tokens),
            *live.routes(tokens, layers, feed),
            *([] if permissions is None else reveal_api.routes(tokens, permissions, feed)),
            *([] if approvals is None else holds_api.routes(tokens, feed, approvals)),
        ],
    )


SHUTDOWN_SECONDS = 3


def _switched_on(setting: str) -> bool:
    """Whether the environment variable `setting` is on, its default. Anything but on or off
    stops the Gateway, so a typo can't switch a defence off."""
    value = os.environ.get(setting, "on")
    if value not in ("on", "off"):
        sys.exit(f"{setting} must be on or off, not {value!r}")
    return value == "on"


def main() -> None:
    defences_on = _switched_on("GATEWAY_DEFENCES")
    taint_on = _switched_on("GATEWAY_TAINT")
    limits_on = _switched_on("GATEWAY_TOOL_CALL_LIMIT")
    host = os.environ.get("GATEWAY_HOST", "127.0.0.1")
    port = int(os.environ.get("GATEWAY_PORT", "8000"))
    try:
        key = signing_key(os.environ.get("GATEWAY_SIGNING_KEY"))
        permissions = Permissions(configured_policies_dir()) if defences_on else None
    except (ValueError, PolicyError) as e:
        sys.exit(str(e))
    try:
        audit.setup()
        pseudonyms.setup()
        holds.setup()
        taint.setup()
        limits.setup()
    except psycopg.Error as e:
        sys.exit(f"Couldn't set up the Gateway's tables in DATABASE_URL: {e}")
    # Loading the spaCy model takes a few seconds, so it happens once, before serving.
    redactor = Pseudonyms(PiiDetector()) if defences_on else None
    start_tracing("mcp-guard-gateway")
    tokens = Tokens(key, f"http://{host}:{port}")
    gateway = app(tokens, permissions, redactor, host, taint_on=taint_on, limits_on=limits_on)
    # Open /events streams never end by themselves, so shutdown doesn't wait for them long.
    uvicorn.run(gateway, host=host, port=port, timeout_graceful_shutdown=SHUTDOWN_SECONDS)


if __name__ == "__main__":
    main()
