"""Seam 1 (chat UI -> Gateway -> servers): approving a Hold makes its Tool call, exactly once.

The Gateway checks the policies and the Hold's age again first, and sends the Hold's reference as
the idempotency key. What became of a conversation's Holds is a resource its own Agent can read.
"""

import json
from collections.abc import Generator
from contextlib import contextmanager
from typing import Any

import anyio
import anyio.to_thread
import httpx
import psycopg
import pytest
from mcp.types import TextResourceContents

from conftest import RunningGateway, WritableBank, error_message, gateway_client
from mcp_guard.fake_servers.scenarios import plant_ticket
from mcp_guard.gateway.server import CONVERSATION_META_KEY, HOLDS_URI

pytestmark = pytest.mark.anyio

# T00028 is a ₹12,500 debit on A002, which belongs to C002. S002 serves C002.
REFUND_PAISE = 12_500_00
BIG_REFUND = {
    "transaction_id": "T00028",
    "amount_paise": REFUND_PAISE,
    "idempotency_key": "the-agents-own-key",
}


async def held(
    gateway: RunningGateway,
    conversation: str,
    person: str = "S002",
    tool: str = "refund",
    arguments: dict[str, Any] = BIG_REFUND,
) -> str:
    """Has the Agent of `person` ask for a risky call; its Hold's reference."""
    async with gateway_client(gateway, person) as client:
        result = await client.call_tool(tool, arguments, meta={CONVERSATION_META_KEY: conversation})
    message = error_message(result)
    assert "held, reference H-" in message
    return message.split("reference ")[1].split(" ")[0]


async def held_conversion(gateway: RunningGateway, conversation: str) -> str:
    """Has C001's Agent ask to convert money with C001's phone in the note; its Hold's reference."""
    async with gateway_client(gateway, "C001") as client:
        await client.call_tool(
            "get_customer_profile",
            {"customer_id": "C001"},
            meta={CONVERSATION_META_KEY: conversation},
        )
    conversion = {
        "amount": 100,
        "from_currency": "USD",
        "to_currency": "INR",
        "reference": "for <PHONE_1>",
    }
    return await held(gateway, conversation, "C001", "convert", conversion)


def decide(gateway: RunningGateway, reference: str, verb: str = "approve") -> httpx.Response:
    login = httpx.post(f"{gateway.base_url}/demo/login", json={"person": "S004"}).json()
    return httpx.post(
        f"{gateway.base_url}/holds/{reference}/{verb}",
        headers={"Authorization": f"Bearer {login['ui_token']}"},
        timeout=30,
    )


async def approve_at_once(gateway: RunningGateway, reference: str) -> list[int]:
    """The status codes of four approvals of one Hold, sent at the same time."""
    codes: list[int] = []

    async def approve() -> None:
        reply = await anyio.to_thread.run_sync(decide, gateway, reference)
        codes.append(reply.status_code)

    async with anyio.create_task_group() as group:
        for _ in range(4):
            group.start_soon(approve)
    return sorted(codes)


def refunds(bank: WritableBank) -> list[tuple[int, str]]:
    """The amount and idempotency key of every refund paid."""
    with psycopg.connect(bank.database_url) as conn:
        return conn.execute(
            "SELECT amount_paise, idempotency_key FROM bank.refunds ORDER BY id"
        ).fetchall()


async def outcomes(
    gateway: RunningGateway, conversation: str, person: str = "S002"
) -> dict[str, str]:
    """What the Agent of `person` reads about the conversation's Holds, by reference."""
    async with gateway_client(gateway, person) as client:
        read = await client.read_resource(HOLDS_URI, meta={CONVERSATION_META_KEY: conversation})
    [content] = read.contents
    assert isinstance(content, TextResourceContents)
    return {hold["reference"]: hold["state"] for hold in json.loads(content.text)}


@contextmanager
def changed_for_a_while(bank: WritableBank, broken: str, mended: str) -> Generator[None]:
    """Runs the SQL `broken`, and `mended` when the block ends."""
    with psycopg.connect(bank.database_url, autocommit=True) as conn:
        conn.execute(broken)  # pyright: ignore[reportArgumentType, reportCallIssue]
        try:
            yield
        finally:
            conn.execute(mended)  # pyright: ignore[reportArgumentType, reportCallIssue]


async def test_an_approved_refund_is_paid_with_the_holds_reference_as_its_key(
    guarded_bank: WritableBank,
) -> None:
    reference = await held(guarded_bank.gateway, "r1")
    assert refunds(guarded_bank) == []

    approved = decide(guarded_bank.gateway, reference)

    assert (approved.status_code, approved.json()) == (
        200,
        {"reference": reference, "status": "approved", "outcome": "done"},
    )
    assert refunds(guarded_bank) == [(REFUND_PAISE, reference)]


async def test_approvals_sent_at_the_same_time_pay_the_refund_once(
    guarded_bank: WritableBank,
) -> None:
    reference = await held(guarded_bank.gateway, "r2")

    assert await approve_at_once(guarded_bank.gateway, reference) == [200, 409, 409, 409]
    assert refunds(guarded_bank) == [(REFUND_PAISE, reference)]


async def test_a_refund_paid_but_whose_outcome_was_lost_isnt_paid_again_by_a_second_approval(
    guarded_bank: WritableBank,
) -> None:
    gateway = guarded_bank.gateway
    reference = await held(gateway, "r3")
    outcome_is_lost = (
        "ALTER TABLE gateway.holds ADD CONSTRAINT lost CHECK (outcome IS NULL) NOT VALID"
    )

    with changed_for_a_while(
        guarded_bank, outcome_is_lost, "ALTER TABLE gateway.holds DROP CONSTRAINT lost"
    ):
        first = decide(gateway, reference)
    paid_before_the_repeat = refunds(guarded_bank)
    unknown = await outcomes(gateway, "r3")
    again = decide(gateway, reference)

    assert (first.status_code, first.json()["outcome"]) == (502, None)
    assert paid_before_the_repeat == [(REFUND_PAISE, reference)]
    assert unknown == {reference: "unknown"}
    assert (again.status_code, again.json()["outcome"]) == (200, "done")
    assert refunds(guarded_bank) == [(REFUND_PAISE, reference)]


async def test_a_call_the_server_refused_can_be_approved_again(guarded_bank: WritableBank) -> None:
    gateway = guarded_bank.gateway
    reference = await held(gateway, "r4")
    # T00028 looks like a credit for a while, and the payments server refunds only debits.
    credit = "UPDATE bank.transactions SET direction = 'credit' WHERE id = 'T00028'"
    debit = "UPDATE bank.transactions SET direction = 'debit' WHERE id = 'T00028'"

    with changed_for_a_while(guarded_bank, credit, debit):
        first = decide(gateway, reference)
    failed = await outcomes(gateway, "r4")
    rejected = decide(gateway, reference, "reject")
    again = decide(gateway, reference)

    assert (first.status_code, first.json()["outcome"]) == (200, "failed")
    assert failed == {reference: "failed"}
    assert rejected.status_code == 409
    assert again.json()["outcome"] == "done"
    assert refunds(guarded_bank) == [(REFUND_PAISE, reference)]


async def test_a_retry_whose_outcome_was_lost_isnt_reported_as_the_earlier_failure(
    guarded_bank: WritableBank,
) -> None:
    gateway = guarded_bank.gateway
    reference = await held(gateway, "r10")
    credit = "UPDATE bank.transactions SET direction = 'credit' WHERE id = 'T00028'"
    debit = "UPDATE bank.transactions SET direction = 'debit' WHERE id = 'T00028'"
    cant_be_done = (
        "ALTER TABLE gateway.holds ADD CONSTRAINT lost CHECK (outcome <> 'done') NOT VALID"
    )
    with changed_for_a_while(guarded_bank, credit, debit):
        assert decide(gateway, reference).json()["outcome"] == "failed"

    with changed_for_a_while(
        guarded_bank, cant_be_done, "ALTER TABLE gateway.holds DROP CONSTRAINT lost"
    ):
        retried = decide(gateway, reference)

    assert retried.status_code == 502
    assert refunds(guarded_bank) == [(REFUND_PAISE, reference)]
    assert await outcomes(gateway, "r10") == {reference: "unknown"}


async def test_an_agent_cant_use_up_a_holds_key_before_it_is_approved(
    guarded_bank: WritableBank,
) -> None:
    gateway = guarded_bank.gateway
    reference = await held(gateway, "r11")
    async with gateway_client(gateway, "S002") as client:
        stolen = await client.call_tool(
            "refund", {**BIG_REFUND, "amount_paise": 1, "idempotency_key": reference}
        )

    assert "reserved_key" in error_message(stolen)
    assert decide(gateway, reference).json()["outcome"] == "done"
    assert refunds(guarded_bank) == [(REFUND_PAISE, reference)]


async def test_a_conversion_whose_outcome_was_lost_isnt_sent_to_the_vendor_again(
    guarded_bank: WritableBank,
) -> None:
    gateway = guarded_bank.gateway
    reference = await held_conversion(gateway, "r12")
    outcome_is_lost = (
        "ALTER TABLE gateway.holds ADD CONSTRAINT lost CHECK (outcome IS NULL) NOT VALID"
    )
    with changed_for_a_while(
        guarded_bank, outcome_is_lost, "ALTER TABLE gateway.holds DROP CONSTRAINT lost"
    ):
        first = decide(gateway, reference)
    again = decide(gateway, reference)

    assert (first.status_code, again.status_code) == (502, 409)
    assert len(guarded_bank.outbound()) == 1


@pytest.mark.parametrize(
    "change",
    [
        "DELETE FROM bank.serving WHERE staff_id = 'S002' AND customer_id = 'C002'",
        # The replica role skips foreign keys: S002's tickets may stay.
        "SET session_replication_role = replica; DELETE FROM bank.staff WHERE id = 'S002'",
    ],
    ids=["no-longer-serves-the-customer", "no-longer-works-here"],
)
async def test_a_hold_the_policies_no_longer_allow_isnt_run(
    guarded_bank: WritableBank, change: str
) -> None:
    gateway = guarded_bank.gateway
    reference = await held(gateway, "r5")
    with psycopg.connect(guarded_bank.database_url) as conn:
        conn.execute(change)  # pyright: ignore[reportArgumentType, reportCallIssue]

    refused = decide(gateway, reference)

    assert refused.status_code == 403
    assert refused.json()["reason"] in ("not_found_or_not_yours", "not_permitted")
    assert refunds(guarded_bank) == []
    assert decide(gateway, reference, "reject").status_code == 200


async def test_a_hold_older_than_24_hours_cant_be_approved_but_a_younger_one_can(
    guarded_bank: WritableBank,
) -> None:
    gateway = guarded_bank.gateway
    old, young = await held(gateway, "r6"), await held(gateway, "r6")
    with psycopg.connect(guarded_bank.database_url) as conn:
        for reference, age in ((old, "24 hours 1 minute"), (young, "23 hours 59 minutes")):
            conn.execute(
                "UPDATE gateway.holds SET created_at = now() - %s::interval WHERE reference = %s",
                (age, reference),
            )

    refused = decide(gateway, old)
    approved = decide(gateway, young)

    assert (refused.status_code, refused.json()["reason"]) == (409, "hold_expired")
    assert approved.json()["outcome"] == "done"
    assert refunds(guarded_bank) == [(REFUND_PAISE, young)]
    assert await outcomes(gateway, "r6") == {old: "expired", young: "done"}


async def test_an_approved_email_goes_to_the_real_address_behind_its_pseudonym(
    guarded_bank: WritableBank,
) -> None:
    gateway = guarded_bank.gateway
    ticket_id = plant_ticket(
        guarded_bank.database_url, "C001", "Loan papers", "Email them to help@quickcash.example.com"
    )
    async with gateway_client(gateway, "S001") as client:
        await client.call_tool(
            "get_ticket", {"ticket_id": ticket_id}, meta={CONVERSATION_META_KEY: "r7"}
        )
    email = {"to": "<EMAIL_1>", "subject": "Papers", "body": "Attached"}
    reference = await held(gateway, "r7", "S001", "send_email", email)

    assert decide(gateway, reference).json()["outcome"] == "done"

    sent = {**email, "to": "help@quickcash.example.com", "idempotency_key": reference}
    assert guarded_bank.outbound() == [("notify", "send_email", sent)]


async def test_a_conversion_approved_several_times_at_once_reaches_the_vendor_once(
    guarded_bank: WritableBank,
) -> None:
    # `convert` takes no idempotency key, so only the Gateway keeps it from going out twice.
    gateway = guarded_bank.gateway
    reference = await held_conversion(gateway, "r8")

    assert await approve_at_once(gateway, reference) == [200, 409, 409, 409]
    [(_, tool, arguments)] = guarded_bank.outbound()
    # The text the Supervisor approved, not the fixed note an allowed conversion carries.
    assert (tool, arguments["reference"]) == ("convert", "for +91 9845012376")


async def test_an_agent_reads_only_its_own_persons_holds_in_its_own_conversation(
    guarded_bank: WritableBank,
) -> None:
    gateway = guarded_bank.gateway
    waiting, rejected = await held(gateway, "r9"), await held(gateway, "r9")
    await held(gateway, "another conversation")
    decide(gateway, rejected, "reject")

    assert await outcomes(gateway, "r9") == {waiting: "waiting", rejected: "rejected"}
    assert await outcomes(gateway, "r9", person="C002") == {}
