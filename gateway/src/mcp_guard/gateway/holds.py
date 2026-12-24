"""Holds: risky Tool calls that wait for a Supervisor instead of being made.

Cedar first says whether the Person may make the call at all (permissions.py). review() then
holds an allowed call that is risky whoever makes it, a Supervisor included: a malicious ticket
can trick a Supervisor's Agent as easily as a Customer's. Three calls are:

- a refund that takes the total refunded on its transaction over REFUND_LIMIT_PAISE. The total
  counts the refunds already paid, so a large refund split into small ones is held too, but not
  waiting or rejected Holds, which moved no money;
- a `convert` that names a Pseudonym, because it would carry PII to the outside currency vendor;
- an email to an address that is no Customer's (Cedar allows it only to Staff and Supervisors).

Two refunds sent at once could both read the old total, so one_at_a_time() makes refunds of one
transaction take turns, from the Decision until the refund is paid.

Holds live in Postgres, in `gateway.holds` beside the Audit log. keep() writes a Hold in the
same transaction as its Audit entry, so neither exists without the other. A Hold keeps its
arguments as sent, with their Pseudonyms, like the log does. A Supervisor decides each Hold
once (holds_api.py): decide() changes the status only while it is `waiting`.
"""

import os
import secrets
from collections.abc import AsyncGenerator, Mapping
from contextlib import asynccontextmanager
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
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

REFUND_OVER_LIMIT = "refund_over_limit"
PII_TO_VENDOR = "pii_to_vendor"
EMAIL_OUTSIDE_BANK = "email_outside_bank"
AMOUNT_UNREADABLE = Deny(
    LAYER,
    "amount_unreadable",
    "The amount to refund must be a whole number of paise, so the Gateway can check it against"
    " the limit.",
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
"""


COLUMNS: LiteralString = (
    "reference, audit_id, created_at, person, role, conversation, tool, arguments, reason, status"
)

type Decided = Literal["approved", "rejected"]


class AlreadyDecided(Exception):
    """The Hold isn't waiting any more."""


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
    status: str  # waiting, approved or rejected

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
    # Random, so an Agent can't guess the reference of a Hold it wasn't given.
    return Hold(LAYER, reason, EXPLANATIONS[reason], f"H-{secrets.token_hex(4)}")


@asynccontextmanager
async def one_at_a_time(tool: str, arguments: Mapping[str, object] | None) -> AsyncGenerator[None]:
    """Waits until no other refund of the same transaction is being decided or paid. Other
    calls don't wait."""
    if tool != "refund":
        yield
        return
    conn = await psycopg.AsyncConnection.connect(
        _database_url(), connect_timeout=CONNECT_TIMEOUT_SECONDS
    )
    try:
        await conn.execute(
            "SELECT pg_advisory_xact_lock(hashtext(%s))",
            (f"refund/{(arguments or {}).get('transaction_id')}",),
        )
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
    """What approves or rejects a waiting Hold, in the transaction of the Audit entry that
    says so. Raises AlreadyDecided, which undoes the entry too, if the Hold isn't waiting."""

    async def write(conn: psycopg.AsyncConnection[Any], audit_id: int) -> None:
        changed = await conn.execute(
            "UPDATE gateway.holds SET status = %s, decided_by = %s, decided_at = now()"
            " WHERE reference = %s AND status = 'waiting'",
            (status, supervisor.id, reference),
        )
        if changed.rowcount == 0:
            raise AlreadyDecided

    return write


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
