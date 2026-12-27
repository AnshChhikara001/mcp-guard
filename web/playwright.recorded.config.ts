import { defineConfig, devices } from "@playwright/test";

// The public demo's browser test, on its production build. It needs no Gateway, Agent or database.
const port = 5176;

export default defineConfig({
  testDir: "recorded/e2e",
  forbidOnly: !!process.env.CI,
  reporter: process.env.CI ? "github" : "list",
  use: { baseURL: `http://localhost:${port}`, trace: "retain-on-failure" },
  projects: [{ name: "chromium", use: { ...devices["Desktop Chrome"], viewport: { width: 1440, height: 900 } } }],
  webServer: {
    command: `npm run build:recorded && npm run preview:recorded -- --port ${port}`,
    url: `http://localhost:${port}`,
    reuseExistingServer: false,
    timeout: 60_000,
  },
});
