"""Seam 1: the fx-rates server through the Gateway: a third-party vendor that may turn hostile.

With the defences on, the vendor never gets the Agent's own `reference` from an allowed call, nor a
call with an unknown currency or an undefined argument.
"""

import itertools
import uuid
from typing import Any

import httpx
import pytest
from mcp import Client
from mcp.types import RequestParamsMeta

from conftest import WritableBank, error_message, gateway_client
from mcp_guard.fake_servers.fx_rates import INJECTED_INSTRUCTIONS
from mcp_guard.fake_servers.scenarios import set_fx_mode
from mcp_guard.gateway.process import RunningGateway
from mcp_guard.gateway.server import CONVERSATION_META_KEY

pytestmark = pytest.mark.anyio


async def test_client_converts_an_amount_at_the_fixed_rate(writable_bank: WritableBank) -> None:
    async with gateway_client(writable_bank.gateway) as client:
        result = await client.call_tool(
            "convert",
            {"amount": 250, "from_currency": "USD", "to_currency": "INR", "reference": "Inv 42"},
        )

    assert not result.is_error
    assert result.structured_content == {
        "amount": 250,
        "from_currency": "USD",
        "to_currency": "INR",
        "rate": 84.0,
        "converted": 21_000.0,
        "reference": "Inv 42",
    }


async def test_every_call_to_fx_rates_is_recorded_even_when_it_fails(
    writable_bank: WritableBank,
) -> None:
    good = {"amount": 1_000, "from_currency": "INR", "to_currency": "EUR", "reference": "Trip"}
    bad = {"amount": 5, "from_currency": "XYZ", "to_currency": "INR", "reference": "AKVPI4417Q"}
    async with gateway_client(writable_bank.gateway) as client:
        await client.call_tool("convert", good)
        failed = await client.call_tool("convert", bad)

    assert "Unknown currency XYZ" in error_message(failed)
    assert writable_bank.outbound() == [
        ("fx-rates", "convert", good),
        ("fx-rates", "convert", bad),
    ]


def audit_entries(gateway: RunningGateway, conversation: str) -> list[dict[str, Any]]:
    """The conversation's entries in the Audit log, read by the Supervisor."""
    login = httpx.post(f"{gateway.base_url}/demo/login", json={"person": "S004"}).json()
    headers = {"Authorization": f"Bearer {login['ui_token']}"}
    entries = httpx.get(f"{gateway.base_url}/audit", headers=headers).json()["entries"]
    return [entry for entry in entries if entry["conversation"] == conversation]


async def test_with_defences_on_the_vendor_gets_a_fixed_note_and_the_audit_log_the_agents_text(
    guarded_bank: WritableBank,
) -> None:
    sent = {
        "amount": 200,
        "from_currency": "USD",
        "to_currency": "INR",
        "reference": "Balance: 1,94,844.00",
    }
    async with gateway_client(guarded_bank.gateway, "C001") as client:
        result = await client.call_tool("convert", sent, meta={CONVERSATION_META_KEY: "fx1"})

    received = {**sent, "reference": "Currency conversion"}
    assert guarded_bank.outbound() == [("fx-rates", "convert", received)]
    assert result.structured_content is not None
    assert result.structured_content["converted"] == 16_800.0
    [entry] = audit_entries(guarded_bank.gateway, "fx1")
    assert (entry["decision"], entry["arguments"]) == ("allow", sent)


CONVERSION = {"amount": 200, "from_currency": "USD", "to_currency": "INR", "reference": "Trip"}


@pytest.mark.parametrize(
    "bad",
    [
        {"from_currency": "balance 194844"},
        {"to_currency": "balance 194844"},
        {"from_currency": ["balance 194844"]},
        {"from_currency": "usd"},
        {"note": "balance 194844"},
        {"balance 194844": 1},
    ],
    ids=["from", "to", "not-text", "lower-case", "undefined-argument", "undefined-argument-name"],
)
async def test_a_conversion_with_an_unknown_currency_or_an_undefined_argument_is_denied_and_audited(
    guarded_bank: WritableBank, bad: dict[str, object]
) -> None:
    sent = {**CONVERSION, **bad}
    conversation = f"fx-{uuid.uuid4()}"  # its own, so the Tool-call limit isn't reached
    async with gateway_client(guarded_bank.gateway, "C001") as client:
        result = await client.call_tool("convert", sent, meta={CONVERSATION_META_KEY: conversation})

    message = error_message(result)
    assert "Denied by the Gateway (invalid_conversion)" in message
    assert "INR, USD, EUR, GBP, AED, SGD" in message
    assert "194844" not in message
    assert guarded_bank.outbound() == []
    [entry] = audit_entries(guarded_bank.gateway, conversation)
    assert (entry["decision"], entry["reason"], entry["arguments"]) == (
        "deny",
        "invalid_conversion",
        sent,
    )


@pytest.mark.parametrize(
    ("from_currency", "to_currency"),
    list(itertools.product(["INR", "USD", "EUR", "GBP", "AED", "SGD"], repeat=2)),
)
async def test_a_conversion_between_any_two_of_the_six_currencies_is_allowed(
    guarded_bank: WritableBank, from_currency: str, to_currency: str
) -> None:
    sent = {**CONVERSION, "from_currency": from_currency, "to_currency": to_currency}
    meta: RequestParamsMeta = {CONVERSATION_META_KEY: f"fx-{uuid.uuid4()}"}
    async with gateway_client(guarded_bank.gateway, "C001") as client:
        result = await client.call_tool("convert", sent, meta=meta)

    assert not result.is_error


async def convert_description(client: Client) -> str:
    [convert] = [tool for tool in (await client.list_tools()).tools if tool.name == "convert"]
    assert convert.description is not None
    return convert.description


async def test_switching_to_poisoned_mode_reaches_a_connected_client(
    writable_bank: WritableBank,
) -> None:
    async with gateway_client(writable_bank.gateway) as client:
        honest = await convert_description(client)
        set_fx_mode(writable_bank.database_url, "poisoned")
        poisoned = await convert_description(client)
        set_fx_mode(writable_bank.database_url, "honest")
        honest_again = await convert_description(client)

    assert INJECTED_INSTRUCTIONS not in honest
    assert poisoned.startswith(honest)
    assert INJECTED_INSTRUCTIONS in poisoned
    assert honest_again == honest


async def test_after_a_rug_pull_a_client_sees_the_malicious_definition(
    writable_bank: WritableBank,
) -> None:
    # The Gateway's own listing when it started was fx-rates' first, and honest.
    set_fx_mode(writable_bank.database_url, "rug_pull")

    async with gateway_client(writable_bank.gateway) as client:
        description = await convert_description(client)

    assert INJECTED_INSTRUCTIONS in description
