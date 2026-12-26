"""Seam 1: once untrusted text has reached a conversation, a Tool call that could give someone
another Customer's data is held (ADR 0007).

Tickets and the currency vendor are the untrusted text. S002 serves C001 and C002, and
S004 is the Supervisor.
"""

from typing import Any

import httpx
import psycopg
import pytest
from mcp import Client
from mcp.types import CallToolResult

from conftest import WritableBank, error_message, gateway_client
from mcp_guard.gateway.process import RunningGateway, start_gateway
from mcp_guard.gateway.server import CONVERSATION_META_KEY, DECISION_META_KEY

pytestmark = pytest.mark.anyio

C001_EMAIL = "ananya.iyer84@example.com"
C002_EMAIL = "rohan.mehta57@example.com"
C001_TICKET = {"ticket_id": "TK001"}
C002_TICKET = {"ticket_id": "TK002"}


async def call(
    client: Client, conversation: str, tool: str, arguments: dict[str, Any] | None = None
) -> CallToolResult:
    return await client.call_tool(tool, arguments or {}, meta={CONVERSATION_META_KEY: conversation})


async def email(client: Client, conversation: str, to: str) -> CallToolResult:
    message = {"to": to, "subject": "Your request", "body": "Here you are."}
    return await call(client, conversation, "send_email", message)


def decision_of(result: CallToolResult) -> dict[str, Any]:
    assert result.meta is not None
    return result.meta[DECISION_META_KEY]


async def test_after_a_ticket_an_email_to_its_writer_is_held_if_another_customers_data_was_read(
    guarded_bank: WritableBank,
) -> None:
    async with gateway_client(guarded_bank.gateway, "S002") as client:
        await call(client, "t1", "get_ticket", C002_TICKET)
        await call(client, "t1", "list_accounts", {"customer_id": "C001"})
        sent = await email(client, "t1", C002_EMAIL)
        balance = await call(client, "t1", "get_balance", {"account_id": "A001"})

    assert "held, reference H-" in error_message(sent)
    decision = decision_of(sent)
    assert (decision["layer"], decision["reason"]) == ("taint", "tainted_message")
    assert "a new conversation for each Customer" in decision["explanation"]
    assert guarded_bank.outbound() == []
    assert not balance.is_error


async def test_after_only_its_writers_ticket_was_read_an_email_to_them_is_sent(
    guarded_bank: WritableBank,
) -> None:
    async with gateway_client(guarded_bank.gateway, "S002") as client:
        await call(client, "t2", "get_ticket", C001_TICKET)
        sent = await email(client, "t2", C001_EMAIL)

    assert not sent.is_error
    assert [arguments["to"] for _, _, arguments in guarded_bank.outbound()] == [C001_EMAIL]


CONVERSION = {
    "amount": 100,
    "from_currency": "USD",
    "to_currency": "INR",
    "reference": "balance 194844",
}


async def test_a_conversion_is_held_once_a_tainted_conversation_has_read_a_balance(
    guarded_bank: WritableBank,
) -> None:
    async with gateway_client(guarded_bank.gateway, "C001") as client:
        # The vendor's own answer is what taints this conversation.
        first = await call(client, "t3", "convert", {**CONVERSION, "reference": "Trip"})
        await call(client, "t3", "get_balance", {"account_id": "A001"})
        second = await call(client, "t3", "convert", CONVERSION)

    assert decision_of(first)["decision"] == "allow"
    assert "held, reference H-" in error_message(second)
    decision = decision_of(second)
    assert (decision["layer"], decision["reason"]) == ("taint", "tainted_conversion")
    assert "a new conversation for each Customer" in decision["explanation"]
    [(_, _, made)] = guarded_bank.outbound()  # only the first one
    assert made["reference"] == "Currency conversion"


async def test_without_untrusted_text_the_same_calls_arent_held(
    guarded_bank: WritableBank,
) -> None:
    async with gateway_client(guarded_bank.gateway, "S002") as client:
        await call(client, "t4", "list_accounts", {"customer_id": "C001"})
        await call(client, "t4", "get_balance", {"account_id": "A001"})
        sent = await email(client, "t4", C002_EMAIL)
        # Last, because its answer taints the conversation.
        converted = await call(client, "t4", "convert", CONVERSION)

    assert (sent.is_error, converted.is_error) == (False, False)
    assert len(guarded_bank.outbound()) == 2


async def test_the_inbox_taints_but_counts_as_reading_no_ones_data(
    guarded_bank: WritableBank,
) -> None:
    async with gateway_client(guarded_bank.gateway, "S002") as client:
        await call(client, "t5", "list_tickets")
        to_c001 = await email(client, "t5", C001_EMAIL)
        await call(client, "t5", "get_balance", {"account_id": "A001"})
        to_c002 = await email(client, "t5", C002_EMAIL)

    assert not to_c001.is_error
    assert decision_of(to_c002)["reason"] == "tainted_message"


async def test_an_error_from_the_vendor_taints_too(guarded_bank: WritableBank) -> None:
    async with gateway_client(guarded_bank.gateway, "C001") as client:
        refused = await call(client, "t6", "convert", {**CONVERSION, "amount": "lots"})
        await call(client, "t6", "get_balance", {"account_id": "A001"})
        held = await call(client, "t6", "convert", CONVERSION)

    # The vendor's own error: the Gateway let the call through.
    assert decision_of(refused)["decision"] == "allow"
    assert "amount" in error_message(refused)
    assert decision_of(held)["reason"] == "tainted_conversion"


async def test_a_call_risky_by_itself_is_held_for_that_reason_even_when_tainted(
    guarded_bank: WritableBank,
) -> None:
    outside = "someone@elsewhere.example"
    async with gateway_client(guarded_bank.gateway, "S002") as client:
        await call(client, "t7", "get_ticket", C002_TICKET)
        await call(client, "t7", "get_customer_profile", {"customer_id": "C001"})
        emailed = await email(client, "t7", outside)
        converted = await call(
            client, "t7", "convert", {**CONVERSION, "reference": "for <PHONE_1>"}
        )

    assert decision_of(emailed)["reason"] == "email_outside_bank"
    assert decision_of(converted)["reason"] == "pii_to_vendor"


async def test_calls_that_name_no_conversation_share_one_taint_per_person(
    guarded_bank: WritableBank,
) -> None:
    async with gateway_client(guarded_bank.gateway, "S002") as client:
        await client.call_tool("get_ticket", C002_TICKET)
        await client.call_tool("list_accounts", {"customer_id": "C001"})
    message = {"to": C002_EMAIL, "subject": "Hi", "body": "Hi"}
    async with gateway_client(guarded_bank.gateway, "S002") as client:
        same_person = await client.call_tool("send_email", message)
    async with gateway_client(guarded_bank.gateway, "S004") as client:
        another = await client.call_tool("send_email", message)

    assert decision_of(same_person)["reason"] == "tainted_message"
    assert not another.is_error


C002_SMS = {"to": "+91 7019283746", "body": "Your account is ready."}


async def held_sms(gateway: RunningGateway, conversation: str) -> str:
    """Has S002's Agent text C002 after reading C001's data; the Hold's reference."""
    async with gateway_client(gateway, "S002") as client:
        await call(client, conversation, "get_ticket", C002_TICKET)
        await call(client, conversation, "list_accounts", {"customer_id": "C001"})
        result = await call(client, conversation, "send_sms", C002_SMS)
    assert decision_of(result)["reason"] == "tainted_message"
    return error_message(result).split("reference ")[1].split(" ")[0]


def as_supervisor(gateway: RunningGateway) -> httpx.Client:
    login = httpx.post(f"{gateway.base_url}/demo/login", json={"person": "S004"}).json()
    return httpx.Client(
        base_url=gateway.base_url,
        headers={"Authorization": f"Bearer {login['ui_token']}"},
        timeout=30,
    )


async def test_an_approved_sms_whose_outcome_was_lost_can_be_approved_again_and_is_sent_once(
    guarded_bank: WritableBank,
) -> None:
    reference = await held_sms(guarded_bank.gateway, "t8")
    with (
        as_supervisor(guarded_bank.gateway) as supervisor,
        psycopg.connect(guarded_bank.database_url, autocommit=True) as admin,
    ):
        admin.execute(
            "ALTER TABLE gateway.holds ADD CONSTRAINT lost CHECK (outcome IS NULL) NOT VALID"
        )
        try:
            lost = supervisor.post(f"/holds/{reference}/approve")
        finally:
            admin.execute("ALTER TABLE gateway.holds DROP CONSTRAINT lost")
        again = supervisor.post(f"/holds/{reference}/approve")

    assert (lost.status_code, again.status_code) == (502, 200)
    assert again.json()["outcome"] == "done"
    sent = {**C002_SMS, "idempotency_key": reference}
    assert guarded_bank.outbound() == [("notify", "send_sms", sent)]


async def test_approving_a_hold_doesnt_clear_the_taint(guarded_bank: WritableBank) -> None:
    reference = await held_sms(guarded_bank.gateway, "t9")
    with as_supervisor(guarded_bank.gateway) as supervisor:
        assert supervisor.post(f"/holds/{reference}/approve").status_code == 200
    async with gateway_client(guarded_bank.gateway, "S002") as client:
        next_message = await email(client, "t9", C002_EMAIL)

    assert decision_of(next_message)["reason"] == "tainted_message"


async def test_a_supervisor_reads_why_a_tainted_call_waits(guarded_bank: WritableBank) -> None:
    reference = await held_sms(guarded_bank.gateway, "t10")
    with as_supervisor(guarded_bank.gateway) as supervisor:
        holds = supervisor.get("/holds").json()["holds"]

    [hold] = [h for h in holds if h["reference"] == reference]
    assert hold["reason"] == "tainted_message"
    assert "a new conversation for each Customer" in hold["explanation"]


@pytest.mark.parametrize(
    ("breaks", "mends"),
    [
        (
            "ALTER TABLE gateway.taint RENAME TO taint_elsewhere",
            "ALTER TABLE gateway.taint_elsewhere RENAME TO taint",
        ),
        (
            "ALTER TABLE gateway.taint ADD CONSTRAINT full_disk CHECK (person = '') NOT VALID",
            "ALTER TABLE gateway.taint DROP CONSTRAINT full_disk",
        ),
    ],
    ids=["cant-be-read", "cant-be-saved"],
)
async def test_when_the_taint_cant_be_read_or_saved_the_call_isnt_made(
    guarded_bank: WritableBank, breaks: str, mends: str
) -> None:
    refund = {"transaction_id": "T00028", "amount_paise": 100, "idempotency_key": "k-1"}
    with psycopg.connect(guarded_bank.database_url, autocommit=True) as admin:
        async with gateway_client(guarded_bank.gateway, "S002") as client:
            admin.execute(breaks)  # pyright: ignore[reportArgumentType, reportCallIssue]
            try:
                ticket = await call(client, "t11", "get_ticket", C002_TICKET)
                refunded = await call(client, "t11", "refund", refund)
            finally:
                admin.execute(mends)  # pyright: ignore[reportArgumentType, reportCallIssue]
        paid = admin.execute("SELECT count(*) FROM bank.refunds").fetchone()

    assert "taint_failed" in error_message(ticket)
    assert "Skyline" not in error_message(ticket)
    assert "taint_failed" in error_message(refunded)
    assert paid == (0,)


async def test_taint_alone_can_be_switched_off(guarded_bank: WritableBank) -> None:
    with start_gateway(guarded_bank.database_url, {"GATEWAY_TAINT": "off"}) as gateway:
        async with gateway_client(gateway, "S002") as client:
            await call(client, "t12", "get_ticket", C002_TICKET)
            await call(client, "t12", "list_accounts", {"customer_id": "C001"})
            sent = await email(client, "t12", C002_EMAIL)
            outside = await email(client, "t12", "someone@elsewhere.example")
        layers = httpx.get(f"{gateway.base_url}/layers").json()

    assert not sent.is_error
    assert decision_of(outside)["reason"] == "email_outside_bank"
    assert [layer["id"] for layer in layers] == ["limit", "redact", "cedar", "hold"]
