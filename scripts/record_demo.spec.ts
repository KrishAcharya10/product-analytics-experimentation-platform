/**
 * Automated, recorded walkthrough of the four demo screens at a human pace.
 *
 *   npx playwright test --config=playwright.config.ts      (or: npm run demo:record)
 *
 * Output: demo-output/lumen-demo.webm (1920×1080). Requires the API on :8000 and the dashboard on :5173 with the
 * seeded database (`make demo` or `npm run demo`). The Live pipeline step sends real events, so each recording also
 * exercises the backend for real.
 *
 * Timing marks in the comments match the sections of DEMO_SCRIPT.md.
 */
import { expect, test, type Locator, type Page } from "@playwright/test";
import { mkdirSync } from "node:fs";

const OUT = "demo-output/lumen-demo.webm";
const PACE = Number(process.env.DEMO_PACE ?? 1); // 1 = narration pace; 0.5 = quick check

const hold = (page: Page, ms: number) => page.waitForTimeout(ms * PACE);

/** A visible cursor and click ripple, because headless video does not show the system pointer. */
async function installCursor(page: Page) {
  await page.addInitScript(() => {
    const boot = () => {
      if (document.getElementById("__demo_cursor")) return;
      const c = document.createElement("div");
      c.id = "__demo_cursor";
      Object.assign(c.style, {
        position: "fixed", left: "0px", top: "0px", width: "18px", height: "18px", marginLeft: "-9px", marginTop: "-9px",
        borderRadius: "50%", background: "rgba(255,255,255,0.92)", border: "2px solid #ff7a2e", zIndex: "2147483647",
        pointerEvents: "none", boxShadow: "0 0 14px rgba(255,122,46,0.6)", transition: "transform 120ms ease",
      });
      document.body.appendChild(c);
      document.addEventListener("mousemove", (e) => { c.style.left = `${e.clientX}px`; c.style.top = `${e.clientY}px`; }, true);
      document.addEventListener("mousedown", (e) => {
        c.style.transform = "scale(0.7)";
        const r = document.createElement("div");
        Object.assign(r.style, {
          position: "fixed", left: `${e.clientX - 22}px`, top: `${e.clientY - 22}px`, width: "44px", height: "44px",
          borderRadius: "50%", border: "2px solid #ff7a2e", zIndex: "2147483646", pointerEvents: "none",
          transition: "transform 450ms ease-out, opacity 450ms ease-out",
        });
        document.body.appendChild(r);
        requestAnimationFrame(() => { r.style.transform = "scale(1.8)"; r.style.opacity = "0"; });
        setTimeout(() => r.remove(), 500);
      }, true);
      document.addEventListener("mouseup", () => { c.style.transform = "scale(1)"; }, true);
    };
    if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", boot); else boot();
  });
}

/** Glide the pointer to an element, pause briefly, click: reads as a person on video. */
async function humanClick(page: Page, target: Locator) {
  await target.scrollIntoViewIfNeeded();
  const box = await target.boundingBox();
  if (!box) throw new Error("target not visible");
  await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2, { steps: 28 });
  await hold(page, 350);
  await page.mouse.down();
  await page.mouse.up();
}

/** Smoothly scroll so the element's top sits near the top of the viewport. */
async function glideTo(page: Page, target: Locator, offset = 110) {
  await target.evaluate((el, off) => {
    const y = el.getBoundingClientRect().top + window.scrollY - off;
    window.scrollTo({ top: y, behavior: "smooth" });
  }, offset);
  await page.waitForTimeout(900);
}

async function glideTop(page: Page) {
  await page.evaluate(() => window.scrollTo({ top: 0, behavior: "smooth" }));
  await page.waitForTimeout(900);
}

test("Lumen demo walkthrough", async ({ page }) => {
  mkdirSync("demo-output", { recursive: true });
  await installCursor(page);
  await page.mouse.move(960, 540);

  // ---- 0:00–0:20  The problem & use case -----------------------------------------------------------------------
  await page.goto("/guide?demo=1");
  await expect(page.getByRole("heading", { name: "Should we ship the new checkout?" })).toBeVisible();
  await expect(page.getByText("API connected")).toBeVisible();
  await page.mouse.move(700, 300, { steps: 30 });
  await hold(page, 5000);
  await glideTo(page, page.getByRole("heading", { name: "Six steps, in this order" }), 60);
  await hold(page, 4000);

  // ---- 0:20–1:15  Live walkthrough: the decision -----------------------------------------------------------------
  await glideTop(page);
  await humanClick(page, page.getByRole("link", { name: "2. The decision" }));
  await expect(page.getByRole("heading", { name: "Checkout redesign v2" })).toBeVisible();
  await expect(page.getByText("Variance reduction with CUPED")).toBeVisible({ timeout: 60_000 });
  await hold(page, 2500);
  await glideTo(page, page.getByRole("heading", { name: "Recommendation" }));
  await hold(page, 4500);
  await glideTo(page, page.getByRole("heading", { name: "Variance reduction with CUPED" }));
  await hold(page, 5000);
  await glideTo(page, page.getByRole("heading", { name: "Sample ratio mismatch" }));
  await hold(page, 4000);
  await glideTo(page, page.getByRole("heading", { name: "Relative lift with 95% confidence intervals" }));
  await hold(page, 4000);

  // ---- 1:15–1:45  Edge cases: a broken experiment, then bad data and failures in the live pipeline ---------------
  await glideTop(page);
  await humanClick(page, page.locator('[data-demo="to-broken"]'));
  await expect(page.locator('[data-demo="withheld"]')).toBeVisible({ timeout: 60_000 });
  await hold(page, 5500);

  await humanClick(page, page.getByRole("link", { name: "3. Live pipeline" }));
  await expect(page.getByRole("heading", { name: "Live pipeline" })).toBeVisible();
  await hold(page, 1500);
  await humanClick(page, page.locator('[data-demo="run-live"]'));
  for (const step of ["ingest", "retry", "bad", "transform", "erase", "peek"]) {
    const el = page.locator(`[data-step="${step}"]`);
    await expect(el).not.toHaveAttribute("data-state", /idle|running/, { timeout: 60_000 });
    await expect(el).not.toHaveAttribute("data-state", "error");
    await hold(page, step === "bad" || step === "peek" ? 3500 : 1800);
  }
  await glideTop(page);
  await hold(page, 3000);

  // ---- 1:45–2:00  Architecture & benchmarks ------------------------------------------------------------------------
  await humanClick(page, page.getByRole("link", { name: "4. Architecture" }));
  await expect(page.getByRole("heading", { name: "Architecture" })).toBeVisible();
  await expect(page.getByText("Measured, not claimed")).toBeVisible({ timeout: 30_000 });
  await hold(page, 5000);
  await glideTo(page, page.getByRole("heading", { name: "Measured, not claimed" }), 80);
  await hold(page, 5000);

  const video = page.video();
  await page.close();
  if (video) await video.saveAs(OUT);
});
