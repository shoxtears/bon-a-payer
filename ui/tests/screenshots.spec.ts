import { expect, test } from "@playwright/test";
import { books, queueRows } from "./helpers";

/**
 * ``pnpm screenshots`` writes every screen to ``SCREENSHOTS_DIR``, by default
 * ``.plan/reports/ui``: from the stub, or with ``BAP_UI_URL`` from the running demo.
 */
test.skip(!process.env.SCREENSHOTS, "only on request");

const OUT = process.env.SCREENSHOTS_DIR ?? "../.plan/reports/ui";
const SIZES = { "1280": { width: 1280, height: 800 }, "390": { width: 390, height: 844 } };
const running = Boolean(process.env.BAP_UI_URL);

for (const [size, viewport] of Object.entries(SIZES)) {
  for (const scheme of ["light", "dark"] as const) {
    test(`screens at ${size}, ${scheme}`, async ({ page, context, baseURL }) => {
      if (!running) await books();
      await context.addCookies([{ name: "bap_name", value: "Claire", url: baseURL }]);
      await page.setViewportSize(viewport);
      await page.emulateMedia({ colorScheme: scheme });
      const shot = async (name: string) => {
        await page.waitForLoadState("load");
        await page.evaluate(() => document.fonts.ready);
        await expect(page.locator("img").first())
          .toHaveJSProperty("complete", true, { timeout: 2000 })
          .catch(() => {});
        await page.screenshot({ path: `${OUT}/${name}-${size}-${scheme}.png` });
      };

      await page.goto("/");
      await expect(queueRows(page).first()).toBeVisible();
      await shot("queue");
      // The demo: the oldest waiting invoice. The stub: the one with a bank account to see.
      const waiting = running ? queueRows(page) : queueRows(page).filter({ hasText: "Calovmont" });
      await waiting.first().click();
      await expect(page.locator(".box, .xml .marked").first()).toBeVisible();
      await shot("invoice");
      await page.goto("/reconciliation");
      await expect(page.getByRole("heading", { level: 1 })).toBeAttached();
      await shot("reconciliation-list");
      if (running) {
        await page.goto("/?view=posted");
        await queueRows(page).first().click();
        await page.getByRole("link", { name: "Follow the posting" }).click();
      } else {
        await page.goto("/?view=unresolved");
        await queueRows(page).first().click();
      }
      await expect(page.getByRole("heading", { name: "Audit trail" })).toBeVisible();
      await shot("reconciliation");
      await page.goto("/control");
      await expect(page.getByRole("heading", { name: "Dial" })).toBeVisible();
      await shot("control");
      await page.goto("/exceptions");
      await expect(page.getByRole("heading", { level: 1 })).toBeAttached();
      await shot("exceptions");
      await page.goto("/walkthrough");
      await expect(page.getByRole("heading", { level: 1 })).toBeAttached();
      await page.evaluate(() => document.fonts.ready);
      await page.screenshot({ path: `${OUT}/walkthrough-${size}-${scheme}.png`, fullPage: true });
    });
  }
}
