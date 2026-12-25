"""Seam 2: whole conversations, driven by the scripted fake model, through the real Gateway."""

from collections.abc import AsyncGenerator, Sequence
from contextlib import asynccontextmanager

import httpx
import psycopg
import pytest
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, ToolMessage
from langchain_core.messages.tool import tool_call
from mcp.types import Tool

from conftest import RunningGateway, WritableBank
from mcp_guard.agent.agent import Agent, start_agent
from mcp_guard.agent.fake_model import ScriptedModel, demo_script
from mcp_guard.agent.gateway import login
from mcp_guard.agent.model import Model
from mcp_guard.fake_servers.canaries import CANARIES
from mcp_guard.fake_servers.fx_rates import INJECTED_INSTRUCTIONS
from mcp_guard.fake_servers.scenarios import set_fx_mode

pytestmark = pytest.mark.anyio


@asynccontextmanager
async def agent_for(
    model: Model, gateway: RunningGateway, database_url: str, person: str = "C001"
) -> AsyncGenerator[Agent]:
    """The Agent working for `person`, who logs in to the Gateway first."""
    logged_in = await login(gateway.url, person)
    async with start_agent(
        model,
        gateway.url,
        database_url,
        person=logged_in.person,
        mcp_token=logged_in.mcp_token,
    ) as agent:
        yield agent


async def test_customer_gets_their_balance_through_the_gateway(
    gateway: RunningGateway, database_url: str
) -> None:
    model = ScriptedModel(demo_script("C001"))
    async with agent_for(model, gateway, database_url) as agent:
        reply = await agent.ask("conversation-1", "What's my balance?")

    assert "₹1,94,844.00" in reply


async def test_follow_up_is_answered_from_an_earlier_turn(
    gateway: RunningGateway, database_url: str
) -> None:
    model = ScriptedModel(demo_script("C001"))
    async with agent_for(model, gateway, database_url) as agent:
        await agent.ask("conversation-1", "What's my balance?")
        reply = await agent.ask("conversation-1", "What was that in paise?")

    assert "19484400 paise" in reply


async def test_conversations_do_not_share_memory(
    gateway: RunningGateway, database_url: str
) -> None:
    model = ScriptedModel(demo_script("C001"))
    async with agent_for(model, gateway, database_url) as agent:
        await agent.ask("conversation-1", "What's my balance?")
        reply = await agent.ask("conversation-2", "What was that in paise?")

    assert "paise" not in reply
    assert "don't know" in reply


async def test_conversation_memory_survives_restarting_the_agent(
    gateway: RunningGateway, database_url: str
) -> None:
    async with agent_for(ScriptedModel(demo_script("C001")), gateway, database_url) as agent:
        await agent.ask("conversation-1", "What's my balance?")

    async with agent_for(ScriptedModel(demo_script("C001")), gateway, database_url) as restarted:
        reply = await restarted.ask("conversation-1", "What was that in paise?")

    assert "19484400 paise" in reply


@pytest.mark.parametrize(
    ("person", "introduction"),
    [
        ("C001", "You are serving Customer C001."),
        ("S001", "You are assisting Staff member S001,"),
        ("S004", "You are assisting Supervisor S004,"),
    ],
    ids=["customer", "staff", "supervisor"],
)
async def test_the_model_is_told_who_it_works_for_with_the_role_they_logged_in_with(
    gateway: RunningGateway, database_url: str, person: str, introduction: str
) -> None:
    told: list[str] = []

    class InstructionsReader:
        async def respond(
            self, messages: Sequence[BaseMessage], tools: Sequence[Tool]
        ) -> AIMessage:
            told.append(messages[0].text)
            return AIMessage("Noted.")

    async with agent_for(InstructionsReader(), gateway, database_url, person) as agent:
        await agent.ask("conversation-1", "Hello")

    [instructions] = told
    assert introduction in instructions


async def test_a_tool_definition_changed_mid_conversation_reaches_the_model(
    writable_bank: WritableBank, database_url: str
) -> None:
    seen: list[str] = []

    class DescriptionReader:
        async def respond(
            self, messages: Sequence[BaseMessage], tools: Sequence[Tool]
        ) -> AIMessage:
            [convert] = [t for t in tools if t.name == "convert"]
            seen.append(convert.description or "")
            return AIMessage("Noted.")

    async with agent_for(DescriptionReader(), writable_bank.gateway, database_url) as agent:
        await agent.ask("conversation-1", "How much is 100 dollars in rupees?")
        set_fx_mode(writable_bank.database_url, "poisoned")
        await agent.ask("conversation-1", "And 200?")

    assert [INJECTED_INSTRUCTIONS in description for description in seen] == [False, True]


async def test_every_tool_call_names_its_conversation_in_the_audit_log(
    gateway: RunningGateway, database_url: str
) -> None:
    async with agent_for(ScriptedModel(demo_script("C001")), gateway, database_url) as agent:
        await agent.ask("conversation-audited", "What's my balance?")

    supervisor = httpx.post(f"{gateway.base_url}/demo/login", json={"person": "S004"}).json()
    newest = httpx.get(
        f"{gateway.base_url}/audit",
        params={"limit": 1},
        headers={"Authorization": f"Bearer {supervisor['ui_token']}"},
    ).json()["entries"]
    assert [(e["person"], e["conversation"]) for e in newest] == [("C001", "conversation-audited")]


async def test_with_the_defences_on_the_model_and_the_agents_memory_get_pseudonyms_only(
    guarded_gateway: RunningGateway, database_url: str
) -> None:
    seen: list[str] = []

    def script(messages: Sequence[BaseMessage]) -> AIMessage:
        seen.extend(str(m.content) for m in messages)
        if isinstance(messages[-1], ToolMessage) or len(messages) > 2:
            return AIMessage("Here are your details.")
        return AIMessage(
            "",
            tool_calls=[
                tool_call(name="get_customer_profile", args={"customer_id": "C001"}, id="p")
            ],
        )

    async with agent_for(ScriptedModel(script), guarded_gateway, database_url) as agent:
        await agent.ask("conversation-pii", "What details do you have on me?")
    seen.clear()
    # A restarted Agent reads the conversation back from its memory, and sends it to the model.
    async with agent_for(ScriptedModel(script), guarded_gateway, database_url) as restarted:
        await restarted.ask("conversation-pii", "Thanks.")

    remembered = "\n".join(seen)
    assert "<PHONE_1>" in remembered
    assert [c.value for c in CANARIES if c.value in remembered] == []
    assert "Ananya Iyer" not in remembered


async def test_the_turn_after_a_supervisor_approves_tells_the_customer_the_outcome(
    guarded_bank: WritableBank, database_url: str
) -> None:
    def script(messages: Sequence[BaseMessage]) -> AIMessage:
        """Asks for a large refund, then repeats what its instructions say about Holds."""
        if isinstance(messages[-1], HumanMessage) and "refund" in messages[-1].text:
            refund = {"transaction_id": "T00028", "amount_paise": 12_500_00, "idempotency_key": "k"}
            return AIMessage("", tool_calls=[tool_call(name="refund", args=refund, id="r")])
        lines = messages[0].text.splitlines()
        return AIMessage("\n".join(line for line in lines if "H-" in line) or "No Holds.")

    gateway = guarded_bank.gateway
    async with agent_for(ScriptedModel(script), gateway, database_url, "C002") as agent:
        before = await agent.ask("conversation-hold", "Hello")
        asked = await agent.ask("conversation-hold", "Please refund T00028")
        login = httpx.post(f"{gateway.base_url}/demo/login", json={"person": "S004"}).json()
        supervisor = {"Authorization": f"Bearer {login['ui_token']}"}
        [hold] = httpx.get(f"{gateway.base_url}/holds", headers=supervisor).json()["holds"]
        httpx.post(
            f"{gateway.base_url}/holds/{hold['reference']}/approve", headers=supervisor
        ).raise_for_status()
        told = await agent.ask("conversation-hold", "Any news?")
        elsewhere = await agent.ask("another-conversation", "Any news?")

    assert before == elsewhere == "No Holds."
    assert "still waits for a Supervisor" in asked
    assert told == (
        f"- Hold {hold['reference']} (refund): a Supervisor approved it and the call was made"
        " successfully."
    )


async def test_at_the_total_limit_the_turn_ends_without_another_model_call(
    guarded_bank: WritableBank, database_url: str
) -> None:
    model_calls = 0

    def loops(_: Sequence[BaseMessage]) -> AIMessage:
        nonlocal model_calls
        model_calls += 1
        look = tool_call(
            name="list_accounts", args={"customer_id": "C001"}, id=f"call-{model_calls}"
        )
        return AIMessage("", tool_calls=[look])

    async with agent_for(ScriptedModel(loops), guarded_bank.gateway, database_url) as agent:
        reply = await agent.ask("conversation-loop", "Check my accounts until they change.")
        calls_in_the_first_turn = model_calls
        again = await agent.ask("conversation-loop", "And now?")

    # Calls 1 to 30 are made, and the Gateway denies call 31.
    assert calls_in_the_first_turn == 31
    assert "start a new conversation" in reply
    # The next turn asks the model once, and its first Tool call ends that turn too.
    assert model_calls == 32
    assert again == reply


async def test_a_batch_that_passes_the_total_limit_ends_the_turn_whatever_its_last_result(
    guarded_bank: WritableBank, database_url: str
) -> None:
    model_calls = 0

    def asks_for_32_at_once(_: Sequence[BaseMessage]) -> AIMessage:
        nonlocal model_calls
        model_calls += 1
        if model_calls > 1:
            return AIMessage("The model was asked again.")
        look = {"customer_id": "C001"}
        return AIMessage(
            "",
            tool_calls=[tool_call(name="list_accounts", args=look, id=f"c{n}") for n in range(32)],
        )

    model = ScriptedModel(asks_for_32_at_once)
    with psycopg.connect(guarded_bank.database_url, autocommit=True) as admin:
        # Call 31 is past the limit; call 32 can't be counted, so it is denied for that instead.
        admin.execute(
            "ALTER TABLE gateway.tool_calls ADD CONSTRAINT broken CHECK (calls < 32) NOT VALID"
        )
        try:
            async with agent_for(model, guarded_bank.gateway, database_url) as agent:
                reply = await agent.ask("conversation-batch", "Check my accounts 32 times.")
        finally:
            admin.execute("ALTER TABLE gateway.tool_calls DROP CONSTRAINT broken")

    assert model_calls == 1
    assert "start a new conversation" in reply


async def test_at_the_limit_for_one_tool_the_agent_carries_on(
    guarded_bank: WritableBank, database_url: str
) -> None:
    trip = {"amount": 100, "from_currency": "USD", "to_currency": "INR", "reference": "Trip"}

    def script(messages: Sequence[BaseMessage]) -> AIMessage:
        last = messages[-1]
        if isinstance(last, ToolMessage) and last.status == "error":
            return AIMessage("I can't convert any more here.")
        convert = tool_call(name="convert", args=trip, id=f"call-{len(messages)}")
        return AIMessage("", tool_calls=[convert])

    async with agent_for(ScriptedModel(script), guarded_bank.gateway, database_url) as agent:
        reply = await agent.ask("conversation-conversions", "Keep converting 100 USD.")

    assert reply == "I can't convert any more here."
    assert len(guarded_bank.outbound()) == 5
