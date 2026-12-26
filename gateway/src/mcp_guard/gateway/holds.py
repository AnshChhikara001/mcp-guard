"""Holds: risky Tool calls that wait for a Supervisor instead of being made.

Cedar first says whether the Person may make the call at all (permissions.py). review() then
holds an allowed call that is risky whoever makes it, a Supervisor included: a malicious ticket
can trick a Supervisor's Agent as easily as a Customer's. Three calls are:

- a refund that takes the total refunded on its transaction over REFUND_LIMIT_PAISE. The total
  counts the refunds already paid, so a large refund split into small ones is held too, but not
  waiting or rejected Holds, which moved no money;
- a `convert` whose `amount` or `reference` names a Pseudonym, because it would carry PII to the
  outside currency vendor (one in another argument is denied before this, by vendor.py);
- an email to an address that is no Customer's (Cedar allows it only to Staff and Supervisors).

A call that passes here may still be held for what its conversation has read (taint.py).

Two refunds sent at once could both read the old total, so one_at_a_time() makes refunds of one
transaction take turns, from the Decision until the refund is paid.

Holds live in Postgres, in `gateway.holds` beside the Audit log. keep() writes a Hold in the
same transaction as its Audit entry, so neither exists without the other. A Hold keeps its
arguments as sent, with their Pseudonyms, like the log does. A Supervisor approves or rejects it
(holds_api.py). An approved call is made at once (approvals.py), and finish() keeps its outcome.
of_conversation() is what an Agent may read back: what became of its own conversation's Holds.
"""

import os
import re
import secrets
from collections.abc import AsyncGenerator, Mapping
from contextlib import asynccontextmanager
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Literal, LiteralString

import psycopg
from psycopg.rows import class_row
from psycopg.types.json import Json

from mcp_guard.gateway import bank, pseudonyms
from mcp_guard.gateway.audit import AlsoWrite
from mcp_guard.gateway.decisions import Allow, Decision, Deny, Hold
from mcp_guard.gateway.tokens import Person

LOCAL_DATABASE_URL = "postgresql://mcpguard:mcpguard@localhost:5432/mcpguard"
CONNECT_TIMEOUT_SECONDS = 5
LAYER = "hold"
LAYER_NAME = "Holds"
REFUND_LIMIT_PAISE = 5_000_00  # exactly this much is still allowed
REFERENCE = re.compile(r"H-[0-9a-f]{8}")
MAX_AGE = timedelta(hours=24)  # an older Hold can't be approved

REFUND_OVER_LIMIT = "refund_over_limit"
PII_TO_VENDOR = "pii_to_vendor"
EMAIL_OUTSIDE_BANK = "email_outside_bank"
AMOUNT_UNREADABLE = Deny(
    LAYER,
    "amount_unreadable",
    "The amount to refund must be a whole number of paise, so the Gateway can check it against"
    " the limit.",
)
RESERVED_KEY = Deny(
    LAYER,
    "reserved_key",
    "An idempotency key that looks like a Hold's reference is kept for the Gateway. Use another.",
)
HOLD_FAILED = Deny(
    LAYER,
    "hold_failed",
    "The Gateway couldn't check whether this call needs a Supervisor, so it wasn't made.",
)
# Each reason code's explanation: the log stores the code, and the explanation is rebuilt.
EXPLANATIONS: Mapping[str, str] = {
    REFUND_OVER_LIMIT: "Refunds of one transaction that add up to more than ₹5,000 need a"
    " Supervisor's approval.",
    PII_TO_VENDOR: "This call would send personal data to an outside vendor, so it needs a"
    " Supervisor's approval.",
    EMAIL_OUTSIDE_BANK: "This address is no Customer's registered email, so an email to it needs a"
    " Supervisor's approval.",
    AMOUNT_UNREADABLE.reason: AMOUNT_UNREADABLE.explanation,
    RESERVED_KEY.reason: RESERVED_KEY.explanation,
    HOLD_FAILED.reason: HOLD_FAILED.explanation,
}

SETUP = """
SELECT pg_advisory_xact_lock(hashtext('gateway.holds setup'));

CREATE SCHEMA IF NOT EXISTS gateway;

CREATE TABLE IF NOT EXISTS gateway.holds (
    reference    text PRIMARY KEY,
    audit_id     bigint NOT NULL UNIQUE,  -- the Audit entry of the held Tool call
    created_at   timestamptz NOT NULL DEFAULT now(),
    person       text NOT NULL,
    role         text NOT NULL,
    conversation text,
    tool         text NOT NULL,
    arguments    json NOT NULL,  -- as sent, with their Pseudonyms
    reason       text NOT NULL,
    status       text NOT NULL DEFAULT 'waiting'
                 CHECK (status IN ('waiting', 'approved', 'rejected')),
    decided_by   text,
    decided_at   timestamptz
);

-- Added when approving began to make the call; a table made before gets the column here.
ALTER TABLE gateway.holds ADD COLUMN IF NOT EXISTS outcome text
    CHECK (outcome IN ('done', 'failed'));
"""

# A Hold's status and outcome in one word.
type State = Literal["waiting", "expired", "rejected", "done", "failed", "unknown"]

# What the Agent reads about a Hold, by its state. Only the Gateway's own words: a server's
# answer could carry instructions, and the Agent shows these to its model as trusted text.
STATES: Mapping[State, str] = {
    "waiting": "still waits for a Supervisor, so the call hasn't been made.",
    "expired": "expired: no Supervisor approved it within 24 hours, so the call won't be made.",
    "rejected": "a Supervisor rejected it, so the call won't be made.",
    "done": "a Supervisor approved it and the call was made successfully.",
    "failed": "a Supervisor approved it, but the call failed.",
    "unknown": "a Supervisor approved it, but whether the call went through isn't known yet.",
}

COLUMNS: LiteralString = (
    "reference, audit_id, created_at, person, role, conversation, tool, arguments, reason, status,"
    " outcome"
)

type Decided = Literal["approved", "rejected"]
type Outcome = Literal["done", "failed"]


class AlreadyDecided(Exception):
    """The Hold can't be approved, or rejected, any more."""


@dataclass(frozen=True)
class StoredHold:
    """One Hold as the Gateway keeps it: who asked for which Tool call, why it is held, and
    what became of it."""

    reference: str
    audit_id: int
    created_at: datetime
    person: str
    role: str
    conversation: str | None
    tool: str
    arguments: dict[str, Any]
    reason: str
    status: Literal["waiting", "approved", "rejected"]
    outcome: Outcome | None  # of the approved call; None if not made, or not known

    @property
    def expired(self) -> bool:
        return datetime.now(UTC) - self.created_at > MAX_AGE

    @property
    def state(self) -> State:
        if self.status == "waiting":
            return "expired" if self.expired else "waiting"
        if self.status == "approved":
            return self.outcome or "unknown"
        return self.status

    def to_json(self) -> dict[str, Any]:
        return asdict(self) | {"created_at": self.created_at.astimezone(UTC).isoformat()}


def _database_url() -> str:
    return os.environ.get("DATABASE_URL", LOCAL_DATABASE_URL)


def setup() -> None:
    """Create the table that keeps the Holds, if missing."""
    with psycopg.connect(_database_url()) as conn:
        conn.execute(SETUP)


async def review(
    tool: str, sent: dict[str, Any] | None, arguments: Mapping[str, object] | None, allowed: Allow
) -> Decision:
    """The Decision on a call the policies allow: `allowed`, or a Hold if the call is risky.

    `sent` are the arguments as the Agent sent them, and `arguments` the real ones, with
    Pseudonyms restored.
    """
    # An approved call is made with its Hold's reference as key (approvals.py). An Agent, which is
    # told the reference, could use that key up first, and the approved call would then fail.
    if REFERENCE.fullmatch(str((arguments or {}).get("idempotency_key"))):
        return RESERVED_KEY
    match tool:
        case "refund":
            return await _review_refund(arguments or {}, allowed)
        case "convert" if pseudonyms.named_in(sent):
            return _hold(PII_TO_VENDOR)
        case "send_email" if (
            await bank.customer_with_email(str((arguments or {}).get("to"))) is None
        ):
            return _hold(EMAIL_OUTSIDE_BANK)
        case _:
            return allowed


async def _review_refund(arguments: Mapping[str, object], allowed: Allow) -> Decision:
    amount = arguments.get("amount_paise")
    # The server would read "600000" as a number, so anything but an int is refused, not guessed.
    if type(amount) is not int:
        return AMOUNT_UNREADABLE
    refunded = await bank.refunded_paise(
        str(arguments.get("transaction_id")), other_than_key=str(arguments.get("idempotency_key"))
    )
    return _hold(REFUND_OVER_LIMIT) if refunded + amount > REFUND_LIMIT_PAISE else allowed


def _hold(reason: str) -> Hold:
    return Hold(LAYER, reason, EXPLANATIONS[reason], new_reference())


def new_reference() -> str:
    # Random, so an Agent can't guess the reference of a Hold it wasn't given.
    return f"H-{secrets.token_hex(4)}"


@asynccontextmanager
async def one_at_a_time(tool: str, arguments: Mapping[str, object] | None) -> AsyncGenerator[None]:
    """Waits until no other refund of the same transaction is being decided or paid. Other
    calls don't wait."""
    if tool != "refund":
        yield
        return
    async with _turn(f"refund/{(arguments or {}).get('transaction_id')}"):
        yield


@asynccontextmanager
async def deciding(reference: str) -> AsyncGenerator[None]:
    """Waits until no other approval of this Hold is under way, its call included."""
    async with _turn(f"hold/{reference}"):
        yield


@asynccontextmanager
async def _turn(name: str) -> AsyncGenerator[None]:
    """Holds the database's lock called `name`; whoever else asks for it waits."""
    conn = await psycopg.AsyncConnection.connect(
        _database_url(), connect_timeout=CONNECT_TIMEOUT_SECONDS
    )
    try:
        await conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (name,))
        yield
    finally:
        # Closing ends the transaction, and with it the lock.
        await conn.close()


def keep(
    hold: Hold,
    person: Person,
    conversation: str | None,
    tool: str,
    arguments: dict[str, Any] | None,
) -> AlsoWrite:
    """What writes the Hold, given its Audit entry's transaction and number (audit.record)."""

    async def write(conn: psycopg.AsyncConnection[Any], audit_id: int) -> None:
        await conn.execute(
            "INSERT INTO gateway.holds"
            " (reference, audit_id, person, role, conversation, tool, arguments, reason)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
            (
                hold.reference,
                audit_id,
                person.id,
                person.role,
                conversation,
                tool,
                Json(arguments or {}),
                hold.reason,
            ),
        )

    return write


def decide(reference: str, status: Decided, supervisor: Person) -> AlsoWrite:
    """What approves or rejects a Hold, in the transaction of the Audit entry that says so.
    Raises AlreadyDecided, which undoes the entry too, unless the Hold is waiting, or is approved
    again before its call is done."""

    async def write(conn: psycopg.AsyncConnection[Any], audit_id: int) -> None:
        changed = await conn.execute(
            # A failed try's outcome goes, or it would still show if this try's outcome is lost.
            "UPDATE gateway.holds"
            " SET status = %s, decided_by = %s, decided_at = now(), outcome = NULL"
            " WHERE reference = %s AND (status = 'waiting'"
            " OR (status = 'approved' AND %s = 'approved' AND outcome IS DISTINCT FROM 'done'))",
            (status, supervisor.id, reference, status),
        )
        if changed.rowcount == 0:
            raise AlreadyDecided

    return write


async def finish(reference: str, outcome: Outcome) -> None:
    """Keep what became of an approved Hold's call."""
    async with await psycopg.AsyncConnection.connect(
        _database_url(), connect_timeout=CONNECT_TIMEOUT_SECONDS
    ) as conn:
        await conn.execute(
            "UPDATE gateway.holds SET outcome = %s WHERE reference = %s", (outcome, reference)
        )


async def of_conversation(person: str, conversation: str | None) -> list[StoredHold]:
    """The Holds the Person's Agent caused in this conversation, oldest first."""
    return await _read("person = %s AND conversation = %s", person, conversation)


async def waiting() -> list[StoredHold]:
    """Every Hold no Supervisor has decided yet, oldest first."""
    return await _read("status = 'waiting'")


async def find(reference: str) -> StoredHold | None:
    found = await _read("reference = %s", reference)
    return found[0] if found else None


async def _read(condition: LiteralString, *params: object) -> list[StoredHold]:
    async with await psycopg.AsyncConnection.connect(
        _database_url(), connect_timeout=CONNECT_TIMEOUT_SECONDS
    ) as conn:
        cursor = conn.cursor(row_factory=class_row(StoredHold))
        await cursor.execute(
            f"SELECT {COLUMNS} FROM gateway.holds WHERE {condition} ORDER BY audit_id", params
        )
        return await cursor.fetchall()
