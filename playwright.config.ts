import { defineConfig } from "@playwright/test";

// Recording config for the demo walkthrough (scripts/record_demo.spec.ts).
// Needs the API (:8000) and dashboard (:5173) running; see DEMO_SCRIPT.md.
export default defineConfig({
  testDir: "./scripts",
  testMatch: /record_demo\.spec\.ts/,
  timeout: 6 * 60_000,
  workers: 1,
  reporter: [["list"]],
  outputDir: "demo-output/test-results",
  use: {
    baseURL: process.env.DEMO_BASE_URL ?? "http://localhost:5173",
    // Uses the installed Google Chrome; set DEMO_BROWSER_CHANNEL="" to use Playwright's bundled Chromium instead.
    channel: process.env.DEMO_BROWSER_CHANNEL ?? "chrome",
    viewport: { width: 1920, height: 1080 },
    video: { mode: "on", size: { width: 1920, height: 1080 } },
    colorScheme: "dark",
    actionTimeout: 30_000,
  },
});
