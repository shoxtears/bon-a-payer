import { expect, test } from "@playwright/test";
import { books, queueRows } from "./helpers";

/** ``pnpm screenshots`` writes the five screens to ``.plan/reports/ui``. */
test.skip(!process.env.SCREENSHOTS, "only on request");

const OUT = "../.plan/reports/ui";
const SIZES = { "1280": { width: 1280, height: 800 }, "390": { width: 390, height: 844 } };

for (const [size, viewport] of Object.entries(SIZES)) {
  for (const scheme of ["light", "dark"] as const) {
    test(`screens at ${size}, ${scheme}`, async ({ page, context, baseURL }) => {
      await books();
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
      await queueRows(page).filter({ hasText: "Fournitures Calovmont" }).click();
      await expect(page.locator(".box").first()).toBeVisible();
      await shot("invoice");
      await page.goto("/?view=unresolved");
      await queueRows(page).first().click();
      await expect(page.getByRole("heading", { name: "Audit trail" })).toBeVisible();
      await shot("reconciliation");
      await page.goto("/control");
      await expect(page.getByRole("heading", { name: "Dial" })).toBeVisible();
      await shot("control");
      await page.goto("/exceptions");
      await expect(page.locator(".cases > li").first()).toBeVisible();
      await shot("exceptions");
    });
  }
}
