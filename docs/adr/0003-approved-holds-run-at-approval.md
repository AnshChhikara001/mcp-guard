# Approved Holds run at approval, with idempotency keys

When a Supervisor approves a Hold, the Gateway runs the stored Tool call in the same request. Approvals of one Hold take turns (a Postgres advisory lock held until the call is finished), so of two simultaneous approvals only one runs it. The Gateway first refuses Holds older than 24 hours and checks the policy again; a refused Hold keeps waiting, so a Supervisor can still reject it. It then claims the Hold with a conditional status change in Postgres (waiting → approved), and sends the Hold's ID as an idempotency key, so a refund or email takes effect once even if the network drops after the downstream server acted and the call is tried again.

## Considered Options

- **A Postgres queue table and a worker:** approval and the job written in one transaction, then run in the background. It survives a Gateway crash between approval and the call, but adds a table, a worker process and crash-restart tests. The idempotency key already makes a retried call safe, so the worker buys little for a demo.
- **A separate queue service (Redis, a hosted queue):** one more service to host, and the approval and the queued job could disagree after a crash because they'd live in two systems.

## Consequences

- Write tools on downstream servers must accept and honour an idempotency key. `convert` can be held too but takes none, so it can be approved only once, even if its outcome is lost.
- The Gateway refuses an Agent's own idempotency key that looks like a Hold's reference. The Agent is told the reference, so it could otherwise use the key up and make the approved call fail.
- Write Tool calls are never retried automatically without that key.
- If the Gateway stops between claiming a Hold and finishing the call, the Hold stays approved without an outcome; a Supervisor can run it again within the 24 hours, safely because the key is the same. The same goes for a call the server refused.
- The Agent learns the outcome by reading an MCP resource (`mcp-guard://holds`) before each model call, so the Gateway never needs to reach the Agent. It gets the Gateway's own words only, never the server's answer, because the Agent puts them in the model's instructions.
