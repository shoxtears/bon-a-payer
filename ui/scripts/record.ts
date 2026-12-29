/**
 * ``make gif``: records the path through a running ``make demo`` into ``docs/media``: the whole path
 * as MP4, the killed worker as GIF. The demo is reset first, so two runs show the same invoices.
 */
import { execFileSync } from "node:child_process";
import { mkdtempSync, rmSync, statSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { chromium, expect, type Page } from "@playwright/test";

const UI = process.env.BAP_UI_URL ?? "http://127.0.0.1:3200";
const API = process.env.BAP_API_URL ?? "http://127.0.0.1:8200";
const MEDIA = join(import.meta.dirname, "../../docs/media");
const SIZE = { width: 1280, height: 720 };
const SENT = 24; // fixtures/demo without the spares
const SETTLED = ["posted", "held", "awaiting_review", "discrepant"];
const LONGEST_S = 60;
const GIF_S = 20;
const LARGEST_MB = 8;
const NAME = "Claire";

type Listed = { id: string; phase: string; held_by: string | null };

async function invoices(): Promise<Listed[]> {
  const answer = await fetch(`${API}/api/invoices?limit=100`);
  return ((await answer.json()) as { items: Listed[] }).items;
}

/** Back to the start of the demo. The scans are read one at a time, so this takes minutes. */
async function reset(): Promise<void> {
  const answer = await fetch(`${API}/api/demo/reset`, {
    method: "POST",
    headers: { "X-User": NAME },
  });
  if (answer.status !== 202) throw new Error(`the demo refused the reset: ${await answer.text()}`);
  await expect
    .poll(async () => (await invoices()).filter((i) => SETTLED.includes(i.phase)).length, {
      timeout: 900_000,
      intervals: [3000],
    })
    .toBe(SENT);
}

/** Time for a reader. */
const read = (page: Page, seconds: number) => page.waitForTimeout(seconds * 1000);

async function nameIfAsked(page: Page): Promise<void> {
  const field = page.getByRole("textbox", { name: "Your name" });
  if (await field.isVisible()) await field.fill(NAME);
}

/**
 * The same steps as "the 60-second path" of ``tests/path.spec.ts``. Returns the time from the page
 * with the button that kills the worker to the end.
 */
async function path(page: Page, dear: string): Promise<number> {
  await page.goto("/");
  await expect(page.getByRole("region", { name: "What the system did" })).toBeVisible();
  await read(page, 6);

  await page.locator(`.queue a[href="/invoices/${dear}"]`).click();
  await expect(page.locator(".box, .xml .marked").first()).toBeVisible();
  await read(page, 8);
  await nameIfAsked(page);
  await page.getByRole("textbox", { name: "Reason" }).fill("checked against the order");
  await read(page, 2);
  await page.getByRole("button", { name: "Approve" }).click();
  await expect(page.locator("p.phase")).toContainText(/Posted\. ERP entry \S+,/, {
    timeout: 60_000,
  });
  await read(page, 4);

  await page.getByRole("link", { name: "Reconciliation", exact: true }).click();
  await nameIfAsked(page);
  const killing = Date.now();
  await read(page, 3);
  await page.getByRole("button", { name: "Kill the worker during a posting" }).click();
  await expect(page.getByText("Worker killed")).toBeVisible({ timeout: 60_000 });
  await read(page, 4);
  await expect(page.getByTestId("phase")).toHaveText("Posted", { timeout: 90_000 });
  await expect(page.getByTestId("ledger-count")).toHaveText("1 entry under this reference.");
  await read(page, 8);
  return (Date.now() - killing) / 1000;
}

const ffmpeg = (...args: string[]) =>
  execFileSync("ffmpeg", ["-y", "-loglevel", "error", ...args], { stdio: "inherit" });

function seconds(file: string): number {
  const args = ["-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", file];
  return Number(execFileSync("ffprobe", args, { encoding: "utf8" }));
}

/** The MP4 and the GIF of its last ``ending`` seconds. What is too long plays faster, and says so. */
function convert(video: string, ending: number): void {
  const length = seconds(video);
  const faster = Math.max(1, length / (LONGEST_S - 1));
  if (faster > 1) console.log(`${length.toFixed(0)} s recorded: played ${faster.toFixed(2)} times as fast`);
  const speed = `setpts=PTS/${faster.toFixed(4)}`;
  const mp4 = join(MEDIA, "walkthrough.mp4");
  const gif = join(MEDIA, "walkthrough.gif");
  ffmpeg("-i", video, "-vf", speed, "-r", "25", "-pix_fmt", "yuv420p", "-movflags", "+faststart", mp4);
  const quicker = Math.max(1, ending / GIF_S);
  console.log(`the GIF shows the last ${ending.toFixed(0)} s, ${quicker.toFixed(2)} times as fast`);
  const palette =
    `setpts=PTS/${(quicker / faster).toFixed(4)},fps=8,scale=960:-1:flags=lanczos,split[a][b];` +
    "[a]palettegen=max_colors=128:stats_mode=diff[p];[b][p]paletteuse=dither=none";
  ffmpeg("-sseof", (-ending / faster).toFixed(2), "-i", mp4, "-vf", palette, gif);
  const size = statSync(gif).size / 1e6;
  console.log(`${gif}: ${seconds(gif).toFixed(0)} s, ${size.toFixed(1)} MB`);
  if (size > LARGEST_MB) throw new Error(`the GIF is larger than ${LARGEST_MB} MB`);
}

await reset();
const dear = (await invoices()).find((i) => i.phase === "awaiting_review" && i.held_by === "price");
if (!dear) throw new Error("the demo holds no invoice for its price");

const folder = mkdtempSync(join(tmpdir(), "bap-record-"));
const browser = await chromium.launch();
try {
  const context = await browser.newContext({
    baseURL: UI,
    viewport: SIZE,
    recordVideo: { dir: folder, size: SIZE },
  });
  const page = await context.newPage();
  const ending = await path(page, dear.id);
  const video = page.video();
  await context.close(); // writes the video
  if (!video) throw new Error("nothing was recorded");
  convert(await video.path(), ending);
} finally {
  await browser.close();
  rmSync(folder, { recursive: true, force: true });
}
