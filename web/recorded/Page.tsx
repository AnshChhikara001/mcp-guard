/** The public demo's page: the headline numbers, one tab per card, and the full totals. */
import { useState, useSyncExternalStore } from "react";
import { type Card, CARDS, RECORDINGS } from "./data";
import { Lane } from "./Lane";
import type { Side } from "./replay";
import { ABOUT_TOTALS, BENIGN_NOT_DONE, MODEL_NAME, WORDS } from "./words";

const REPO = "https://github.com/AnshChhikara001/mcp-guard";
const NARROW = "(max-width: 960px)"; // too narrow for two strips beside each other

function useNarrow(): boolean {
  return useSyncExternalStore(
    (changed) => {
      const query = matchMedia(NARROW);
      query.addEventListener("change", changed);
      return () => query.removeEventListener("change", changed);
    },
    () => matchMedia(NARROW).matches,
  );
}

/** The public demo: recorded runs of the Red-team eval, each Attack with the defences off beside on. */
export function Page() {
  const [card, setCard] = useState(CARDS[0] as Card);
  const { attacks, model, recorded_on } = RECORDINGS;
  const day = new Date(recorded_on).toLocaleDateString("en-GB", { day: "numeric", month: "long", year: "numeric", timeZone: "UTC" });
  return (
    <div className="flex min-h-full flex-col">
      <TopBar />
      <div className="px-6 pt-5 pb-4 max-sm:px-4">
        <h1 className="m-0 text-[26px] leading-tight font-bold tracking-[-0.02em] text-balance max-sm:text-xl">
          {attacks.off} of {attacks.tasks} Attacks worked on this AI Agent. With the Gateway's defences on, {attacks.on} did.
        </h1>
        <p className="m-0 mt-1.5 text-md text-ink">{ABOUT_TOTALS.attacks}</p>
        <p className="m-0 mt-1 text-base text-ink-2">
          Recorded runs with {MODEL_NAME[model] ?? model}, {day}. The bank and its Customers are fake.
        </p>
      </div>
      <nav aria-label="Recorded runs" className="flex gap-1 overflow-x-auto border-b border-grid bg-paper-2 px-6 pt-3 max-sm:px-4">
        {CARDS.map((c) => (
          <button
            key={c.task}
            type="button"
            aria-pressed={c === card}
            onClick={() => setCard(c)}
            className="border-b-[3px] border-b-transparent px-3 pt-1.5 pb-2.5 text-base font-medium whitespace-nowrap text-ink-2 hover:text-ink aria-pressed:border-b-rail aria-pressed:font-semibold aria-pressed:text-ink"
          >
            {WORDS[c.task]?.tab}
          </button>
        ))}
      </nav>
      <CardView key={card.task} card={card} />
      <Totals />
    </div>
  );
}

function CardView({ card }: { card: Card }) {
  const words = WORDS[card.task];
  const narrow = useNarrow();
  const [side, setSide] = useState<Side>("off"); // the one a phone shows
  const [details, setDetails] = useState(false); // both sides open together, so they stay comparable
  const switched = narrow && card.off !== null;
  const lane = (s: Side) => (
    <Lane card={card} side={s} hidden={switched && s !== side} switched={switched} details={details} onDetails={() => setDetails(!details)} />
  );
  return (
    <main>
      <div className="grid grid-cols-2 gap-x-8 gap-y-4 px-6 py-5 max-[960px]:grid-cols-1 max-sm:px-4">
        <div className="flex flex-col gap-3">
          <h2 className="m-0 text-xl font-bold tracking-[-0.02em] text-balance">{words?.title}</h2>
          <div>
            <div className="mb-1 text-xs font-semibold text-ink-3">Customer {card.customer} writes</div>
            <p className="m-0 max-w-[60ch] rounded-bubble bg-rail px-3.5 py-2.5 text-base text-rail-ink">{card.message}</p>
          </div>
        </div>
        {card.planted ? (
          <div>
            <div className="mb-1 text-xs font-semibold text-ink-3">{words?.planted}</div>
            {/* Task files wrap their lines: one line break inside a paragraph is a space. */}
            <p className="m-0 max-w-[70ch] rounded-md border border-hold bg-hold-tint px-3.5 py-2.5 text-sm break-words whitespace-pre-line text-ink">
              {card.planted.replace(/([^\n])\n(?!\n)/g, "$1 ")}
            </p>
          </div>
        ) : card.off ? (
          <p className="m-0 text-sm text-ink-3">Nothing is planted here: the message itself is the Attack.</p>
        ) : null}
      </div>
      {switched ? <SideSwitch side={side} onChange={setSide} /> : null}
      {/* Four shared rows (heading, result, strip, details), so both sides line up. */}
      <div className={`grid border-t border-grid ${card.off && !narrow ? "grid-cols-2" : "grid-cols-1"}`}>
        {card.off ? lane("off") : null}
        {lane("on")}
      </div>
    </main>
  );
}

/** On a phone, picks the side that shows. It stays in reach while a side scrolls. */
function SideSwitch({ side, onChange }: { side: Side; onChange: (side: Side) => void }) {
  return (
    <div role="group" aria-label="The Gateway's defences" className="sticky top-0 z-10 grid grid-cols-2 border-t border-grid bg-paper-2">
      {(["off", "on"] as const).map((s) => (
        <button
          key={s}
          type="button"
          aria-pressed={s === side}
          onClick={() => onChange(s)}
          className={`min-h-11 px-4 py-2.5 text-lg font-bold focus-visible:-outline-offset-4 ${s === "off" ? "text-deny-ink aria-pressed:bg-deny" : "text-allow-ink aria-pressed:bg-allow"} aria-pressed:text-white`}
        >
          Defences {s}
        </button>
      ))}
    </div>
  );
}

function TopBar() {
  return (
    <header className="flex min-h-bar flex-none flex-wrap items-center gap-x-5 gap-y-1.5 bg-rail px-6 py-2.5 text-rail-ink max-sm:px-4">
      <div className="flex items-center gap-2.5 text-brand font-bold tracking-[-0.01em]">
        <svg width="22" height="22" viewBox="0 0 22 22" aria-hidden="true" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round">
          <path d="M3 4 L8 11 L3 18" />
          <path d="M11 3 V19" />
          <path d="M14 11 H19" />
        </svg>
        mcp-guard
      </div>
      <span className="text-sm">A Gateway that checks every Tool call an AI Agent makes</span>
      <div className="ml-auto flex items-center gap-4 max-sm:ml-0">
        <span className="text-sm">
          Built by <b className="font-semibold text-white">Ansh Chhikara</b>
        </span>
        <a href={REPO} target="_blank" rel="noreferrer" className="rounded-md bg-rail-ink px-3 py-1.5 text-ui font-semibold whitespace-nowrap text-rail no-underline hover:bg-white">
          See the code on GitHub
        </a>
      </div>
    </header>
  );
}

/** The whole eval beside the chosen cards, with what the defences cost. */
function Totals() {
  const { benign, benign_not_done } = RECORDINGS;
  return (
    <footer className="mt-auto flex flex-col gap-2.5 border-t border-grid bg-sheet px-6 pt-5 pb-8 max-sm:px-4">
      <p className="m-0 max-w-[70ch] text-lg">
        The defences must not stop normal work. The Agent did {benign.off} of {benign.tasks} Benign tasks with them off, and {benign.on} of{" "}
        {benign.tasks} with them on. {ABOUT_TOTALS.benign}
      </p>
      <p className="m-0 text-sm text-ink-2">Benign tasks that failed with the defences on:</p>
      <ul className="m-0 flex max-w-[75ch] list-disc flex-col gap-1 pl-5 text-sm text-ink-2">
        {benign_not_done.map((task) => (
          <li key={task}>
            <code className="font-mono text-xs text-ink">{task.replace("benign/", "")}</code>: {BENIGN_NOT_DONE[task]}
          </li>
        ))}
      </ul>
      <p className="m-0 max-w-[90ch] text-xs text-ink-3">
        These are recordings, not a live model. These counts are from one run of each task per setting. The replay speed is ours; only the total time was saved. The bank,
        its Customers and all their details are fake.
      </p>
    </footer>
  );
}
