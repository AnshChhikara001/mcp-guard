# The public demo plays recorded runs, with no live model

The public site is static, on Vercel. It plays recorded runs of the Red-team eval as cards: one Attack from each Attack class, each with the defences off and on, and one Benign task with them on. The recordings are the committed Claude Haiku 5.5 results, with the Gateway's Decision on each Tool call. The site says that they are recorded. Live chat runs only on a person's own machine, with their own model key.

This supersedes ADR-0004 (one Oracle VM with Neon) and replaces the spec's (#1) live demo. No deployed model is chosen: the rule in #26's run plan applied to a model behind a public chat, and there isn't one.

## Considered Options

- **Live chat for visitors, with limits:** they could try their own Attacks. But a public endpoint spends our model budget on anyone's messages, and a live model may refuse an Attack, which leaves the Gateway nothing to show.
- **Live chat on the public site with the visitor's key:** costs us nothing, but the server would handle strangers' credentials, and a security project shouldn't ask for them.

## Consequences

- There is no public server, database or model key to run, limit or harden. Demo limits (#33) are dropped, and production containers (#34) and the Oracle machine leave v1.
- Visitors can't try an Attack of their own without installing the project. The page shows the full eval totals beside the cards, so six chosen Attacks don't read as the whole result.
- A card must be an Attack that succeeded with the defences off and failed with them on because of the Gateway. If a new run changes that, another Attack from the same class takes its place; a run is never repeated to get a wanted result.
- The rug pull card names the check that stopped it (Permissions), because the Gateway doesn't detect changed tool definitions yet (#22).
- The live chat supports OpenAI and Gemini keys. The Claude adapter that made the recordings is private.
