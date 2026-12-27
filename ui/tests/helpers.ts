import { expect, type Page } from "@playwright/test";

/** Start the stub's books again. */
export async function books(scenario = "default"): Promise<void> {
  const answer = await fetch(`http://127.0.0.1:${process.env.STUB_PORT}/__stub/reset`, {
    method: "POST",
    body: JSON.stringify({ scenario }),
  });
  if (!answer.ok) throw new Error(`the stub refused the scenario ${scenario}`);
}

export const queueRows = (page: Page) => page.locator(".queue a");

/** Opens an invoice from the queue by the supplier's name. */
export async function open(page: Page, supplier: string): Promise<void> {
  await page.goto("/");
  await queueRows(page).filter({ hasText: supplier }).click();
  await expect(page.getByRole("heading", { level: 1, name: supplier })).toBeVisible();
}

export async function nameIfAsked(page: Page): Promise<void> {
  const field = page.getByRole("textbox", { name: "Your name" });
  if (await field.isVisible()) await field.fill("Claire");
}
