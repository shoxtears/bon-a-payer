import { createServer } from "node:net";
import { defineConfig, devices } from "@playwright/test";

/**
 * By default the interface is built and started against the stub API of ``tests/stub``, both on
 * free ports. ``BAP_UI_URL`` points the tests at a running interface instead: ``make demo``.
 */
const running = process.env.BAP_UI_URL;

function freePort(): Promise<string> {
  return new Promise((found) => {
    const server = createServer().listen(0, "127.0.0.1", () => {
      const address = server.address();
      server.close(() => found(String(typeof address === "object" && address?.port)));
    });
  });
}

// The workers load this file again and must find the same ports.
process.env.STUB_PORT ??= await freePort();
process.env.UI_PORT ??= await freePort();
const stub = `http://127.0.0.1:${process.env.STUB_PORT}`;
const ui = running ?? `http://127.0.0.1:${process.env.UI_PORT}`;

export default defineConfig({
  testDir: "tests",
  // One stub, one set of books: the tests run one after another.
  workers: 1,
  fullyParallel: false,
  forbidOnly: Boolean(process.env.CI),
  reporter: "list",
  testIgnore: running ? ["states.spec.ts", "screenshots.spec.ts"] : [],
  timeout: running ? 120_000 : 30_000,
  use: { baseURL: ui, trace: "retain-on-failure" },
  projects: [{ name: "chromium", use: { ...devices["Desktop Chrome"] } }],
  webServer: running
    ? undefined
    : [
        {
          command: `node tests/stub/server.ts ${process.env.STUB_PORT}`,
          url: `${stub}/__stub/ready`,
          reuseExistingServer: false,
        },
        {
          command:
            "pnpm -s build && rm -rf .next/standalone/.next/static && " +
            "cp -R .next/static .next/standalone/.next/static && node .next/standalone/server.js",
          url: ui,
          env: {
            PORT: process.env.UI_PORT,
            HOSTNAME: "127.0.0.1",
            BAP_API_URL: stub,
            NEXT_TELEMETRY_DISABLED: "1",
          },
          timeout: 180_000,
          reuseExistingServer: false,
        },
      ],
});
