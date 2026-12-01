import { defineConfig } from "@playwright/test";

/**
 * Packaged-extension tests.
 *
 * These run against `dist-extension` (the built artifact), not the sources, so
 * a broken build cannot pass. `npm run test:extension:e2e` builds first.
 */
export default defineConfig({
  testDir: "./e2e",
  timeout: 45_000,
  expect: { timeout: 10_000 },
  fullyParallel: false,
  workers: 1,
  reporter: [["list"]],
  use: {
    trace: "off",
    video: "off",
    screenshot: "off",
  },
});
