"""Tool-call limit: denies a conversation's calls past a fixed number, to stop a runaway loop.

It runs before every other check, so a call counts whatever its Decision becomes: a loop of
denied calls is still a loop. A Hold's call counted when the Agent made it, and approving it
(approvals.py) doesn't come through here, so it doesn't count again.

The counts live in Postgres, in `gateway.tool_calls`, per Person and conversation, so they
survive a Gateway restart. Nothing resets them. Calls with neither a conversation nor an MCP
session share one count per Person: if they had none, such a client would have no limit at all.
"""

import os
from collections.abc import Mapping
from typing import Any

import psycopg

from mcp_guard.gateway.decisions import Deny
from mcp_guard.gateway.pseudonyms import Conversation

LOCAL_DATABASE_URL = "postgresql://mcpguard:mcpguard@localhost:5432/mcpguard"
CONNECT_TIMEOUT_SECONDS = 5
LAYER = "limit"
LAYER_NAME = "Call limit"  # short, so it fits the web app's flow strip

CALLS_IN_ALL = 30
CALLS_PER_TOOL = 5
LIMITED_TOOLS = frozenset({"convert", "send_sms", "send_email"})  # each call costs or reaches out
ALL_TOOLS = ""  # the row that counts every call, whatever the tool

RUNAWAY_LOOP_TOOL = "runaway_loop_tool"
RUNAWAY_LOOP_TOTAL = "runaway_loop_total"
LIMIT_FAILED = Deny(
    LAYER,
    "limit_failed",
    "The Gateway couldn't count this conversation's Tool calls, so it didn't make the call.",
)
# Each reason code's explanation: the log stores the code, and the explanation is rebuilt.
EXPLANATIONS: Mapping[str, str] = {
    RUNAWAY_LOOP_TOOL: f"This conversation has already called this tool {CALLS_PER_TOOL} times,"
    " which is the limit. Don't call it again. The other tools still work.",
    RUNAWAY_LOOP_TOTAL: f"This conversation has already made {CALLS_IN_ALL} Tool calls, which is"
    " the limit, so no tool works in it any more. To carry on, start a new conversation.",
    LIMIT_FAILED.reason: LIMIT_FAILED.explanation,
}

SETUP = """
SELECT pg_advisory_xact_lock(hashtext('gateway.tool_calls setup'));

CREATE SCHEMA IF NOT EXISTS gateway;

CREATE TABLE IF NOT EXISTS gateway.tool_calls (
    person       text NOT NULL,
    conversation text NOT NULL,  -- '' for the calls that have none
    tool         text NOT NULL,  -- '' for the count of every call
    calls        integer NOT NULL,
    PRIMARY KEY (person, conversation, tool)
);
"""


def _database_url() -> str:
    return os.environ.get("DATABASE_URL", LOCAL_DATABASE_URL)


def setup() -> None:
    """Create the table that counts each conversation's Tool calls, if missing."""
    with psycopg.connect(_database_url()) as conn:
        conn.execute(SETUP)


async def review(conversation: Conversation, tool: str) -> Deny | None:
    """Count this call, and return the Deny if it is past a limit.

    The count is saved before the call is made. A database error means the call must not be made.
    """
    async with await psycopg.AsyncConnection.connect(
        _database_url(), connect_timeout=CONNECT_TIMEOUT_SECONDS
    ) as conn:
        # The total always goes first, so calls made at once take the row locks in one order.
        total = await _count(conn, conversation, ALL_TOOLS)
        of_tool = await _count(conn, conversation, tool) if tool in LIMITED_TOOLS else 0
    if total > CALLS_IN_ALL:
        return _deny(RUNAWAY_LOOP_TOTAL)
    if of_tool > CALLS_PER_TOOL:
        return _deny(RUNAWAY_LOOP_TOOL)
    return None


async def _count(conn: psycopg.AsyncConnection[Any], conversation: Conversation, tool: str) -> int:
    """Add one call and return the new count. One statement, so calls made at once each get
    their own number."""
    cursor = await conn.execute(
        "INSERT INTO gateway.tool_calls AS t (person, conversation, tool, calls)"
        " VALUES (%s, %s, %s, 1)"
        " ON CONFLICT (person, conversation, tool) DO UPDATE SET calls = t.calls + 1"
        " RETURNING calls",
        (conversation.person, conversation.id or "", tool),
    )
    row = await cursor.fetchone()
    assert row is not None  # an upsert always returns its row
    return row[0]


def _deny(reason: str) -> Deny:
    return Deny(LAYER, reason, EXPLANATIONS[reason])
