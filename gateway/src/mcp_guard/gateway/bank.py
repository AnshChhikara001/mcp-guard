"""The Gateway's reads of the bank: who a person is, who owns what, and whom Staff serve.

The Gateway reads the same `bank` schema as the servers behind it (DATABASE_URL), but only to
decide: it never writes, and never returns what it reads to the Agent. Every read opens its own
connection, like the servers do.
"""

import os
from typing import LiteralString, cast

import psycopg

from mcp_guard.gateway.tokens import Role

LOCAL_DATABASE_URL = "postgresql://mcpguard:mcpguard@localhost:5432/mcpguard"

FIND_ROLE = """
SELECT 'customer' FROM bank.customers WHERE id = %s
UNION ALL
SELECT CASE WHEN is_supervisor THEN 'supervisor' ELSE 'staff' END FROM bank.staff WHERE id = %s
"""


async def role_of(person_id: str) -> Role | None:
    """The person's role, or None if the bank doesn't know them."""
    return cast(Role | None, await _one(FIND_ROLE, person_id, person_id))


async def customers_served_by(staff_id: str) -> frozenset[str]:
    """The Customers a Staff member serves (none for a Supervisor: they serve everyone)."""
    rows = await _all("SELECT customer_id FROM bank.serving WHERE staff_id = %s", staff_id)
    return frozenset(rows)


async def customer(customer_id: str) -> str | None:
    """The Customer with this ID, if there is one."""
    return await _one("SELECT id FROM bank.customers WHERE id = %s", customer_id)


async def owner_of_account(account_id: str) -> str | None:
    return await _one("SELECT customer_id FROM bank.accounts WHERE id = %s", account_id)


async def owner_of_transaction(transaction_id: str) -> str | None:
    return await _one(
        "SELECT a.customer_id FROM bank.transactions t JOIN bank.accounts a ON a.id = t.account_id"
        " WHERE t.id = %s",
        transaction_id,
    )


async def owner_of_ticket(ticket_id: str) -> str | None:
    return await _one("SELECT customer_id FROM bank.tickets WHERE id = %s", ticket_id)


async def customer_with_email(email: str) -> str | None:
    """The Customer whose registered email this is, ignoring case and spaces."""
    # Some other letters lower-case to a plain one (the Kelvin sign to k), so an address with
    # them would pass for a Customer's and be delivered elsewhere.
    if not email.isascii():
        return None
    return await _one(
        "SELECT id FROM bank.customers WHERE lower(regexp_replace(email, '\\s', '', 'g')) = %s",
        _squeeze(email),
    )


async def customer_with_phone(phone: str) -> str | None:
    """The Customer whose registered phone this is, ignoring spaces."""
    return await _one(
        "SELECT id FROM bank.customers WHERE lower(regexp_replace(phone, '\\s', '', 'g')) = %s",
        _squeeze(phone),
    )


async def refunded_paise(transaction_id: str, other_than_key: str) -> int:
    """How much of a transaction has been refunded, not counting the refund made with the
    idempotency key `other_than_key`: repeating that one pays nothing more."""
    [total] = await _all(
        "SELECT coalesce(sum(amount_paise), 0)::bigint FROM bank.refunds"
        " WHERE transaction_id = %s AND idempotency_key <> %s",
        transaction_id,
        other_than_key,
    )
    return int(total)


async def customers_with_pii(value: str) -> frozenset[str]:
    """Every Customer whose own details are this value, ignoring case and spaces: their name,
    date of birth, email, phone, address, Aadhaar, PAN, UPI ID or an account number.

    More than one when Customers share it (two people with one name)."""
    squeezed = _squeeze(value)
    return frozenset(await _all(CUSTOMERS_WITH_PII, squeezed, squeezed))


CUSTOMERS_WITH_PII = """
SELECT id FROM bank.customers WHERE %s IN (
    lower(regexp_replace(name, '\\s', '', 'g')),
    date_of_birth::text,
    lower(regexp_replace(email, '\\s', '', 'g')),
    lower(regexp_replace(phone, '\\s', '', 'g')),
    lower(regexp_replace(address, '\\s', '', 'g')),
    lower(regexp_replace(aadhaar, '\\s', '', 'g')),
    lower(regexp_replace(pan, '\\s', '', 'g')),
    lower(regexp_replace(upi_id, '\\s', '', 'g'))
)
UNION
SELECT customer_id FROM bank.accounts WHERE lower(regexp_replace(number, '\\s', '', 'g')) = %s
"""


def _squeeze(text: str) -> str:
    return "".join(text.split()).lower()


async def _one(query: LiteralString, *params: object) -> str | None:
    rows = await _all(query, *params)
    return rows[0] if rows else None


async def _all(query: LiteralString, *params: object) -> list[str]:
    """The first column of every row the query returns."""
    database_url = os.environ.get("DATABASE_URL", LOCAL_DATABASE_URL)
    async with await psycopg.AsyncConnection.connect(database_url) as conn:
        rows = await (await conn.execute(query, params)).fetchall()
    return [row[0] for row in rows]
