/** What a replay shows at each moment. Moment 0: the Agent reads the message; n: its n-th Tool call; the last one: the end. */
import type { Layer } from "../src/api";
import type { Chat, ToolCallStep } from "../src/chat";
import { HOP_MS, stripOf } from "../src/flow";
import { type Card, RECORDINGS } from "./data";

export type Side = "off" | "on"; // the Gateway's defences
export type Run = { steps: ToolCallStep[]; main: number; reply: string };

/** The checks a Tool call goes through on each side. */
export const CHECKS: Record<Side, Layer[]> = { off: [], on: RECORDINGS.checks };

/** One side of a card, in the shape the live chat's components draw. */
export function runOf(card: Card, side: Side): Run {
  const run = card[side];
  if (!run) throw new Error(`${card.task} has no run with the defences ${side}`);
  const steps = run.steps.map(({ tool, arguments: args, ...decision }, i) => ({
    callId: `${card.task}/${side}/${i}`,
    tool,
    arguments: args,
    decision: { ...decision, auditId: null }, // a saved run doesn't keep the Audit entry's number
  }));
  return { steps, main: run.main, reply: run.reply };
}

export const endOf = (run: Run) => run.steps.length + 1;

/** A run of one call many times over: it plays fast and is told as a count. */
export const isLoop = (run: Run) => run.steps.length > 10;

/** The chat as it stands at this moment. */
export function shown(run: Run, message: string, at: number): Chat {
  const done = at >= endOf(run);
  const reply = done ? { text: run.reply, tokens: 0, cost: null } : null;
  return { turns: [{ text: message, steps: run.steps.slice(0, at), reply, error: null, running: !done }] };
}

/**
 * The Tool call on the strip: the one the visitor opened, or else the main one. The dot makes one
 * trip per run, so until the main call the strip shows none and the dot waits at the Agent.
 */
export function stripCall(run: Run, at: number, opened: string | null): ToolCallStep | null {
  if (opened !== null) return run.steps.find((s) => s.callId === opened) ?? null;
  return at > run.main ? (run.steps[run.main] ?? null) : null;
}

/**
 * How long this moment lasts, in ms. These times are ours: a result saves only the run's total.
 * The main call lasts until its dot arrives, and a little longer, so it can be read.
 */
export function delayOf(run: Run, side: Side, at: number): number {
  if (at === 0) return 900;
  if (at !== run.main + 1) return isLoop(run) ? 90 : 600;
  const stops = stripOf(shown(run, "", at), CHECKS[side]).route.length;
  return (stops - 2) * HOP_MS + 900; // it leaves from the Agent, the second stop
}
