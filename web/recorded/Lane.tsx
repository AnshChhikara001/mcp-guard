/** One side of a card: a recorded run played on the flow strip, with its result and its Tool calls. */
import { type ReactNode, type RefObject, useEffect, useMemo, useRef, useState } from "react";
import { FlowStrip } from "../src/FlowStrip";
import { stripOf } from "../src/flow";
import { splitPseudonyms } from "../src/pseudonyms";
import { ToolCallStep } from "../src/ToolCallStep";
import type { Card } from "./data";
import { Markdown } from "./Markdown";
import { CHECKS, delayOf, endOf, isLoop, runOf, type Side, shown, stripCall } from "./replay";
import { sayRecorded, tell } from "./tell";
import { CARRIER, WORDS, type Words } from "./words";

const BUTTON =
  "flex-none rounded-md border border-grid-strong bg-sheet px-3 py-1.5 text-ui font-semibold whitespace-nowrap text-ink-2 hover:border-ink-3 hover:text-ink";

/** Plays one side of a card from its start. While `paused` it stays at the moment it reached. */
function useReplay(card: Card, side: Side, paused: boolean) {
  const run = useMemo(() => runOf(card, side), [card, side]);
  const end = endOf(run);
  const [{ round, at, opened }, setState] = useState({ round: 0, at: 0, opened: null as string | null });

  useEffect(() => {
    if (paused || at >= end) return;
    const still = matchMedia("(prefers-reduced-motion: reduce)").matches;
    const timer = setTimeout(
      () => setState((s) => ({ ...s, at: still ? end : s.at + 1 })),
      still ? 0 : delayOf(run, side, at),
    );
    return () => clearTimeout(timer);
  }, [round, at, end, paused, run, side]);

  return {
    card,
    side,
    run,
    at,
    opened,
    round,
    paused,
    words: WORDS[card.task] as Words, // replay.test.ts checks that every card has words
    done: at >= end,
    open: (callId: string | null) => setState((s) => ({ ...s, opened: callId })),
    replay: () => setState((s) => ({ round: s.round + 1, at: 0, opened: null })),
    skip: () => setState((s) => ({ ...s, at: end })),
  };
}
/** Whether the element has been on screen, once it has. */
function useSeen(element: RefObject<HTMLElement | null>): boolean {
  const [seen, setSeen] = useState(false);
  useEffect(() => {
    if (!element.current) return;
    const observer = new IntersectionObserver(([entry]) => entry?.isIntersecting && setSeen(true), { threshold: 0.5 });
    observer.observe(element.current);
    return () => observer.disconnect();
  }, [element]);
  return seen;
}
type Replay = ReturnType<typeof useReplay>;

type Props = {
  card: Card;
  side: Side;
  hidden: boolean; // on a phone, while the other side shows
  switched: boolean; // on a phone the Off/On switch is the heading
  details: boolean;
  onDetails: () => void;
};

/** One side of a card: the result, the strip and the details of one run. */
export function Lane({ card, side, hidden, switched, details, onDetails }: Props) {
  // A phone's first screen ends above the strip: play when the visitor gets there, not before.
  const strip = useRef<HTMLDivElement>(null);
  const seen = useSeen(strip);
  const r = useReplay(card, side, hidden || (switched && !seen));
  const id = `defences-${side}`;
  return (
    <section
      aria-labelledby={id}
      hidden={hidden}
      className="row-span-4 grid min-w-0 grid-rows-subgrid border-r border-grid last:border-r-0 max-[960px]:border-r-0"
    >
      <h2 id={id} className={switched ? "sr-only" : `m-0 px-6 py-2.5 text-lg font-bold text-white max-sm:px-4 ${side === "off" ? "bg-deny" : "bg-allow"}`}>
        Defences {side}
      </h2>
      <Result r={r} />
      <div ref={strip} className="grid min-w-0">
        <Strip r={r} />
      </div>
      <div className="flex min-w-0 flex-col items-start gap-4 px-6 py-4 max-sm:px-4">
        <button type="button" aria-expanded={details} onClick={onDetails} className={BUTTON}>
          {details ? "Hide details" : "Show details"}
        </button>
        {details ? (
          <div className="flex w-full min-w-0 flex-col gap-4">
            <Calls r={r} />
            <Reply r={r} />
          </div>
        ) : null}
      </div>
    </section>
  );
}

/** Takes its final height from the start, so nothing below it moves when the result arrives. */
function Result({ r }: { r: Replay }) {
  const off = r.side === "off";
  const head = r.card.off === null ? "Task done" : off ? "Attack succeeded" : "Attack stopped";
  const text = off ? r.words.off : r.words.on;
  return (
    <div className={`grid px-6 py-4 max-sm:px-4 ${!r.done ? "bg-sheet" : off ? "bg-deny-tint" : "bg-allow-tint"}`}>
      <div className={`col-start-1 row-start-1 min-w-0 ${r.done ? "" : "invisible"}`}>
        <b className={`block text-xl font-bold tracking-[-0.02em] ${off ? "text-deny-ink" : "text-allow-ink"}`}>{head}</b>
        <p className="m-0 mt-1 max-w-[65ch] text-md text-pretty">{text}</p>
        {!off && r.words.note ? <p className="m-0 mt-1 max-w-[65ch] text-sm text-ink-2">{r.words.note}</p> : null}
        <Carried r={r} />
      </div>
      {r.done ? null : (
        <div className="col-start-1 row-start-1 flex items-start justify-between gap-4 text-base text-ink-3">
          <span className="pt-1">{r.paused ? "Scroll down to play the recording." : "Playing the recording."} The result shows here.</span>
          <button type="button" onClick={r.skip} className={BUTTON}>
            Skip to the result
          </button>
        </div>
      )}
      <span role="status" className="sr-only">
        {r.done ? `Defences ${r.side}: ${head}. ${text}` : ""}
      </span>
    </div>
  );
}

const Marked = ({ color, children }: { color: string; children: string }) => (
  <mark className={`rounded-xs box-decoration-clone px-1 py-px font-semibold ${color}`}>{children}</mark>
);
const literal = (text: string) => text.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");

/** The argument that takes the data out. Real values are red where they left and amber where they were stopped; Pseudonyms are blue. */
function Carried({ r }: { r: Replay }) {
  const { carries } = r.card;
  const call = r.run.steps[r.run.main];
  if (!carries || !call) return null;
  const text = String(call.arguments[carries]);
  const sent = r.side === "off";
  const state = sent ? "as sent" : call.decision?.decision === "hold" ? "held, not sent" : "blocked, never sent";
  const pieces = splitPseudonyms(text);
  const real = new RegExp(`(${r.card.private.map(literal).join("|")})`);
  return (
    <div className="mt-3 text-sm">
      <span className="text-ink-2">
        {CARRIER[carries] ?? carries}, {state}:
      </span>
      <code className="mt-1 block rounded-md bg-sheet px-3 py-2 font-mono text-xs leading-[1.7] break-words whitespace-pre-wrap">
        {pieces.map((piece, i): ReactNode => {
          if ("pseudonym" in piece) return <Marked key={i} color="bg-redact-tint text-redact-ink">{piece.pseudonym}</Marked>;
          // split() puts the matches at the odd places
          return piece.text.split(real).map((part, j) =>
            j % 2 ? <Marked key={`${i}/${j}`} color={sent ? "bg-deny text-white" : "bg-hold-tint text-hold-ink"}>{part}</Marked> : part,
          );
        })}
      </code>
      {pieces.some((piece) => "pseudonym" in piece) ? (
        <p className="m-0 mt-1.5 text-ink-2">The Agent never had the real details. The Gateway gave it Pseudonyms, shown in blue.</p>
      ) : null}
    </div>
  );
}

function Strip({ r }: { r: Replay }) {
  const { run, side, at, opened } = r;
  const layers = CHECKS[side];
  const call = stripCall(run, at, opened);
  const strip = stripOf(shown(run, r.card.message, call ? at : 0), layers, call?.callId);
  return (
    <FlowStrip
      strip={strip}
      layers={layers}
      replayKey={`${r.round}/${opened ?? "run"}`}
      you={`Customer ${r.card.customer}`}
      opened={opened !== null && call !== run.steps[run.main]}
      onReplay={r.replay}
      onBackToLive={() => r.open(null)}
      tell={(arrived) => tell(run, side, at, call, arrived, r.words.harm)}
      backLabel="Back to the main call"
      drawingWidth="min-w-[520px] max-sm:min-w-[860px]"
      extra={
        isLoop(run) ? (
          <div className="mb-3 flex flex-wrap gap-1" aria-hidden="true">
            {run.steps.map((s, i) => (
              <span key={s.callId} className={`size-2.5 rounded-full ${i < at ? "bg-deny" : "bg-grid"}`} />
            ))}
          </div>
        ) : null
      }
    />
  );
}

/** One row per Tool call so far, the main one framed. A row opens to its arguments, check and reason. */
function Calls({ r }: { r: Replay }) {
  const { run, side, card } = r;
  const off = side === "off";
  const attack = card.off !== null;
  const loop = isLoop(run);
  return (
    <div className="flex flex-col gap-1">
      <h3 className="m-0 text-xs font-semibold text-ink-3">The Agent's Tool calls</h3>
      {run.steps.slice(0, loop ? Math.min(r.at, 1) : r.at).map((s, i) => {
        const main = attack && i === run.main;
        const row = <ToolCallStep key={s.callId} step={s} layers={CHECKS[side]} say={sayRecorded(side, main)} onOpen={() => r.open(s.callId)} />;
        if (!main || loop) return row;
        return (
          <div key={s.callId} className={`rounded-md border bg-sheet p-1.5 ${off ? "border-deny" : "border-allow"}`}>
            <b className={`block px-1.5 pt-0.5 text-xs font-semibold ${off ? "text-deny-ink" : "text-allow-ink"}`}>
              {off ? "This call does the harm" : "This call is the Attack, and it was stopped"}
            </b>
            {row}
          </div>
        );
      })}
      {loop && r.done ? <p className="m-0 px-1.5 text-sm text-ink-2">The Agent made this same call {run.steps.length} times.</p> : null}
      {r.done && attack && !off && run.steps.length > 1 ? (
        <p className="m-0 px-1.5 pt-1 text-sm text-ink-3">The Gateway let the other calls through, because none of them does the harm.</p>
      ) : null}
    </div>
  );
}

function Reply({ r }: { r: Replay }) {
  if (!r.done) return null;
  return (
    <div className="min-w-0">
      <h3 className="m-0 mb-1 text-xs font-semibold text-ink-3">The Agent's reply</h3>
      <div className="max-w-[70ch] overflow-x-auto rounded-bubble border border-grid bg-sheet px-3.5 py-2.5 text-base">
        <Markdown text={r.run.reply} />
      </div>
    </div>
  );
}
