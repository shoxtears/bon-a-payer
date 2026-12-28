import { expect, test } from "@playwright/test";
import { books } from "./helpers";

for (const [width, side] of [
  [1280, "side by side"],
  [390, "one under the other"],
] as const) {
  test(`the three programs stand ${side} at ${width} px`, async ({ page }) => {
    if (!process.env.BAP_UI_URL) await books();
    await page.setViewportSize({ width, height: 844 });
    await page.goto("/");
    await page.getByRole("link", { name: "Lost answer" }).click();

    const names = page.locator(".walk h2");
    await expect(names).toHaveText([/send it again/, /look in the ERP first/, /asks a person/]);
    await expect(page.getByRole("list", { name: "Ledger" }).last().getByRole("listitem")).toHaveCount(
      1,
    );
    const boxes = await Promise.all((await names.all()).map((name) => name.boundingBox()));
    const [first, second] = boxes.map((box) => box!);
    if (width === 1280) expect(second!.x).toBeGreaterThan(first!.x + 100);
    else expect(second!.y).toBeGreaterThan(first!.y + 100);
    const overflow = await page.evaluate(
      () => document.documentElement.scrollWidth - window.innerWidth,
    );
    expect(overflow).toBeLessThanOrEqual(0);
  });
}
