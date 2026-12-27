/** Vercel must publish the recorded demo, never the live chat, which needs our servers (ADR 0008). */
import { readFileSync } from "node:fs";
import { basename } from "node:path";
import { expect, test } from "vitest";
import recordedSite from "../vite.recorded.config";

const readJson = (name: string) => JSON.parse(readFileSync(new URL(`../${name}`, import.meta.url), "utf8"));

test("Vercel builds the recorded demo and serves the folder that build writes", () => {
  const vercel = readJson("vercel.json");

  expect(vercel.buildCommand).toBe("npm run build:recorded");
  expect(readJson("package.json").scripts["build:recorded"]).toContain("--config vite.recorded.config.ts");
  expect(vercel.outputDirectory).toBe(basename(recordedSite.build?.outDir ?? ""));
});
