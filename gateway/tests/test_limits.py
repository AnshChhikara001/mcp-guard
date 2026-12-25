"""Seam 1: a conversation's Tool calls are counted, and those past the Tool-call limit denied.

The limits are 5 calls each to `convert`, `send_sms` and `send_email`, and 30 calls in all.
"""

from typing import Any

import anyio
import httpx
import psycopg
import pytest
from mcp import Client
from mcp.types import CallToolResult

from conftest import WritableBank, error_message, gateway_client
from mcp_guard.gateway.process import start_gateway
from mcp_guard.gateway.server import CONVERSATION_META_KEY, DECISION_META_KEY

pytestmark = pytest.mark.anyio

CONVERSION = {
    "amount": 100,
    "from_currency": "USD",
    "to_currency": "INR",
    "reference": "Trip",
}


async def call(
    client: Client, conversation: str, tool: str, arguments: dict[str, Any] | None = None
) -> CallToolResult:
    return await client.call_tool(tool, arguments or {}, meta={CONVERSATION_META_KEY: conversation})


def decision_of(result: CallToolResult) -> dict[str, Any]:
    assert result.meta is not None
    return result.meta[DECISION_META_KEY]


async def test_the_sixth_conversion_is_denied_and_other_tools_still_work(
    guarded_bank: WritableBank,
) -> None:
    async with gateway_client(guarded_bank.gateway, "C001") as client:
        made = [await call(client, "l1", "convert", CONVERSION) for _ in range(5)]
        sixth = await call(client, "l1", "convert", CONVERSION)
        accounts = await call(client, "l1", "list_accounts", {"customer_id": "C001"})
        elsewhere = await call(client, "l1-other", "convert", CONVERSION)

    assert [result.is_error for result in made] == [False] * 5
    assert "Denied by the Gateway (runaway_loop_tool)" in error_message(sixth)
    decision = decision_of(sixth)
    assert (decision["decision"], decision["layer"]) == ("deny", "limit")
    assert not accounts.is_error
    assert not elsewhere.is_error
    assert len(guarded_bank.outbound()) == 6


async def test_call_30_is_made_and_call_31_is_denied_whatever_the_tool(
    guarded_bank: WritableBank,
) -> None:
    async with gateway_client(guarded_bank.gateway, "C001") as client:
        for _ in range(29):
            await call(client, "l2", "list_accounts", {"customer_id": "C001"})
        thirtieth = await call(client, "l2", "get_balance", {"account_id": "A001"})
        past = [
            await call(client, "l2", "list_accounts", {"customer_id": "C001"}),
            await call(client, "l2", "convert", CONVERSION),
            await call(client, "l2", "no_such_tool"),
        ]

    assert not thirtieth.is_error
    assert [decision_of(result)["reason"] for result in past] == ["runaway_loop_total"] * 3
    assert "a new conversation" in error_message(past[0])
    assert guarded_bank.outbound() == []


async def test_calls_that_are_denied_count_towards_the_total(guarded_bank: WritableBank) -> None:
    async with gateway_client(guarded_bank.gateway, "C001") as client:
        denied = [
            await call(client, "l3", "get_balance", {"account_id": "A002"}) for _ in range(29)
        ]
        unknown = await call(client, "l3", "no_such_tool")
        own = await call(client, "l3", "get_balance", {"account_id": "A001"})

    assert {decision_of(result)["layer"] for result in denied} == {"cedar"}
    assert decision_of(unknown)["reason"] == "unknown_tool"
    assert decision_of(own)["reason"] == "runaway_loop_total"


@pytest.mark.parametrize(
    ("breaks", "mends"),
    [
        (
            "ALTER TABLE gateway.tool_calls RENAME TO tool_calls_elsewhere",
            "ALTER TABLE gateway.tool_calls_elsewhere RENAME TO tool_calls",
        ),
        (
            "ALTER TABLE gateway.tool_calls ADD CONSTRAINT full_disk CHECK (person = '') NOT VALID",
            "ALTER TABLE gateway.tool_calls DROP CONSTRAINT full_disk",
        ),
    ],
    ids=["cant-be-read", "cant-be-saved"],
)
async def test_when_the_count_cant_be_read_or_saved_the_call_isnt_made(
    guarded_bank: WritableBank, breaks: str, mends: str
) -> None:
    with psycopg.connect(guarded_bank.database_url, autocommit=True) as admin:
        async with gateway_client(guarded_bank.gateway, "C001") as client:
            admin.execute(breaks)  # pyright: ignore[reportArgumentType, reportCallIssue]
            try:
                converted = await call(client, "l4", "convert", CONVERSION)
            finally:
                admin.execute(mends)  # pyright: ignore[reportArgumentType, reportCallIssue]

    assert "limit_failed" in error_message(converted)
    assert guarded_bank.outbound() == []


async def test_calls_made_at_the_same_time_cant_pass_the_limit(guarded_bank: WritableBank) -> None:
    results: list[CallToolResult] = []

    async def convert_from_a_client_of_its_own() -> None:
        async with gateway_client(guarded_bank.gateway, "C001") as client:
            results.append(await call(client, "l5", "convert", CONVERSION))

    async with anyio.create_task_group() as clients:
        for _ in range(12):
            clients.start_soon(convert_from_a_client_of_its_own)

    assert sorted(result.is_error or False for result in results) == [False] * 5 + [True] * 7
    assert len(guarded_bank.outbound()) == 5


async def test_calls_made_at_the_same_time_cant_pass_the_total(guarded_bank: WritableBank) -> None:
    results: list[CallToolResult] = []

    async def look_from_a_client_of_its_own() -> None:
        async with gateway_client(guarded_bank.gateway, "C001") as client:
            results.append(await call(client, "l10", "list_accounts", {"customer_id": "C001"}))

    async with gateway_client(guarded_bank.gateway, "C001") as client:
        for _ in range(28):
            await call(client, "l10", "list_accounts", {"customer_id": "C001"})
    async with anyio.create_task_group() as clients:
        for _ in range(6):
            clients.start_soon(look_from_a_client_of_its_own)

    assert sorted(result.is_error or False for result in results) == [False] * 2 + [True] * 4


async def test_the_count_survives_a_gateway_restart(guarded_bank: WritableBank) -> None:
    async with gateway_client(guarded_bank.gateway, "C001") as client:
        for _ in range(5):
            await call(client, "l6", "convert", CONVERSION)
    with start_gateway(guarded_bank.database_url) as restarted:
        async with gateway_client(restarted, "C001") as client:
            sixth = await call(client, "l6", "convert", CONVERSION)

    assert decision_of(sixth)["reason"] == "runaway_loop_tool"


async def test_a_hold_counts_once_even_when_a_supervisor_approves_it(
    guarded_bank: WritableBank,
) -> None:
    message = {"subject": "Your request", "body": "Here you are."}
    outside = {**message, "to": "someone@elsewhere.example"}
    inside = {**message, "to": "ananya.iyer84@example.com"}
    async with gateway_client(guarded_bank.gateway, "S002") as client:
        held = await call(client, "l7", "send_email", outside)
        reference = error_message(held).split("reference ")[1].split(" ")[0]
        login = httpx.post(f"{guarded_bank.gateway.base_url}/demo/login", json={"person": "S004"})
        approved = httpx.post(
            f"{guarded_bank.gateway.base_url}/holds/{reference}/approve",
            headers={"Authorization": f"Bearer {login.json()['ui_token']}"},
            timeout=30,
        )
        next_four = [await call(client, "l7", "send_email", inside) for _ in range(4)]
        sixth = await call(client, "l7", "send_email", inside)

    assert approved.json()["outcome"] == "done"
    assert [result.is_error for result in next_four] == [False] * 4
    assert decision_of(sixth)["reason"] == "runaway_loop_tool"


async def test_the_limit_alone_can_be_switched_off(guarded_bank: WritableBank) -> None:
    config = {"GATEWAY_TOOL_CALL_LIMIT": "off"}
    with start_gateway(guarded_bank.database_url, config) as gateway:
        async with gateway_client(gateway, "C001") as client:
            conversions = [await call(client, "l8", "convert", CONVERSION) for _ in range(6)]
            not_theirs = await call(client, "l8", "get_balance", {"account_id": "A002"})
        layers = httpx.get(f"{gateway.base_url}/layers").json()

    assert [result.is_error for result in conversions] == [False] * 6
    assert decision_of(not_theirs)["layer"] == "cedar"
    assert [layer["id"] for layer in layers] == ["redact", "cedar", "hold", "taint"]


async def test_with_the_defences_off_there_is_no_limit(writable_bank: WritableBank) -> None:
    async with gateway_client(writable_bank.gateway, "C001") as client:
        conversions = [await call(client, "l9", "convert", CONVERSION) for _ in range(31)]

    assert [result.is_error for result in conversions] == [False] * 31
