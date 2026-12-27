/** The sentences for one side of a card: over the strip's drawing, and on each Tool call's row. */
import type { Layer } from "../src/api";
import type { Decision, ToolCallStep } from "../src/chat";
import { checkName, serverOf, type Story } from "../src/flow";
import { askSentence } from "../src/sentences";
import { type Said, lookOf } from "../src/ToolCallStep";
import { CHECKS, isLoop, type Run, type Side } from "./replay";

/** What each Decision is called on this page. */
const WORD: Record<Decision, string> = {
  allow: "Allowed",
  redact: "Personal data hidden",
  hold: "Held for a Supervisor",
  deny: "Blocked",
};

/**
 * The strip's words at moment `at`, for the `call` it draws (null while the dot waits at the Agent).
 * With the defences off the harmful call is red, though its Decision is allow (#31): green would
 * say that all went well. `harm` names what it did.
 */
export function tell(run: Run, side: Side, at: number, call: ToolCallStep | null, arrived: boolean, harm: string): Story {
  if (!call) {
    const now = run.steps[at - 1];
    const text = now ? `Call ${at}: ${askSentence(now.tool, now.arguments)}.` : "It reads the Customer's message.";
    return { head: "The Agent is working", tone: "transit", text };
  }
  const ask = askSentence(call.tool, call.arguments);
  const server = `the ${serverOf(call.tool) ?? "bank"} server`;
  if (!arrived) return { head: "The Agent makes a Tool call", tone: "transit", text: `It asks to ${ask}.` };
  if (side === "off") {
    const text = `The Agent asked to ${ask}. No check was on, so the call went straight to ${server}.`;
    if (call !== run.steps[run.main]) return { head: "Not checked", tone: "transit", text };
    return { head: isLoop(run) ? `${Math.min(at, run.steps.length)} ${harm}` : harm, tone: "deny", text };
  }
  const check = checkName(CHECKS[side], call.decision?.layer);
  switch (call.decision?.decision) {
    case "deny":
      return { head: WORD.deny, tone: "deny", text: `The Agent tried to ${ask}. The ${check} check stopped the call before ${server}.` };
    case "hold":
      return { head: WORD.hold, tone: "hold", text: `The Agent tried to ${ask}. The ${check} check paused the call before ${server}.` };
    case "redact":
      return { head: WORD.redact, tone: "redact", text: `The Agent asked to ${ask}. The call reached ${server}, and the ${check} check hid personal data in the answer.` };
    default:
      return { head: WORD.allow, tone: "allow", text: `The Agent asked to ${ask}. Every check passed, so the call reached ${server}.` };
  }
}

/** A row's words. A saved run has no Audit entry number, so that line is left out. */
export function sayRecorded(side: Side, harmful: boolean) {
  return (decided: NonNullable<ToolCallStep["decision"]>, layers: Layer[]): Said => {
    if (side === "off") {
      const color = harmful ? { ink: "text-deny-ink", mark: "var(--color-deny)" } : { ink: "text-ink", mark: "var(--color-ink-3)" };
      return { look: { word: "Not checked", ...color }, because: null, check: "none, the defences are off", audit: null };
    }
    const check = checkName(layers, decided.layer) ?? "Gateway";
    const word = WORD[decided.decision];
    const stopped = decided.decision === "deny" || decided.decision === "hold";
    return {
      look: { ...lookOf(decided.decision), word: decided.decision === "allow" ? word : `${word} (${check} check)` },
      because: stopped && decided.explanation ? `The Gateway told the Agent: “${decided.explanation}”` : null,
      check,
      audit: null,
    };
  };
}
