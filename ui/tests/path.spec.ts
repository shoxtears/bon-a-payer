import { expect, test, type APIRequestContext } from "@playwright/test";
import { books, nameIfAsked, queueRows } from "./helpers";

/** Against ``make demo`` (``BAP_UI_URL``) these two run on the real processes. */
const running = Boolean(process.env.BAP_UI_URL);
const API = process.env.BAP_API_URL ?? "http://127.0.0.1:8200";
const SENT = 24; // fixtures/demo without the spares
const SETTLED = ["posted", "held", "awaiting_review", "discrepant"];

type Listed = { id: string; phase: string; held_by: string | null };

async function invoices(request: APIRequestContext): Promise<Listed[]> {
  const answer = await request.get(`${API}/api/invoices?limit=100`);
  return ((await answer.json()) as { items: Listed[] }).items;
}

test("a reset brings the demo back", async ({ page, request }) => {
  test.skip(!running, "the stub has no demo to reset");
  test.setTimeout(900_000);
  const reset = await request.post(`${API}/api/demo/reset`, {
    headers: { "X-User": "Playwright" },
  });
  expect(reset.status()).toBe(202);

  // The scans are read one at a time, so this takes minutes on a busy machine.
  const settled = async () =>
    (await invoices(request)).filter((i) => SETTLED.includes(i.phase)).length;
  await expect.poll(settled, { timeout: 890_000, intervals: [3000] }).toBe(SENT);
  expect(await invoices(request)).toHaveLength(SENT);

  await page.goto("/");
  const overview = page.getByRole("region", { name: "What the system did" });
  await expect(overview).toContainText(`${SENT} supplier invoices received.`);
  await expect(overview).toContainText(/[1-9]\d* approved without a person/);
  await expect(overview).toContainText("wait for a person, because:");
});

test("the 60-second path", async ({ page, request }) => {
  if (!running) await books();
  await page.goto("/");

  // An invoice that the checks hold for its price; the stub's queue starts with such a case.
  let row = queueRows(page).first();
  if (running) {
    const dear = (await invoices(request)).find(
      (i) => i.phase === "awaiting_review" && i.held_by === "price",
    );
    expect(dear, "the demo holds one invoice for its price").toBeDefined();
    row = page.locator(`.queue a[href="/invoices/${dear?.id}"]`);
  }
  await row.click();

  // Why it is held, and the evidence on the page, before anything is decided.
  await expect(page.locator("p.phase")).toContainText("Waits for");
  await expect(page.locator(".box, .xml .marked").first()).toBeVisible();
  await nameIfAsked(page);
  await page.getByRole("textbox", { name: "Reason" }).fill("checked against the order");
  await page.getByRole("button", { name: "Approve" }).click();
  await expect(page.getByText("Your approval was recorded.")).toBeVisible();
  await expect(page.locator("p.phase")).toContainText(/Posted\. ERP entry \S+,/, {
    timeout: 60_000,
  });

  await page.getByRole("link", { name: "Reconciliation", exact: true }).click();
  await nameIfAsked(page);
  await page.getByRole("button", { name: "Kill the worker during a posting" }).click();

  await expect(page.getByText("Worker killed")).toBeVisible({ timeout: 60_000 });
  await expect(page.getByTestId("phase")).toHaveText("Posted", { timeout: 90_000 });
  await expect(page.getByTestId("ledger-count")).toHaveText("1 entry under this reference.");
  await expect(page.locator(".entries li")).toHaveCount(1);
});
