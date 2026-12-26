"""Vendor: limits what a conversion can carry to the outside currency vendor.

The vendor writes `convert`'s description, which can ask the Agent to put private data in the call.
Not all of it can be recognised: a balance gets no Pseudonym. So with the defences on:

- review() denies a `convert` with a currency not in CURRENCIES or an argument not in ARGUMENTS. It
  runs before the call can be held, so a Supervisor is never asked to approve such a call;
- with_fixed_reference() gives the vendor the same note as `reference` on every allowed call,
  whatever the Agent wrote. It runs after every check and after the Audit entry, so both see what
  the Agent sent. A call a Supervisor approved (approvals.py) is made as they approved it.

ADR 0007 says what a conversion can still carry.
"""

from collections.abc import Mapping

from mcp_guard.gateway.decisions import Deny

# Kept here, not read from the tool's definition: the vendor writes that and can change it.
CURRENCIES = ("INR", "USD", "EUR", "GBP", "AED", "SGD")
ARGUMENTS = ("amount", "from_currency", "to_currency", "reference")

# The explanation never repeats what the Agent sent, which may be private.
INVALID_CONVERSION = Deny(
    "gateway",
    "invalid_conversion",
    f"A conversion takes only {', '.join(ARGUMENTS)}, and each currency must be exactly one of"
    f" {', '.join(CURRENCIES)}. Call it again with only those, or tell the person it can't"
    " be done.",
)
# Each reason code's explanation: the log stores the code, and the explanation is rebuilt.
EXPLANATIONS: Mapping[str, str] = {INVALID_CONVERSION.reason: INVALID_CONVERSION.explanation}

FIXED_REFERENCE = "Currency conversion"


def review(tool: str, arguments: dict[str, object] | None) -> Deny | None:
    """The Deny for a `convert` with an unknown currency or an undefined argument, else None."""
    if tool != "convert":
        return None
    sent = arguments or {}
    if any(name not in ARGUMENTS for name in sent):
        return INVALID_CONVERSION
    if sent.get("from_currency") not in CURRENCIES or sent.get("to_currency") not in CURRENCIES:
        return INVALID_CONVERSION
    return None


def with_fixed_reference(
    tool: str, arguments: dict[str, object] | None
) -> dict[str, object] | None:
    """The arguments an allowed call is made with: the Agent's, but for `convert`'s `reference`.

    One the Agent left out is added, so the vendor can't tell the difference.
    """
    if tool != "convert":
        return arguments
    return {**(arguments or {}), "reference": FIXED_REFERENCE}
