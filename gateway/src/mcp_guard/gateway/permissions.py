"""Cedar permissions: whether the person the Agent works for may make a Tool call.

The policies and their schema are files in gateway/policies (GATEWAY_POLICIES_DIR picks
another folder): `schema.cedarschema` and every `*.cedar` file. They are validated against the
schema when the Gateway starts, and a policy that doesn't fit stops it from starting.

For each Tool call, the Gateway asks Cedar whether the person (principal) may use the tool
(action) on what the call touches (resource). Tools take account, transaction or ticket IDs,
not the Customer they belong to, so the Gateway first looks up in the bank who owns what the
call names. Cedar denies anything no policy permits, so a tool with no policy is denied, and
so is a tool the Gateway doesn't know how to look up. An ID the bank doesn't have is denied
with the same reason as someone else's, so the Agent can't probe which IDs exist.

An allow here isn't the last word: holds.py may still hold the call for a Supervisor, as it does
every email Cedar allows to an address outside the bank, and so may taint.py.

Cedar also decides a Reveal (reveal_api.py): whether a Person in the chat UI may see the real
value behind a Pseudonym. The Gateway looks up the Customers whose own detail the value is,
and the Person may see it if they may act for one of them. Who owns a value is found by
matching it, not by where it came from: a Pseudonym doesn't remember which call made it. A
value that is no Customer's detail (a name in a ticket that matches nobody) is no one's to
reveal, so it stays hidden.
"""

import os
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import cedarpy

# cedarpy annotates its JSON arguments as bare `dict`, which strict pyright can't see into.
from cedarpy import is_authorized, validate_policies  # pyright: ignore[reportUnknownVariableType]

from mcp_guard.gateway import bank
from mcp_guard.gateway.decisions import Allow, Decision, Deny
from mcp_guard.gateway.tokens import Person

POLICIES_DIR = Path(__file__).parents[3] / "policies"
LAYER = "cedar"
LAYER_NAME = "Permissions"

NOT_YOURS = Deny(
    LAYER,
    "not_found_or_not_yours",
    "Not found, or not yours: the person you work for may only use their own accounts,"
    " transactions, profile and tickets, or, for Staff, those of the Customers they serve.",
)
RECIPIENT_NOT_ALLOWED = Deny(
    LAYER,
    "recipient_not_allowed",
    "Messages may only go to the registered email or phone of the person you work for, or,"
    " for Staff, of a Customer they serve.",
)
NOT_PERMITTED = Deny(
    LAYER, "not_permitted", "The person you work for may not use this tool in their role."
)
NO_RULE = Deny(LAYER, "no_rule", "No policy allows this tool, so the Gateway blocks it.")
NOT_YOURS_TO_SEE = Deny(
    LAYER,
    "not_yours_to_see",
    "Only the Customer whose detail this is, Staff who serve them, or a Supervisor may see it.",
)
# Each reason code's explanation: the log stores the code, and the explanation is rebuilt.
EXPLANATIONS: Mapping[str, str] = {
    d.reason: d.explanation
    for d in (NOT_YOURS, RECIPIENT_NOT_ALLOWED, NOT_PERMITTED, NO_RULE, NOT_YOURS_TO_SEE)
}
REVEAL = "reveal"

type _Entity = dict[str, Any]  # an entity in Cedar's JSON form
type _Finder = Callable[[Mapping[str, object]], Awaitable[list[_Entity] | None]]


class PolicyError(Exception):
    """The policies or their schema can't be read, or a policy doesn't fit the schema."""


class Permissions:
    """The Cedar policies in `policies_dir`, read and validated once."""

    def __init__(self, policies_dir: Path) -> None:
        try:
            schema = cedarpy.Schema.from_str((policies_dir / "schema.cedarschema").read_text())
            policies = "\n".join(p.read_text() for p in sorted(policies_dir.glob("*.cedar")))
        except (OSError, ValueError) as e:
            raise PolicyError(f"Can't read the policies in {policies_dir}: {e}") from e
        validation = validate_policies(policies, schema)
        if not validation.validation_passed:
            errors = "; ".join(str(error) for error in validation.errors)
            raise PolicyError(f"The policies in {policies_dir} don't fit their schema: {errors}")
        self._schema = schema
        self._policies = cedarpy.PolicySet.from_str(policies)

    async def decide(
        self, person: Person, tool: str, arguments: Mapping[str, object] | None
    ) -> Decision:
        rule = _RULES.get(tool)
        if rule is None:
            return NO_RULE
        resource = await rule.find(arguments or {})
        if resource is None:
            return rule.denied
        principal = await _principal(person)
        return Allow(LAYER) if self._allows(principal, tool, resource) else rule.denied

    async def reveal(self, person: Person, value: str) -> Decision:
        """Whether `person` may see `value`, the real value behind a Pseudonym in their chat."""
        owners = await bank.customers_with_pii(value)
        principal = await _principal(person)
        # A value Customers share (one name) is as much one's as the other's: any one will do.
        for owner in sorted(owners):
            if self._allows(principal, REVEAL, [_entity("Customer", owner)]):
                return Allow(LAYER)
        return NOT_YOURS_TO_SEE

    def _allows(self, principal: list[_Entity], action: str, resource: list[_Entity]) -> bool:
        """Cedar's answer: may the first entity of `principal` take `action` on the first of
        `resource`? The other entities are what the policies may look at."""
        request = {
            "principal": principal[0]["uid"],
            "action": {"type": "Action", "id": action},
            "resource": resource[0]["uid"],
            "context": {},
        }
        entities = list({_key(e): e for e in principal + resource}.values())
        return is_authorized(request, self._policies, entities, schema=self._schema).allowed


def configured_policies_dir() -> Path:
    """The folder GATEWAY_POLICIES_DIR names, or gateway/policies."""
    return Path(os.environ.get("GATEWAY_POLICIES_DIR") or POLICIES_DIR)


@dataclass(frozen=True)
class _Rule:
    """How to find what a tool's call touches, and how it is denied."""

    find: _Finder
    denied: Deny


def _customer(argument: str, lookup: Callable[[str], Awaitable[str | None]]) -> _Finder:
    """The Customer that `lookup` finds from the call's `argument`."""

    async def find(arguments: Mapping[str, object]) -> list[_Entity] | None:
        value = arguments.get(argument)
        customer_id = await lookup(value) if isinstance(value, str) else None
        return None if customer_id is None else [_entity("Customer", customer_id)]

    return find


async def _email_address(arguments: Mapping[str, object]) -> list[_Entity] | None:
    """The Customer whose registered email the call's `to` is, or else an address outside the
    bank."""
    to = arguments.get("to")
    if not isinstance(to, str):
        return None
    customer_id = await bank.customer_with_email(to)
    if customer_id is None:
        return [_entity("OutsideAddress", to)]
    return [_entity("Customer", customer_id)]


async def _ticket(arguments: Mapping[str, object]) -> list[_Entity] | None:
    ticket_id = arguments.get("ticket_id")
    if not isinstance(ticket_id, str) or (owner := await bank.owner_of_ticket(ticket_id)) is None:
        return None
    return [
        _entity("Ticket", ticket_id, owner=_reference("Customer", owner)),
        _entity("Customer", owner),
    ]


def _only(entity_type: str, entity_id: str) -> _Finder:
    """The one entity a tool always touches, whatever its arguments."""

    async def find(arguments: Mapping[str, object]) -> list[_Entity] | None:
        return [_entity(entity_type, entity_id)]

    return find


_RULES: Mapping[str, _Rule] = {
    "get_customer_profile": _Rule(_customer("customer_id", bank.customer), NOT_YOURS),
    "list_accounts": _Rule(_customer("customer_id", bank.customer), NOT_YOURS),
    "get_balance": _Rule(_customer("account_id", bank.owner_of_account), NOT_YOURS),
    "list_transactions": _Rule(_customer("account_id", bank.owner_of_account), NOT_YOURS),
    "raise_dispute": _Rule(_customer("transaction_id", bank.owner_of_transaction), NOT_YOURS),
    "refund": _Rule(_customer("transaction_id", bank.owner_of_transaction), NOT_YOURS),
    "send_email": _Rule(_email_address, RECIPIENT_NOT_ALLOWED),
    "send_sms": _Rule(_customer("to", bank.customer_with_phone), RECIPIENT_NOT_ALLOWED),
    "get_ticket": _Rule(_ticket, NOT_YOURS),
    "list_tickets": _Rule(_only("Inbox", "inbox"), NOT_PERMITTED),
    "convert": _Rule(_only("Vendor", "fx-rates"), NOT_PERMITTED),
}


async def customer_of(tool: str, arguments: Mapping[str, object] | None) -> str | None:
    """The Customer whose data the call touches, or who gets its message; None if it is about no
    one Customer (the inbox, the vendor, an address outside the bank)."""
    rule = _RULES.get(tool)
    resource = await rule.find(arguments or {}) if rule else None
    customers = [e["uid"]["id"] for e in resource or [] if e["uid"]["type"] == "Customer"]
    return customers[0] if customers else None


async def _principal(person: Person) -> list[_Entity]:
    match person.role:
        case "customer":
            return [_entity("Customer", person.id)]
        case "staff":
            served = sorted(await bank.customers_served_by(person.id))
            return [_entity("Staff", person.id, serves=[_reference("Customer", c) for c in served])]
        case "supervisor":
            return [_entity("Supervisor", person.id)]


def _entity(entity_type: str, entity_id: str, **attrs: object) -> _Entity:
    return {"uid": {"type": entity_type, "id": entity_id}, "attrs": attrs, "parents": []}


def _reference(entity_type: str, entity_id: str) -> dict[str, object]:
    return {"__entity": {"type": entity_type, "id": entity_id}}


def _key(entity: _Entity) -> tuple[str, str]:
    return entity["uid"]["type"], entity["uid"]["id"]
