import { expect, test } from "@playwright/test";
import { books, open, queueRows } from "./helpers";

test.beforeEach(async ({ context, baseURL }) => {
  await books();
  await context.addCookies([{ name: "bap_name", value: "Claire", url: baseURL }]);
});

const reason = "Fill the reason";

test("j and k move through the queue and Enter opens the invoice", async ({ page }) => {
  await page.goto("/");
  await expect(queueRows(page).first()).toBeVisible();
  await page.keyboard.press("j");
  await expect(queueRows(page).nth(0)).toBeFocused();
  await page.keyboard.press("j");
  await expect(queueRows(page).nth(1)).toBeFocused();
  await page.keyboard.press("k");
  await expect(queueRows(page).nth(0)).toBeFocused();
  await page.keyboard.press("Enter");
  await expect(page).toHaveURL(/\/invoices\/[0-9a-f]{64}$/);
});

test("the queue is read over every page of the list, oldest first", async ({ page }) => {
  await page.goto("/");
  await expect(queueRows(page)).toHaveCount(9);
  await expect(queueRows(page).first()).toContainText("Manufacture Vexitnard SARL");
  await page.getByRole("link", { name: /^Posted/ }).click();
  await expect(queueRows(page)).toHaveCount(4);
  await expect(queueRows(page).first()).toContainText("BAP-");
});

test("the selected check draws its evidence, and another value moves the box", async ({ page }) => {
  await open(page, "Fournitures Calovmont SARL");
  const bank = page.getByRole("button", { name: /Bank account/ });
  await expect(bank).toHaveAttribute("aria-pressed", "true");
  await expect(page.locator(".box")).toHaveCount(1);
  const before = await page.locator(".box").boundingBox();
  await page.getByRole("button", { name: /^Invoice number/ }).click();
  await expect(page.locator(".box").first()).toBeVisible();
  expect((await page.locator(".box").first().boundingBox())?.y).not.toBe(before?.y);
});

test("an XML invoice shows its values with their XPaths", async ({ page }) => {
  await open(page, "Entrepôts Fenemvin SL");
  await expect(page.getByText("This file is XML and has no page.")).toBeVisible();
  await expect(page.locator(".xpath").first()).toContainText("/");
  await page.getByRole("button", { name: /^Invoice number/ }).click();
  await expect(page.locator(".xml .marked")).not.toHaveCount(0);
});

test("a correction is sent in the API's format and the invoice is posted", async ({ page }) => {
  await open(page, "Fournitures Calovmont SARL");
  await page.getByText("Correct a value").click();
  await page.getByRole("textbox", { name: "Total incl. VAT" }).fill("1 234,56");
  await page.getByRole("textbox", { name: "Reason" }).fill(reason);
  await page.getByRole("button", { name: "Approve" }).click();
  await expect(page.getByText("Your approval was recorded.")).toBeVisible();
  await expect(page.getByRole("button", { name: /^Total incl\. VAT/ })).toContainText("1 234,56");
  await expect(page.locator("p.phase")).toContainText("Posted.");
});

test("a refused review shows the API's sentence and keeps what was typed", async ({ page }) => {
  await open(page, "Fournitures Calovmont SARL");
  await books("refused");
  await page.getByRole("textbox", { name: "Reason" }).fill(reason);
  await page.getByRole("button", { name: "Approve" }).click();
  await expect(page.getByRole("alert").filter({ hasText: "waiting" })).toHaveText(
    "this invoice is not waiting for a review",
  );
  await expect(page.getByRole("textbox", { name: "Reason" })).toHaveValue(reason);
});

test("a 422 shows the field that the API names", async ({ page }) => {
  await books("invalid");
  await open(page, "Fournitures Calovmont SARL");
  await page.getByRole("textbox", { name: "Reason" }).fill(reason);
  await page.getByRole("button", { name: "Reject" }).click();
  await expect(page.getByText("corrections.total_gross: Input should be")).toBeVisible();
});

test("an unresolved posting says what to look up and takes the ledger day", async ({ page }) => {
  await page.goto("/?view=unresolved");
  await queueRows(page).first().click();
  await expect(page.getByText("It is not known whether the ERP booked")).toBeVisible();
  await expect(page.getByTestId("ledger-count")).toHaveText("No entry under this reference.");
  const yesterday = new Date(Date.now() - 86_400_000).toISOString().slice(0, 10);
  await page.getByLabel("Ledger day").fill(yesterday);
  await page.getByRole("textbox", { name: "Reason" }).fill(reason);
  await page.getByRole("button", { name: "Settle on this ledger" }).click();
  await expect(page.getByTestId("phase")).toHaveText("Posted");
  await expect(page.getByTestId("ledger-count")).toHaveText("1 entry under this reference.");
});

test("a ledger that cannot be read is said, and nothing is guessed", async ({ page }) => {
  await books("erp-down");
  await page.goto("/?view=posted");
  await queueRows(page).first().click();
  await page.getByRole("link", { name: "Follow the posting" }).click();
  await expect(page.getByText("The ledger cannot be read: the ERP did not answer")).toBeVisible();
});

test("the demo button exists only in the demo", async ({ page }) => {
  await books("no-demo");
  await page.goto("/reconciliation");
  await expect(page.getByRole("heading", { name: "Not finished" })).toBeVisible();
  await expect(page.getByRole("button", { name: /Kill the worker/ })).toHaveCount(0);
});

test("the kill switch asks for a name and a confirmation", async ({ page, context }) => {
  await context.clearCookies();
  await page.goto("/control");
  await page.getByRole("button", { name: "Turn the kill switch on" }).click();
  await expect(page.getByText("On. Nothing is sent to the ERP.")).toHaveCount(0);
  const confirm = page.getByRole("button", { name: "Confirm: stop all posting" });
  await confirm.click();
  await expect(confirm).toBeVisible(); // the name is required
  await page.locator(".kill").getByRole("textbox", { name: "Your name" }).fill("Claire");
  await confirm.click();
  await expect(page.getByText("On. Nothing is sent to the ERP.")).toBeVisible();
  await expect(page.locator("header")).toContainText("Kill switch on");
});

test("an uncertified stop is unavailable and says why", async ({ page }) => {
  await books("uncertified");
  await page.goto("/control");
  const stop = page.locator(".stops > li").first();
  await expect(stop).toContainText("Not available: calibration certified no threshold");
  await expect(stop.getByRole("button")).toHaveCount(0);
  await expect(page.locator(".stops > li").nth(2)).toContainText("78,6 %");
  await expect(page.getByText("They certify nothing about other invoices.")).toBeVisible();
});

test("a certificate for other software makes every stop unavailable", async ({ page }) => {
  await books("stale");
  await page.goto("/control");
  await expect(page.getByText("No stop is certified")).toBeVisible();
  await expect(page.locator(".stops button")).toHaveCount(0);
  await page.getByRole("radio", { name: /Automatic/ }).check();
  await page.getByRole("button", { name: "Set mode" }).click();
  await expect(page.getByText("no threshold is certified for this software").last()).toBeVisible();
});

test("a case is taken, given back, and another person's stays theirs", async ({
  page,
  context,
  baseURL,
}) => {
  await page.goto("/exceptions");
  const first = page.locator(".cases > li").first();
  await first.getByRole("button", { name: "Take" }).click();
  await expect(first.locator(".holding")).toContainText("You");
  await context.addCookies([{ name: "bap_name", value: "Anna", url: baseURL }]);
  await page.reload();
  await expect(first.locator(".holding")).toContainText("Claire");
  await expect(first.locator(".holding button")).toHaveCount(0);
  await context.addCookies([{ name: "bap_name", value: "Claire", url: baseURL }]);
  await page.reload();
  await first.getByRole("button", { name: "Give back" }).click();
  await expect(first.locator(".holding")).toContainText("Nobody");
});

test("exceptions are oldest first and offer only what the state allows", async ({ page }) => {
  await page.goto("/exceptions");
  const rows = page.locator(".cases > li");
  await expect(rows).toHaveCount(5);
  await expect(rows.nth(0)).toContainText("Waiting over a day");
  await expect(rows.nth(1)).toContainText("Discrepant entry");
  await expect(rows.nth(1).getByRole("link")).toHaveCount(0);
  await expect(rows.filter({ hasText: "Refused posting" })).toContainText("FRS_BLOQUE");
  await expect(rows.filter({ hasText: "Unresolved posting" }).getByRole("link")).toHaveText(
    "Look up the ledger",
  );
});

test("empty lists say what would be there", async ({ page }) => {
  await books("empty");
  await page.goto("/");
  await expect(page.getByText("No invoice waits for you.")).toBeVisible();
  await page.goto("/exceptions");
  await expect(page.getByText("Nothing is stuck.")).toBeVisible();
  await expect(page.getByText("A case appears here when")).toBeVisible();
  await expect(page.getByText("leaves no case here")).toBeVisible();
  await page.goto("/reconciliation");
  await expect(page.getByText("No posting is under way.")).toBeVisible();
});

test("a slow answer shows that the page is loading", async ({ page }) => {
  await books("slow");
  await page.goto("/control", { waitUntil: "commit" });
  await expect(page.getByText("Loading from the API…")).toBeVisible();
  await expect(page.getByRole("heading", { name: "Control" })).toBeVisible({ timeout: 15_000 });
});

test("an API that is not reachable is said on every screen", async ({ page }) => {
  await books("gone");
  for (const path of ["/", "/exceptions", "/reconciliation", "/control", `/invoices/${"0".repeat(64)}`]) {
    await page.goto(path);
    await expect(page.getByRole("heading", { name: "The API is not reachable" })).toBeVisible();
  }
});

test("another host name is refused", async ({ baseURL }) => {
  const { request } = await import("node:http");
  const status = await new Promise<number | undefined>((answered) => {
    request(`${baseURL}/`, { headers: { host: "evil.example" } }, (r) => answered(r.statusCode))
      .end();
  });
  expect(status).toBe(400);
});

test("no screen scrolls sideways at 390 px", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  const fits = async () =>
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390);
  for (const path of ["/", "/exceptions", "/reconciliation", "/control", "/?view=unresolved"]) {
    await page.goto(path);
    await expect(page.locator("main h1")).toBeAttached();
    await fits();
  }
  await queueRows(page).first().click();
  await expect(page.getByRole("heading", { name: "Audit trail" })).toBeVisible();
  await fits();
  await open(page, "Manufacture Vexitnard SARL");
  await fits();
});

test("the first screen says what the system did and why invoices wait", async ({ page }) => {
  await page.goto("/");
  const overview = page.getByRole("region", { name: "What the system did" });
  await expect(overview).toContainText("15 supplier invoices received.");
  await expect(overview).toContainText("4 approved without a person");
  await expect(overview).toContainText("9 wait for a person, because:");
  await expect(overview).toContainText("1 the bank account is not the one on file");
  await expect(overview).toContainText("1 the accounting system refused it");
  await expect(overview).toContainText("the companies and the invoices are generated");
  await open(page, "Fournitures Calovmont SARL");
  await page.getByRole("textbox", { name: "Reason" }).fill(reason);
  await page.getByRole("button", { name: "Approve" }).click();
  await expect(page.locator("p.phase")).toContainText("Posted.");
  await page.goto("/");
  await expect(overview).toContainText("4 approved without a person");
  await expect(overview).toContainText("1 posted after a person approved");
});

test("a file that has not started and one that stopped say so", async ({ page }) => {
  await books("arrivals");
  await page.goto("/reconciliation");
  await page.getByRole("link", { name: /Received, not started yet/ }).click();
  await expect(page.getByTestId("phase")).toHaveText("Received, not started yet");
  await expect(page.getByText("The system starts it by itself.")).toBeVisible();
  await page.goto("/exceptions");
  const stopped = page.locator(".cases > li").filter({ hasText: "Stopped" });
  await expect(stopped).toContainText("Send the file again");
  await expect(stopped.getByRole("link")).toHaveCount(0);
});
