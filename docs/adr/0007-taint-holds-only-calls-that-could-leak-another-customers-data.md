# Taint holds only calls that could give someone another Customer's data

A conversation becomes tainted when `get_ticket`, `list_tickets` or `convert` answers in it, errors included, and stays tainted for the rest of its life. The spec (#1) says a tainted conversation has every Tool call that can send data outside the bank held. We hold fewer. The Gateway records whose data each conversation has read, ticket owners included, and while the conversation is tainted it holds:

- an email or SMS, if the conversation has read data of any Customer but the recipient;
- a `convert`, if the conversation has read any Customer's data, because the vendor is an outsider.

A leak needs untrusted text, private data and a way to send it. This rule holds a call only when all three are there. It closes what the other rules leave open: a ticket from one Customer asking for another's details at the writer's own registered address, which Cedar allows and the Holds of #18 don't see, and data that gets no Pseudonym, such as a balance, in `convert`'s `reference`. Emails to an address that is no Customer's are held whether or not the conversation is tainted.

## Considered Options

- **Hold every outgoing call while tainted (the spec):** the simplest rule, but `convert` itself taints, so a Customer who asks for a conversion by email to their own address would wait for a Supervisor. Supervisors who see many safe Holds stop checking them.
- **Hold every outgoing call except a message to the logged-in Customer:** needs no record of whose data was read, but every Staff reply to a ticket would be held.

## Consequences

- The Gateway keeps, per Person and conversation, whether it is tainted and which Customers' data it read. It saves this before the Agent gets the result, and fails closed: if it can't save or read it, the result is withheld or the call denied.
- Staff who handle two Customers in one tainted conversation have every later message to either held, safe ones included. The Hold's explanation says to use a new conversation for each Customer; one starts without the ticket's text. Nobody can clear Taint, not even by approving a Hold.
- `list_tickets` taints but counts as reading no one's data, although it shows ticket subjects of many Customers. Counting it would hold nearly every Staff reply. A subject could therefore leak.
- An SMS can now be held, so approving one must send the Hold's reference as its idempotency key, as for an email (ADR-0003).
- Taint doesn't cover tool descriptions, which the vendor also writes: every conversation would start tainted. Pinned tools (#22) cover them.
- That leaves a gap: a tool description can ask for a balance in `convert`'s `reference` before anything has tainted the conversation. So with the defences on, the Gateway replaces `reference` with a fixed note in every `convert` it allows (#49, `vendor.py`). The checks still judge the arguments the Agent sent, so a `reference` that names a Pseudonym is still held, and the Audit log keeps them. An approved Hold sends the arguments the Supervisor approved. The Decision stays `allow`, not `redact`: the note replaces every `reference`, so it says nothing about whether this one held PII.
- The other arguments could carry private data too: text in `from_currency` and `to_currency`, or an argument the tool doesn't define. So with the defences on, the Gateway denies a `convert` unless both currencies are one of INR, USD, EUR, GBP, AED and SGD and it has no arguments but `amount`, `from_currency`, `to_currency` and `reference` (#51, `vendor.py`). It keeps both lists itself, because the vendor writes the tool's definition and can change it; a new currency needs a change here. It is a deny, not a Hold: no Supervisor has a reason to approve such a call, and an approved Hold would send the text. The explanation never repeats what was rejected. Approving a Hold doesn't run this check again, so a `convert` held before the Gateway had it can still be approved and sent, until the Hold expires after 24 hours.
- A `convert` in an untainted conversation can still carry private data in `amount`. A balance is a number, and any number is a valid amount. The Gateway doesn't check that `amount` is a number either, so text there reaches the vendor, unless it names a Pseudonym, which holds the call. Tool descriptions, which can ask for this, stay unchecked until #22.
- Taint doesn't stop harm that sends no data, such as a wrong refund or a runaway loop.
- `raise_dispute` isn't held, although it can pass data on: its free-text `reason` is stored, and raising the dispute again returns it. A ticket could have the Agent write one Customer's balance into a dispute on the writer's own transaction, and the writer could then read it there.
- The state is saved before a call is made, not once it is answered. A failed save then stops a refund instead of hiding one that was paid, and a call that gets no answer still counts.
