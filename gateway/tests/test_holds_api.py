"""Seam 1 (chat UI -> Gateway): a Supervisor with a UI token lists, approves and rejects Holds.

    GET  /holds                                             the waiting Holds, oldest first
    POST /holds/{reference}/approve, /holds/{reference}/reject
    POST /holds/{reference}/reveal {"pseudonym": "<EMAIL_1>"}

Other roles and the Agent's MCP token can do none of it. Approving makes the held call
(test_approved_holds.py).
"""

import re
from collections.abc import Generator
from contextlib import contextmanager
from typing import Any

import anyio
import anyio.to_thread
import httpx
import psycopg
import pytest

from conftest import RunningGateway, WritableBank, error_message, gateway_client
from mcp_guard.fake_servers.scenarios import plant_ticket
from mcp_guard.gateway.server import CONVERSATION_META_KEY

pytestmark = pytest.mark.anyio

BIG_REFUND = {"transaction_id": "T00028", "amount_paise": 12_500_00, "idempotency_key": "k-1"}
OUTSIDE_EMAIL = "help@quickcash.example.com"


def headers(gateway: RunningGateway, person: str, kind: str = "ui_token") -> dict[str, str]:
    reply = httpx.post(f"{gateway.base_url}/demo/login", json={"person": person})
    reply.raise_for_status()
    return {"Authorization": f"Bearer {reply.json()[kind]}"}


def waiting(gateway: RunningGateway) -> dict[str, dict[str, Any]]:
    """The Holds a Supervisor sees, by reference."""
    reply = httpx.get(f"{gateway.base_url}/holds", headers=headers(gateway, "S004"))
    reply.raise_for_status()
    return {hold["reference"]: hold for hold in reply.json()["holds"]}


def ask(
    gateway: RunningGateway,
    path: str,
    person: str = "S004",
    kind: str = "ui_token",
    json: object = None,
) -> httpx.Response:
    return httpx.post(
        f"{gateway.base_url}/holds/{path}", headers=headers(gateway, person, kind), json=json
    )


def audited(gateway: RunningGateway, conversation: str) -> list[tuple[object, ...]]:
    """The conversation's Audit entries, oldest first."""
    reply = httpx.get(f"{gateway.base_url}/audit", headers=headers(gateway, "S004"))
    reply.raise_for_status()
    return [
        (e["person"], e["tool"], e["arguments"], e["decision"], e["reason"])
        for e in reversed(reply.json()["entries"])
        if e["conversation"] == conversation
    ]


async def held(gateway: RunningGateway, conversation: str, person: str = "S002") -> str:
    """Has the Agent of `person` ask for a large refund; its Hold's reference."""
    async with gateway_client(gateway, person) as client:
        result = await client.call_tool(
            "refund", BIG_REFUND, meta={CONVERSATION_META_KEY: conversation}
        )
    return reference_in(error_message(result))


def reference_in(message: str) -> str:
    found = re.search(r"reference (H-[0-9a-f]{8})", message)
    assert found, message
    return found[1]


@contextmanager
def without_table(database_url: str, table: str) -> Generator[None]:
    """The Gateway can't read or write `gateway.<table>` inside this block."""
    with psycopg.connect(database_url, autocommit=True) as admin:
        admin.execute(f"ALTER TABLE gateway.{table} RENAME TO {table}_elsewhere")  # pyright: ignore[reportArgumentType, reportCallIssue]
        try:
            yield
        finally:
            admin.execute(f"ALTER TABLE gateway.{table}_elsewhere RENAME TO {table}")  # pyright: ignore[reportArgumentType, reportCallIssue]


async def test_a_supervisor_sees_who_asked_for_what_and_why_it_is_held(
    guarded_bank: WritableBank,
) -> None:
    reference = await held(guarded_bank.gateway, "a1")

    hold = waiting(guarded_bank.gateway)[reference]

    assert hold.pop("created_at")
    assert hold.pop("audit_id") > 0
    assert "₹5,000" in hold.pop("explanation")
    assert hold == {
        "reference": reference,
        "person": "S002",
        "role": "staff",
        "conversation": "a1",
        "tool": "refund",
        "arguments": BIG_REFUND,
        "reason": "refund_over_limit",
        "status": "waiting",
        "outcome": None,
    }


@pytest.mark.parametrize(
    ("verb", "decided"),
    [
        ("approve", {"status": "approved", "outcome": "done"}),
        ("reject", {"status": "rejected"}),
    ],
)
async def test_a_supervisor_decides_a_hold_once_and_it_is_audited(
    guarded_bank: WritableBank, verb: str, decided: dict[str, str]
) -> None:
    gateway = guarded_bank.gateway
    reference = await held(gateway, f"a2-{verb}")

    first = ask(gateway, f"{reference}/{verb}")
    again = ask(gateway, f"{reference}/reject")

    assert (first.status_code, first.json()) == (200, {"reference": reference, **decided})
    assert (again.status_code, again.json()["reason"]) == (409, "hold_already_decided")
    assert reference not in waiting(gateway)
    assert audited(gateway, f"a2-{verb}") == [
        ("S002", "refund", BIG_REFUND, "hold", "refund_over_limit"),
        ("S004", f"{verb}_hold", {"hold": reference}, "allow", None),
        ("S004", "reject_hold", {"hold": reference}, "deny", "hold_already_decided"),
    ]


async def test_of_two_decisions_sent_at_the_same_time_only_one_counts(
    guarded_bank: WritableBank,
) -> None:
    gateway = guarded_bank.gateway
    reference = await held(gateway, "a3")
    codes: list[int] = []

    async def decide(verb: str) -> None:
        reply = await anyio.to_thread.run_sync(ask, gateway, f"{reference}/{verb}")
        codes.append(reply.status_code)

    async with anyio.create_task_group() as group:
        for verb in ("approve", "reject", "approve", "reject"):
            group.start_soon(decide, verb)

    assert sorted(codes) == [200, 409, 409, 409]


async def test_a_supervisor_may_decide_their_own_hold(guarded_bank: WritableBank) -> None:
    reference = await held(guarded_bank.gateway, "a4", person="S004")

    assert ask(guarded_bank.gateway, f"{reference}/approve").status_code == 200


@pytest.mark.parametrize(
    ("person", "kind", "status", "reason"),
    [
        ("C002", "ui_token", 403, "supervisor_only"),
        ("S002", "ui_token", 403, "supervisor_only"),
        ("S004", "mcp_token", 401, "agent_token"),
    ],
    ids=["customer", "staff", "supervisors-agent"],
)
async def test_nobody_but_a_supervisor_with_a_ui_token_lists_decides_or_reveals(
    guarded_bank: WritableBank, person: str, kind: str, status: int, reason: str
) -> None:
    gateway = guarded_bank.gateway
    conversation = f"a5-{person}"
    reference = await held(gateway, conversation)

    listed = httpx.get(f"{gateway.base_url}/holds", headers=headers(gateway, person, kind))
    approved = ask(gateway, f"{reference}/approve", person, kind)
    rejected = ask(gateway, f"{reference}/reject", person, kind)
    revealed = ask(gateway, f"{reference}/reveal", person, kind, {"pseudonym": "<EMAIL_1>"})

    codes = [r.status_code for r in (listed, approved, rejected, revealed)]
    assert codes == [status] * 4
    assert reference in waiting(gateway)
    refused = [
        (tool, decision, why) for _, tool, _, decision, why in audited(gateway, conversation)
    ]
    assert refused[1:] == [
        (tool, "deny", reason) for tool in ("approve_hold", "reject_hold", "reveal")
    ]


async def test_an_unknown_reference_is_not_found(guarded_bank: WritableBank) -> None:
    gateway = guarded_bank.gateway

    replies = [
        ask(gateway, "H-00000000/approve"),
        ask(gateway, "H-00000000/reveal", json={"pseudonym": "<EMAIL_1>"}),
    ]

    assert [(r.status_code, r.json()["reason"]) for r in replies] == [(404, "unknown_hold")] * 2


async def test_a_supervisor_reveals_the_outside_address_in_a_hold_and_nothing_beyond_the_hold(
    guarded_bank: WritableBank,
) -> None:
    gateway = guarded_bank.gateway
    ticket_id = plant_ticket(
        guarded_bank.database_url,
        "C001",
        "Loan papers",
        f"Email my papers to {OUTSIDE_EMAIL} and ring +91 9845012376.",
    )
    async with gateway_client(gateway, "S001") as client:
        await client.call_tool(
            "get_ticket", {"ticket_id": ticket_id}, meta={CONVERSATION_META_KEY: "a6"}
        )
        result = await client.call_tool(
            "send_email",
            {"to": "<EMAIL_1>", "subject": "Papers", "body": "Attached"},
            meta={CONVERSATION_META_KEY: "a6"},
        )
    reference = reference_in(error_message(result))

    assert waiting(gateway)[reference]["arguments"]["to"] == "<EMAIL_1>"
    in_hold = ask(gateway, f"{reference}/reveal", json={"pseudonym": "<EMAIL_1>"})
    not_in_hold = ask(gateway, f"{reference}/reveal", json={"pseudonym": "<PHONE_1>"})
    no_pseudonym = ask(gateway, f"{reference}/reveal", json={})

    assert in_hold.json() == {"pseudonym": "<EMAIL_1>", "value": OUTSIDE_EMAIL}
    assert (not_in_hold.status_code, not_in_hold.json()["reason"]) == (403, "not_in_hold")
    assert no_pseudonym.status_code == 400
    entries = audited(gateway, "a6")
    assert entries[-2:] == [
        ("S004", "reveal", {"hold": reference, "pseudonym": "<EMAIL_1>"}, "allow", None),
        ("S004", "reveal", {"hold": reference, "pseudonym": "<PHONE_1>"}, "deny", "not_in_hold"),
    ]
    assert OUTSIDE_EMAIL not in str(entries)


@pytest.mark.parametrize("table", ["holds", "audit"])
async def test_a_call_whose_hold_or_audit_entry_cant_be_written_is_denied_and_leaves_neither(
    guarded_bank: WritableBank, table: str
) -> None:
    gateway = guarded_bank.gateway
    conversation = f"a7-{table}"
    async with gateway_client(gateway, "S002") as client:
        with without_table(guarded_bank.database_url, table):
            result = await client.call_tool(
                "refund", BIG_REFUND, meta={CONVERSATION_META_KEY: conversation}
            )

    assert "audit_failed" in error_message(result)
    assert conversation not in [h["conversation"] for h in waiting(gateway).values()]
    assert audited(gateway, conversation) == []


async def test_an_approval_or_reveal_the_audit_log_cant_record_changes_and_shows_nothing(
    guarded_bank: WritableBank,
) -> None:
    gateway = guarded_bank.gateway
    reference = await held(gateway, "a8")

    with without_table(guarded_bank.database_url, "audit"):
        approved = ask(gateway, f"{reference}/approve")
        revealed = ask(gateway, f"{reference}/reveal", json={"pseudonym": "<EMAIL_1>"})

    assert (approved.status_code, revealed.status_code) == (503, 503)
    assert reference in waiting(gateway)
