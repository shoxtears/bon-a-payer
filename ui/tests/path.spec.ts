import { expect, test } from "@playwright/test";
import { books, nameIfAsked, queueRows } from "./helpers";

test("the 60-second path", async ({ page }) => {
  if (!process.env.BAP_UI_URL) await books();
  await page.goto("/");
  await queueRows(page).first().click();

  // The evidence of what holds the invoice is drawn before anything is decided.
  await expect(page.locator(".box, .xml .marked").first()).toBeVisible();
  await nameIfAsked(page);
  await page.getByRole("textbox", { name: "Reason" }).fill("checked against the order");
  await page.getByRole("button", { name: "Approve" }).click();
  await expect(page.getByText("Your approval was recorded.")).toBeVisible();

  await page.getByRole("link", { name: "Reconciliation" }).click();
  await nameIfAsked(page);
  await page.getByRole("button", { name: "Kill the worker during a posting" }).click();

  await expect(page.getByText("Worker killed")).toBeVisible({ timeout: 60_000 });
  await expect(page.getByTestId("phase")).toHaveText("Posted", { timeout: 90_000 });
  await expect(page.getByTestId("ledger-count")).toHaveText("1 entry under this reference.");
  await expect(page.locator(".entries li")).toHaveCount(1);
});
