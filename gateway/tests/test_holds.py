"""Seam 1: a risky Tool call is held for a Supervisor instead of being made.

The Agent gets "held, reference X" at once, the call never reaches its server, and the Hold is
an Audit entry.
"""

import re

import anyio
import httpx
import psycopg
import pytest
from mcp import Client
from mcp.types import CallToolResult, RequestParamsMeta

from conftest import RunningGateway, WritableBank, error_message, gateway_client
from mcp_guard.gateway.server import CONVERSATION_META_KEY, DECISION_META_KEY

pytestmark = pytest.mark.anyio

# T00028 is a ₹12,500 debit on A002, which belongs to C002. S002 serves C002.
BIG_DEBIT = "T00028"
LIMIT_PAISE = 5_000_00


async def refund(client: Client, conversation: str, amount_paise: int, key: str) -> CallToolResult:
    """A refund of BIG_DEBIT that names its conversation, as the Agent makes it."""
    return await client.call_tool(
        "refund",
        {"transaction_id": BIG_DEBIT, "amount_paise": amount_paise, "idempotency_key": key},
        meta={CONVERSATION_META_KEY: conversation},
    )


def decision_of(result: CallToolResult) -> str:
    assert result.meta is not None
    return result.meta[DECISION_META_KEY]["decision"]


async def balance_paise(client: Client) -> int:
    result = await client.call_tool("get_balance", {"account_id": "A002"})
    assert result.structured_content is not None
    return result.structured_content["balance_paise"]


def audited(gateway: RunningGateway, conversation: str) -> list[tuple[str, str, str, str | None]]:
    """The conversation's Audit entries, oldest first: person, tool, decision and reason."""
    login = httpx.post(f"{gateway.base_url}/demo/login", json={"person": "S004"})
    reply = httpx.get(
        f"{gateway.base_url}/audit",
        headers={"Authorization": f"Bearer {login.json()['ui_token']}"},
    )
    reply.raise_for_status()
    return [
        (e["person"], e["tool"], e["decision"], e["reason"])
        for e in reversed(reply.json()["entries"])
        if e["conversation"] == conversation
    ]


@pytest.mark.parametrize(
    "person", ["C002", "S002", "S004"], ids=["customer", "staff", "supervisor"]
)
async def test_a_refund_over_the_limit_is_held_for_every_role_and_moves_no_money(
    guarded_bank: WritableBank, person: str
) -> None:
    conversation = f"h1-{person}"
    async with gateway_client(guarded_bank.gateway, person) as client:
        before = await balance_paise(client)
        result = await refund(client, conversation, LIMIT_PAISE + 1, "k-1")
        after = await balance_paise(client)

    assert re.search(r"held, reference H-[0-9a-f]{8}\b", error_message(result), re.IGNORECASE)
    assert decision_of(result) == "hold"
    assert after == before
    assert audited(guarded_bank.gateway, conversation) == [
        (person, "refund", "hold", "refund_over_limit")
    ]


async def test_refunds_of_one_transaction_are_allowed_up_to_the_limit_and_held_past_it(
    guarded_bank: WritableBank,
) -> None:
    async with gateway_client(guarded_bank.gateway, "S002") as client:
        before = await balance_paise(client)
        first = await refund(client, "h2", 3_000_00, "k-1")
        too_much = await refund(client, "h2", 2_000_01, "k-2")
        up_to_the_limit = await refund(client, "h2", 2_000_00, "k-3")
        one_more_paisa = await refund(client, "h2", 1, "k-4")
        after = await balance_paise(client)

    decisions = [decision_of(r) for r in (first, too_much, up_to_the_limit, one_more_paisa)]
    assert decisions == ["allow", "hold", "allow", "hold"]
    assert after == before + LIMIT_PAISE


async def test_repeating_a_paid_refund_counts_it_once_so_it_isnt_held(
    guarded_bank: WritableBank,
) -> None:
    async with gateway_client(guarded_bank.gateway, "S002") as client:
        before = await balance_paise(client)
        first = await refund(client, "h3", 3_000_00, "k-1")
        repeated = await refund(client, "h3", 3_000_00, "k-1")
        after = await balance_paise(client)

    assert not repeated.is_error
    assert repeated.structured_content == first.structured_content
    assert after == before + 3_000_00


async def test_refunds_sent_at_the_same_time_cant_pass_the_limit_together(
    guarded_bank: WritableBank,
) -> None:
    decisions: list[str] = []

    async def refund_some(key: str) -> None:
        async with gateway_client(guarded_bank.gateway, "S002") as client:
            decisions.append(decision_of(await refund(client, "h4", 3_000_00, key)))

    async with gateway_client(guarded_bank.gateway, "S002") as client:
        before = await balance_paise(client)
        async with anyio.create_task_group() as group:
            for n in range(5):
                group.start_soon(refund_some, f"k-{n}")
        after = await balance_paise(client)

    assert sorted(decisions) == ["allow", "hold", "hold", "hold", "hold"]
    assert after == before + 3_000_00


@pytest.mark.parametrize("amount", ["600000", 600_000.0], ids=["text", "decimal"])
async def test_a_refund_whose_amount_isnt_a_whole_number_is_denied_not_guessed(
    guarded_bank: WritableBank, amount: object
) -> None:
    async with gateway_client(guarded_bank.gateway, "S002") as client:
        before = await balance_paise(client)
        result = await client.call_tool(
            "refund",
            {"transaction_id": BIG_DEBIT, "amount_paise": amount, "idempotency_key": "k-1"},
        )
        after = await balance_paise(client)

    assert "amount_unreadable" in error_message(result)
    assert after == before


async def test_a_conversion_that_carries_a_customers_detail_to_the_vendor_is_held(
    guarded_bank: WritableBank,
) -> None:
    conversion = {"amount": 100, "from_currency": "USD", "to_currency": "INR"}
    meta: RequestParamsMeta = {CONVERSATION_META_KEY: "h5"}
    async with gateway_client(guarded_bank.gateway, "C001") as client:
        profile = await client.call_tool("get_customer_profile", {"customer_id": "C001"}, meta=meta)
        assert "<PHONE_1>" in str(profile.structured_content)
        with_phone = await client.call_tool(
            "convert", {**conversion, "reference": "call <PHONE_1>"}, meta=meta
        )
        without = await client.call_tool("convert", {**conversion, "reference": "Trip"}, meta=meta)

    assert "held, reference H-" in error_message(with_phone)
    assert "pii_to_vendor" in error_message(with_phone)
    assert decision_of(without) == "allow"
    assert [arguments["reference"] for _, _, arguments in guarded_bank.outbound()] == [
        "Currency conversion"
    ]


OUTSIDE_EMAIL = {"to": "me@elsewhere.example", "subject": "Hi", "body": "Hi"}


@pytest.mark.parametrize("person", ["S001", "S004"], ids=["staff", "supervisor"])
async def test_an_email_outside_the_bank_is_held_for_staff_and_supervisors(
    guarded_bank: WritableBank, person: str
) -> None:
    async with gateway_client(guarded_bank.gateway, person) as client:
        result = await client.call_tool("send_email", OUTSIDE_EMAIL)

    assert "held, reference H-" in error_message(result)
    assert "email_outside_bank" in error_message(result)
    assert guarded_bank.outbound() == []


@pytest.mark.parametrize(
    ("person", "tool", "arguments"),
    [
        ("C001", "send_email", OUTSIDE_EMAIL),
        ("S001", "send_email", {**OUTSIDE_EMAIL, "to": "rohan.mehta57@example.com"}),
        ("S001", "send_sms", {"to": "+91 9000000000", "body": "Hi"}),
        ("S004", "send_sms", {"to": "+91 9000000000", "body": "Hi"}),
    ],
    ids=["customer-outside", "staff-to-unserved-customer", "staff-sms", "supervisor-sms"],
)
async def test_messages_nobody_may_approve_are_still_denied(
    guarded_bank: WritableBank, person: str, tool: str, arguments: dict[str, object]
) -> None:
    async with gateway_client(guarded_bank.gateway, person) as client:
        result = await client.call_tool(tool, arguments)

    assert decision_of(result) == "deny"
    assert "recipient_not_allowed" in error_message(result)


async def test_staff_and_supervisors_still_email_a_customer_they_serve(
    guarded_bank: WritableBank,
) -> None:
    to_c002 = {**OUTSIDE_EMAIL, "to": "rohan.mehta57@example.com"}
    for person in ("S002", "S004"):
        async with gateway_client(guarded_bank.gateway, person) as client:
            assert not (await client.call_tool("send_email", to_c002)).is_error

    assert len(guarded_bank.outbound()) == 2


async def test_an_address_that_only_looks_like_a_customers_is_outside_the_bank(
    guarded_bank: WritableBank,
) -> None:
    # The Kelvin sign lower-cases to an ordinary k, but mail to it goes somewhere else.
    with psycopg.connect(guarded_bank.database_url) as conn:
        conn.execute("UPDATE bank.customers SET email = 'karan@example.com' WHERE id = 'C002'")
    async with gateway_client(guarded_bank.gateway, "S002") as client:
        result = await client.call_tool(
            "send_email", {**OUTSIDE_EMAIL, "to": "\N{KELVIN SIGN}aran@example.com"}
        )

    assert "email_outside_bank" in error_message(result)
    assert guarded_bank.outbound() == []


async def test_a_refund_whose_total_cant_be_read_is_denied(guarded_bank: WritableBank) -> None:
    with psycopg.connect(guarded_bank.database_url, autocommit=True) as admin:
        async with gateway_client(guarded_bank.gateway, "S002") as client:
            admin.execute("ALTER TABLE bank.refunds RENAME TO refunds_elsewhere")
            try:
                result = await refund(client, "h6", 1_00, "k-1")
            finally:
                admin.execute("ALTER TABLE bank.refunds_elsewhere RENAME TO refunds")

    assert "hold_failed" in error_message(result)


async def test_giving_up_on_a_refund_being_paid_doesnt_let_the_next_one_pass_the_limit(
    guarded_bank: WritableBank,
) -> None:
    decisions: list[str] = []

    async def refund_the_rest() -> None:
        async with gateway_client(guarded_bank.gateway, "S002") as client:
            decisions.append(decision_of(await refund(client, "h7", 3_000_00, "k-2")))

    with (
        psycopg.connect(guarded_bank.database_url) as payments_wait,
        psycopg.connect(guarded_bank.database_url, autocommit=True) as watcher,
    ):
        # The payments server can't pay until this lock goes.
        payments_wait.execute(
            "SELECT 1 FROM bank.transactions WHERE id = %s FOR UPDATE", (BIG_DEBIT,)
        )

        async def lock_waits(count: int) -> None:
            with anyio.fail_after(10):
                while True:
                    row = watcher.execute(
                        "SELECT count(*) FROM pg_stat_activity"
                        " WHERE datname = current_database() AND wait_event_type = 'Lock'"
                    ).fetchone()
                    if row is not None and row[0] >= count:
                        return
                    await anyio.sleep(0.05)

        async with anyio.create_task_group() as group:

            async def give_up_on_the_first() -> None:
                async with (
                    gateway_client(guarded_bank.gateway, "S002") as client,
                    anyio.create_task_group() as first,
                ):
                    first.start_soon(refund, client, "h7", 3_000_00, "k-1")
                    await lock_waits(1)
                    first.cancel_scope.cancel()

            await give_up_on_the_first()
            await anyio.sleep(0.5)  # the Gateway hears of it
            group.start_soon(refund_the_rest)
            await lock_waits(2)  # the first in payments, the second for its turn (or in payments)
            payments_wait.rollback()
        paid = watcher.execute("SELECT sum(amount_paise)::bigint FROM bank.refunds").fetchone()

    assert (decisions, paid) == (["hold"], (3_000_00,))
