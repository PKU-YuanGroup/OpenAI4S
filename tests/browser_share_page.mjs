// The page of a shared session, used with a real mouse.
//
// From v0.2.0 to v1.0.4 the closed preview covered this page: `share.css` gives
// `#preview-overlay` a `display`, which beats the browser's own rule for
// `hidden`. No click reached a file or a button, and every test was green,
// because each runs `share.js` on a DOM without styles or reads the files.
//
// The shipped files are answered from disk with the router's CSP, so this needs
// no daemon, no share and no relay. Any other request fails the run.

import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

import { chromium } from "playwright";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const source = (name) => fs.readFileSync(path.join(root, "openai4s", "server", name), "utf8");
const csp = source("share_router.py")
  .match(/_VIEWER_CSP = \(([^)]*)\)/)[1]
  .match(/"[^"]*"/g)
  .map((part) => part.slice(1, -1))
  .join("");
const json = (value) => ["application/json", JSON.stringify(value)];
const answers = {
  "/": ["text/html", source("webui/share/share.html")],
  "/static/share.css": ["text/css", source("webui/share/share.css")],
  "/static/share.js": ["text/javascript", source("webui/share/share.js")],
  "/favicon.ico": ["image/x-icon", ""],
  "/api/meta": json({}),
  "/api/view": json({
    session: { name: "Dose response" },
    messages: [],
    cells: [],
    artifacts: [{ filename: "dose.csv", content_type: "text/csv", size_bytes: 24, sha256: "0a" }],
  }),
  "/api/artifacts/0a": ["text/csv", "gene,padj\nTP53,0.01\n"],
};

const browser = await chromium.launch({
  executablePath: process.env.OPENAI4S_BROWSER_EXECUTABLE || undefined,
});
try {
  const page = await browser.newPage({ viewport: { width: 1100, height: 800 }, locale: "en-US" });
  page.setDefaultTimeout(10_000);
  const problems = [];
  page.on("pageerror", (error) => problems.push(String(error)));
  page.on("console", (message) => message.type() === "error" && problems.push(message.text()));
  await page.route("**/*", (route) => {
    const answer = answers[new URL(route.request().url()).pathname];
    if (!answer) problems.push(`unexpected request: ${route.request().url()}`);
    const [contentType, body] = answer || ["text/plain", ""];
    return route.fulfill({
      status: answer ? 200 : 404,
      headers: { "Content-Type": contentType, "Content-Security-Policy": csp },
      body,
    });
  });
  await page.goto("http://share.test/");

  // `click` moves the mouse to the element and fails if another one is on top.
  await page.click("#run-btn");
  assert.equal(await page.locator("#run-panel").isVisible(), true, "Run locally opens its panel");
  await page.click("#lang-btn");
  assert.equal(await page.locator("#artifacts h2").textContent(), "产物", "the language changes");

  await page.click(".art");
  await page.waitForSelector("table.csv");
  assert.deepEqual(await page.locator("table.csv th, table.csv td").allTextContents(), ["gene", "padj", "TP53", "0.01"]);
  const box = (selector) => page.locator(selector).last().boundingBox();
  const [close, name] = [await box("#preview-close"), await box("table.csv th")];
  assert.ok(close.y + close.height <= name.y, "the close button lies on the last column's name");

  await page.click("#preview-close");
  assert.equal(await page.locator("#preview-overlay").isVisible(), false, "the preview closes");
  await page.click(".art");
  await page.waitForSelector("table.csv");
  await page.mouse.click(5, 5);
  assert.equal(await page.locator("#preview-overlay").isVisible(), false, "a click beside the preview closes it");
  assert.deepEqual(problems, []);
  console.log("shared page: ok");
} finally {
  await browser.close();
}
