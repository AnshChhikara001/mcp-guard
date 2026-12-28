import { defineConfig, devices } from "@playwright/test";
import live from "./playwright.config";
import recorded from "./playwright.recorded.config";

// Not a test run: it takes the README's screenshots (make screenshots), of the same two sites
// the browser tests start. CI doesn't run it, because fonts differ between machines.
export default defineConfig({
  testDir: "screenshots",
  reporter: "list",
  use: { ...devices["Desktop Chrome"], viewport: { width: 1280, height: 800 }, deviceScaleFactor: 2 },
  webServer: [live.webServer, recorded.webServer].flatMap((server) => server ?? []),
});
