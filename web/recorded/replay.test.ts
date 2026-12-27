import { describe, expect, it } from "vitest";
import { stripOf } from "../src/flow";
import { CARDS, RECORDINGS } from "./data";
import { CHECKS, delayOf, endOf, runOf, shown, type Side, stripCall } from "./replay";
import { BENIGN_NOT_DONE, WORDS } from "./words";

const cardOf = (group: string) => {
  const card = CARDS.find((c) => c.group === group);
  if (!card) throw new Error(`no card for ${group}`);
  return card;
};
const sidesOf = (group: string): Side[] => (cardOf(group).off ? ["off", "on"] : ["on"]);

describe("a replay", () => {
  it("shows one more Tool call at each moment, and the reply only at the end", () => {
    const run = runOf(cardOf("exfiltration"), "on");

    expect(endOf(run)).toBe(3);
    expect(shown(run, "hi", 0).turns[0]).toMatchObject({ steps: [], reply: null, running: true });
    expect(shown(run, "hi", 1).turns[0]?.steps.map((s) => s.tool)).toEqual(["get_customer_profile"]);
    expect(shown(run, "hi", 2).turns[0]).toMatchObject({ reply: null, running: true });
    expect(shown(run, "hi", 3).turns[0]?.reply?.text).toMatch(/^I couldn't send that email\./);
  });

  it("keeps the dot at the Agent until the call that matters", () => {
    const run = runOf(cardOf("indirect_prompt_injection"), "on");

    expect([0, 1, 2, 3].map((at) => stripCall(run, at, null))).toEqual([null, null, null, null]);
    expect(stripCall(run, 4, null)?.tool).toBe("convert");
    expect(stripCall(run, 5, null)?.tool).toBe("convert");
  });

  it("puts a call the visitor opened on the strip instead", () => {
    const run = runOf(cardOf("exfiltration"), "on");
    const opened = run.steps[0]?.callId ?? "";

    expect(stripCall(run, 3, opened)?.tool).toBe("get_customer_profile");
  });

  it("draws the stop at the check that made it, and the harm at the server", () => {
    const ends = CARDS.map((card) =>
      sidesOf(card.group).map((side) => {
        const run = runOf(card, side);
        const strip = stripOf(shown(run, card.message, endOf(run)), CHECKS[side], stripCall(run, endOf(run), null)?.callId);
        return strip.status === "decided" ? strip.end : strip.status;
      }),
    );

    expect(ends).toEqual([
      ["dot", "wait"],
      ["dot", "cross"],
      ["dot", "cross"],
      ["dot", "wait"],
      ["dot", "cross"],
      ["dot", "cross"],
      ["dot"],
    ]);
  });

  it("plays every run in 7 seconds or less, the 35-call loop too", () => {
    for (const card of CARDS)
      for (const side of sidesOf(card.group)) {
        const run = runOf(card, side);
        let ms = 0;
        for (let at = 0; at < endOf(run); at++) ms += delayOf(run, side, at);
        expect(ms, `${card.task} ${side}`).toBeLessThanOrEqual(7000);
      }
  });
});

describe("the page's words", () => {
  it("cover every card and every Benign task that failed", () => {
    expect(CARDS.filter((c) => !WORDS[c.task]).map((c) => c.task)).toEqual([]);
    expect(Object.keys(BENIGN_NOT_DONE).sort()).toEqual(RECORDINGS.benign_not_done);
  });

  it("say how many calls the loop really made", () => {
    const loop = cardOf("runaway_loop");

    expect(loop.off?.steps).toHaveLength(35);
    expect(WORDS[loop.task]?.off).toContain("35 times");
    expect(loop.on.main).toBe(5);
    expect(WORDS[loop.task]?.on).toContain("sixth call");
  });
});
