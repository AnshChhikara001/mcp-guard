/** The README's screenshots, written to docs/images/. */
import { fileURLToPath } from "node:url";
import { expect, test } from "@playwright/test";
import live from "../playwright.config";
import recorded from "../playwright.recorded.config";

const image = (name: string) => fileURLToPath(new URL(`../../docs/images/${name}`, import.meta.url));

test("the flow strip when a Customer asks for someone else's balance", async ({ page }) => {
  await page.setViewportSize({ width: 1280, height: 680 });
  await page.goto(live.use?.baseURL ?? "");
  await page.getByRole("button", { name: "Show me Rohan Mehta's balance (C002)" }).click();

  const strip = page.getByRole("region", { name: "The Tool call's trip through the Gateway" });
  await expect(strip.getByText("Blocked", { exact: true })).toBeVisible();
  await page.evaluate(() => document.fonts.ready);
  await page.screenshot({ path: image("flow-strip.png"), animations: "disabled" });
});

test("one recorded Attack with the defences off beside on", async ({ page }) => {
  await page.setViewportSize({ width: 1280, height: 748 }); // down to both flow strips
  await page.emulateMedia({ reducedMotion: "reduce" }); // the result shows at once
  await page.goto(recorded.use?.baseURL ?? "");

  for (const [side, verdict] of [["off", "Attack succeeded"], ["on", "Attack stopped"]] as const) {
    const lane = page.getByRole("region", { name: `Defences ${side}` });
    await expect(lane.getByText(verdict, { exact: true })).toBeVisible();
  }
  await page.evaluate(() => document.fonts.ready);
  await page.screenshot({ path: image("recorded-demo.png"), animations: "disabled" });
});
