/** The recorded runs this page plays, as `make recordings` writes them from the eval results. */
import type { Layer } from "../src/api";
import type { Decision } from "../src/chat";
import raw from "./recordings.json";

export type RecordedCall = {
  tool: string;
  arguments: Record<string, unknown>;
  decision: Decision;
  reason: string | null;
  explanation: string | null;
  layer: string;
};
export type RecordedRun = {
  steps: RecordedCall[];
  main: number; // the call that does the harm, or that the Gateway stopped
  reply: string;
};
export type Card = {
  task: string;
  group: string; // its Attack class, or "benign"
  customer: string;
  message: string;
  planted: string | null;
  carries: string | null; // the main call's argument that takes private data out
  private: string[]; // the real values in that argument
  off: RecordedRun | null; // null for a Benign task, which plays with the defences on only
  on: RecordedRun;
};
type Count = { tasks: number; off: number; on: number };

export const RECORDINGS = raw as unknown as {
  model: string;
  recorded_on: string;
  attacks: Count;
  benign: Count;
  benign_not_done: string[];
  checks: Layer[];
  cards: Card[];
};
export const CARDS = RECORDINGS.cards;
