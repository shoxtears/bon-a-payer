import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page } from "@playwright/test";
import { books, queueRows } from "./helpers";

const SCREENS: Record<string, (page: Page) => Promise<void>> = {
  queue: async (page) => {
    await page.goto("/");
    await expect(queueRows(page).first()).toBeVisible();
  },
  invoice: async (page) => {
    await page.goto("/");
    await queueRows(page).first().click();
    await expect(page.getByRole("heading", { name: "Checks" })).toBeVisible();
  },
  reconciliation: async (page) => {
    await page.goto("/?view=unresolved");
    await queueRows(page).first().click();
    await expect(page.getByRole("heading", { name: "Audit trail" })).toBeVisible();
  },
  control: async (page) => {
    await page.goto("/control");
    await expect(page.getByRole("heading", { name: "Dial" })).toBeVisible();
  },
  exceptions: async (page) => {
    await page.goto("/exceptions");
    await expect(page.locator(".cases > li").first()).toBeVisible();
  },
};

for (const scheme of ["light", "dark"] as const) {
  for (const [name, show] of Object.entries(SCREENS)) {
    test(`axe finds no serious problem on ${name}, ${scheme}`, async ({ page }) => {
      if (!process.env.BAP_UI_URL) await books();
      await page.emulateMedia({ colorScheme: scheme });
      await show(page);
      const { violations } = await new AxeBuilder({ page }).analyze();
      const serious = violations.filter((v) => v.impact === "serious" || v.impact === "critical");
      expect(serious.map((v) => `${v.id}: ${v.nodes.map((n) => n.target).join(" ")}`)).toEqual([]);
    });
  }
}
