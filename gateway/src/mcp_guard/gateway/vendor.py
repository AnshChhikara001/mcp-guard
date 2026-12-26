"""Vendor: sends the currency vendor a fixed `reference` in every conversion the Gateway allows.

`convert` goes to an outside currency vendor, whose tool description can ask the Agent to put
private data in the free-text `reference`. Not all of it can be recognised: a balance gets no
Pseudonym. So the vendor gets the same fixed note on every allowed call, whatever the Agent wrote.

This runs after every check and after the Audit entry, so both see what the Agent sent. A call a
Supervisor approved (approvals.py) doesn't come through here: it is made as they approved it. ADR
0007 says what a conversion can still carry.
"""

FIXED_REFERENCE = "Currency conversion"


def with_fixed_reference(
    tool: str, arguments: dict[str, object] | None
) -> dict[str, object] | None:
    """The arguments an allowed call is made with: the Agent's, but for `convert`'s `reference`.

    One the Agent left out is added, so the vendor can't tell the difference.
    """
    if tool != "convert":
        return arguments
    return {**(arguments or {}), "reference": FIXED_REFERENCE}
