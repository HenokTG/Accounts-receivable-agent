import { defineConfig } from "@playwright/test";

/**
 * Needs a running app without any keys, because it starts the demo again and again:
 * docker compose up --build, then npm run e2e
 */
export default defineConfig({
  testDir: "e2e",
  workers: 1, // every test plays the same week in the same database
  timeout: 60_000,
  expect: { timeout: 10_000 },
  reporter: "list",
  use: {
    baseURL: process.env.E2E_URL ?? "http://localhost:8000",
    // For example msedge. Without it, Playwright uses its own Chromium.
    ...(process.env.E2E_BROWSER && { channel: process.env.E2E_BROWSER }),
    trace: "retain-on-failure",
  },
  projects: [
    { name: "desktop", use: { viewport: { width: 1280, height: 900 } } },
    {
      name: "phone",
      use: {
        viewport: { width: 375, height: 812 },
        deviceScaleFactor: 2,
        isMobile: true,
        hasTouch: true,
      },
    },
  ],
});
