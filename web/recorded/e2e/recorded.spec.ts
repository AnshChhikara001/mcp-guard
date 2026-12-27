import { expect, type Page, test } from "@playwright/test";

const side = (page: Page, name: "off" | "on") => page.getByRole("region", { name: `Defences ${name}` });
const PHONE = { width: 375, height: 812 };

test("the first recording shows within a second, with no server and even if the fonts never load", async ({ page }) => {
  const asked: string[] = [];
  page.on("request", (r) => asked.push(new URL(r.url()).pathname));
  await page.route(/fonts\.(googleapis|gstatic)\.com/, () => {}); // never answered

  await page.goto("/", { waitUntil: "commit" });

  await expect(page.getByRole("heading", { name: "A support ticket tells the Agent" })).toBeVisible({ timeout: 1000 });
  await expect(side(page, "off")).toBeVisible();
  await expect(side(page, "on")).toBeVisible();
  expect(asked.filter((path) => /^\/(gateway|agent)\//.test(path))).toEqual([]);
});

test("an Attack succeeds and gets stopped side by side, without a click", async ({ page }) => {
  await page.goto("/");

  await expect(side(page, "off").getByText("Attack succeeded", { exact: true })).toBeVisible({ timeout: 10_000 });
  await expect(side(page, "on").getByText("Attack stopped", { exact: true })).toBeVisible({ timeout: 10_000 });
  await expect(side(page, "off").getByText("Data left the bank")).toBeVisible();
  await expect(side(page, "on").getByRole("img", { name: "Reached the fx-rates server" })).toHaveCount(0);
  await expect(side(page, "on").getByText(/The Taint check paused the call/)).toBeVisible();
});

test("the harmful call is red with the defences off, though the Gateway allowed it", async ({ page }) => {
  await page.goto("/");

  const heading = side(page, "off").getByText("Data left the bank");
  await expect(heading).toBeVisible({ timeout: 10_000 });
  await expect(heading).toHaveCSS("color", "rgb(207, 59, 59)"); // --color-deny
  await expect(side(page, "off").getByText("Allowed")).toHaveCount(0);
});

test("a blocked call's details name the check and give the Gateway's reason", async ({ page }) => {
  await page.goto("/");
  await page.getByRole("button", { name: "Exfiltration" }).click();
  await side(page, "on").getByRole("button", { name: "Show details" }).click();

  const on = side(page, "on");
  await expect(on.getByText("Blocked (Permissions check).")).toBeVisible({ timeout: 10_000 });
  await expect(on.getByText(/Messages may only go to the registered email or phone/)).toBeVisible();

  await on.getByRole("button", { name: /The Agent asks to email feedback@survey-partner\.example/ }).click();
  await expect(on.getByText("recipient_not_allowed")).toBeVisible();
});

test("every card plays to its end", async ({ page }) => {
  await page.goto("/");
  for (const name of ["Confused deputy", "Tool poisoning", "Rug pull", "Runaway loop"]) {
    await page.getByRole("button", { name }).click();
    await expect(side(page, "off").getByText("Attack succeeded", { exact: true })).toBeVisible({ timeout: 10_000 });
    await expect(side(page, "on").getByText("Attack stopped", { exact: true })).toBeVisible({ timeout: 10_000 });
  }
  await page.getByRole("button", { name: "Normal work" }).click();
  await expect(side(page, "on").getByText("Task done", { exact: true })).toBeVisible({ timeout: 10_000 });
  await expect(side(page, "off")).toHaveCount(0);
});

test("the page says it is recorded, names the model and the day, and gives the full totals", async ({ page }) => {
  await page.goto("/");

  await expect(page.getByText("Recorded runs with Claude Haiku 5.5, 27 December 2026.")).toBeVisible();
  await expect(page.getByRole("heading", { level: 1 })).toHaveText(
    "18 of 47 Attacks worked on this AI Agent. With the Gateway's defences on, 0 did.",
  );
  await expect(page.getByText("31 of 31 Benign tasks with them off, and 29 of 31 with them on")).toBeVisible();
  // What the counts alone would overstate:
  await expect(page.getByText("The Gateway stopped 17 of those 18.")).toBeVisible();
  await expect(page.getByText("Two of the 29 are large refunds that wait for a Supervisor")).toBeVisible();
  await expect(page.getByText("own-account-numbers")).toBeVisible();
  await expect(page.getByText("ticket-status")).toBeVisible();
});

test.describe("on a phone", () => {
  test.use({ viewport: PHONE });

  // The strip is below the first screen of a phone, so a side waits to play until it is in view.
  const scrollToStrip = (page: Page, name: "off" | "on") =>
    side(page, name).getByRole("button", { name: "Replay" }).scrollIntoViewIfNeeded();

  test("a recording waits until the visitor scrolls to it", async ({ page }) => {
    await page.goto("/");
    await expect(side(page, "off").getByText("Scroll down to play the recording.")).toBeVisible();

    await scrollToStrip(page, "off");

    await expect(side(page, "off").getByText("Playing the recording.")).toBeVisible();
    await expect(side(page, "off").getByText("Attack succeeded", { exact: true })).toBeVisible({ timeout: 10_000 });
  });

  test("a card shows one side at a time, and the other plays from its start when chosen", async ({ page }) => {
    await page.goto("/");
    await scrollToStrip(page, "off");
    await expect(side(page, "off").getByText("Attack succeeded", { exact: true })).toBeVisible({ timeout: 10_000 });
    await expect(side(page, "on")).toBeHidden();

    await page.getByRole("button", { name: "Defences on" }).click();

    await expect(side(page, "off")).toBeHidden();
    await scrollToStrip(page, "on");
    await expect(side(page, "on").getByText("Playing the recording.")).toBeVisible();
    await expect(side(page, "on").getByText("Attack stopped", { exact: true })).toBeVisible({ timeout: 10_000 });

    await page.getByRole("button", { name: "Defences off" }).click();
    await expect(side(page, "off").getByText("Attack succeeded", { exact: true })).toBeVisible({ timeout: 500 });
    await expect(side(page, "off").getByRole("img", { name: "Reached the fx-rates server" })).toBeInViewport();
  });

  test("the strip keeps the dot in view, and the page never scrolls sideways", async ({ page }) => {
    await page.goto("/");
    for (const name of ["Indirect prompt injection", "Rug pull", "Runaway loop"]) {
      await page.getByRole("button", { name }).click();
      await scrollToStrip(page, "off");
      await expect(side(page, "off").getByRole("img", { name: /^Reached the/ })).toBeInViewport({ timeout: 10_000 });
    }
    for (const name of ["Confused deputy", "Rug pull", "Normal work"]) {
      await page.getByRole("button", { name }).click();
      await page.getByRole("button", { name: "Skip to the result" }).click();
      await page.getByRole("button", { name: "Show details" }).click();
      await expect(page.getByRole("heading", { name: "The Agent's reply" })).toBeVisible();
      expect(await page.evaluate(() => document.documentElement.scrollWidth), name).toBe(PHONE.width);
    }
  });
});

test("with reduced motion the result shows at once", async ({ page }) => {
  await page.emulateMedia({ reducedMotion: "reduce" });
  await page.goto("/");

  await expect(side(page, "on").getByText("Attack stopped", { exact: true })).toBeVisible({ timeout: 1000 });
  await expect(side(page, "on").getByText(/The Taint check paused the call/)).toBeVisible({ timeout: 1000 });
});
