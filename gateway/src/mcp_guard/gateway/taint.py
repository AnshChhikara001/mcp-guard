"""Taint: holds the calls that could leak what a conversation read, once it read untrusted text.

ADR 0007 says why it holds no more than that. A leak needs three things: untrusted text that asks
for it, private data, and a way to send it. A conversation is tainted from the first call to a
tool in UNTRUSTED, for the rest of its life. The Gateway also keeps which Customers' data the
conversation has read. While it is tainted, review() holds:

- a message, if the conversation has read data of any Customer but the recipient;
- a `convert`, if it has read any Customer's data, because the vendor is an outsider.

Every other call works as before.

review() saves what a call will bring into the conversation before the call is made, so before
the Agent gets its result. Saving it afterwards would leave a refund paid whose result must be
withheld when the save fails; this way the call just isn't made. A call that then gets no answer
still counts, which can only hold more.

The state lives in Postgres, in `gateway.taint`, per Person and conversation, so it survives a
Gateway restart. Calls with neither a conversation nor an MCP session share one state per Person:
if they had none, such a client would have no Taint at all. Nothing clears the state, not even an
approved Hold. With Taint off nothing is saved, so what a conversation read then never counts.
"""

import os
from collections.abc import Mapping
from typing import Any

import psycopg

from mcp_guard.gateway import holds, permissions
from mcp_guard.gateway.decisions import Allow, Decision, Deny, Hold
from mcp_guard.gateway.pseudonyms import Conversation

LOCAL_DATABASE_URL = "postgresql://mcpguard:mcpguard@localhost:5432/mcpguard"
CONNECT_TIMEOUT_SECONDS = 5
LAYER = "taint"
LAYER_NAME = "Taint"

UNTRUSTED = frozenset({"get_ticket", "list_tickets", "convert"})  # their answers taint
MESSAGES = frozenset({"send_email", "send_sms"})

TAINTED_MESSAGE = "tainted_message"
TAINTED_CONVERSION = "tainted_conversion"
TAINT_FAILED = Deny(
    LAYER,
    "taint_failed",
    "The Gateway couldn't read or save what this conversation has read, so it didn't make the"
    " call.",
)
# Each reason code's explanation: the log stores the code, and the explanation is rebuilt.
EXPLANATIONS: Mapping[str, str] = {
    TAINTED_MESSAGE: "This conversation has read text from outside the bank and the data of a"
    " Customer who isn't the recipient, so the message needs a Supervisor's approval. To avoid"
    " this, use a new conversation for each Customer.",
    TAINTED_CONVERSION: "This conversation has read text from outside the bank and a Customer's"
    " data, which a conversion could pass on to the outside vendor, so it needs a Supervisor's"
    " approval. To avoid this, use a new conversation for each Customer, and one for conversions.",
    TAINT_FAILED.reason: TAINT_FAILED.explanation,
}

SETUP = """
SELECT pg_advisory_xact_lock(hashtext('gateway.taint setup'));

CREATE SCHEMA IF NOT EXISTS gateway;

CREATE TABLE IF NOT EXISTS gateway.taint (
    person         text NOT NULL,
    conversation   text NOT NULL,  -- '' for the calls that have none
    tainted        boolean NOT NULL,
    customers_read text[] NOT NULL,
    PRIMARY KEY (person, conversation)
);
"""


def _database_url() -> str:
    return os.environ.get("DATABASE_URL", LOCAL_DATABASE_URL)


def setup() -> None:
    """Create the table that keeps each conversation's Taint, if missing."""
    with psycopg.connect(_database_url()) as conn:
        conn.execute(SETUP)


async def review(
    conversation: Conversation,
    tool: str,
    arguments: Mapping[str, object] | None,
    allowed: Allow,
) -> Decision:
    """The Decision on a call every other check allows: `allowed`, or a Hold if it could leak.

    `arguments` are the real ones, with Pseudonyms restored. A database error means the call
    must not be made.
    """
    customer = await permissions.customer_of(tool, arguments)
    async with await psycopg.AsyncConnection.connect(
        _database_url(), connect_timeout=CONNECT_TIMEOUT_SECONDS
    ) as conn:
        tainted, customers_read = await _state(conn, conversation)
        if tainted and tool in MESSAGES and customers_read - {customer}:
            return _hold(TAINTED_MESSAGE)
        if tainted and tool == "convert" and customers_read:
            return _hold(TAINTED_CONVERSION)
        # Any tool but a message that touches a Customer counts as reading their data, so a new
        # tool does until someone decides otherwise.
        read = [] if customer is None or tool in MESSAGES else [customer]
        if tool in UNTRUSTED or read:
            await _remember(conn, conversation, tool in UNTRUSTED, read)
    return allowed


def _hold(reason: str) -> Hold:
    return Hold(LAYER, reason, EXPLANATIONS[reason], holds.new_reference())


async def _state(
    conn: psycopg.AsyncConnection[Any], conversation: Conversation
) -> tuple[bool, set[str]]:
    """Whether the conversation is tainted, and the Customers whose data it has read."""
    cursor = await conn.execute(
        "SELECT tainted, customers_read FROM gateway.taint WHERE person = %s AND conversation = %s",
        (conversation.person, conversation.id or ""),
    )
    row = await cursor.fetchone()
    return (False, set()) if row is None else (row[0], set(row[1]))


async def _remember(
    conn: psycopg.AsyncConnection[Any],
    conversation: Conversation,
    tainted: bool,
    read: list[str],
) -> None:
    """Add to the conversation's state. One statement, so calls made at once lose nothing."""
    await conn.execute(
        "INSERT INTO gateway.taint AS t (person, conversation, tainted, customers_read)"
        " VALUES (%s, %s, %s, %s)"
        " ON CONFLICT (person, conversation) DO UPDATE SET"
        " tainted = t.tainted OR excluded.tainted,"
        " customers_read = ARRAY("
        "SELECT DISTINCT unnest(t.customers_read || excluded.customers_read))",
        (conversation.person, conversation.id or "", tainted, read),
    )
