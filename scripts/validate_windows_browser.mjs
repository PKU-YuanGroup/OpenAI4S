// Step 4 of the Windows host checklist (`browser_auth`): a Windows Chromium
// takes the launcher's sign-in path (the query-string token, its 303 and the
// cookie) and lands on the authenticated workbench, not a 401 page.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import { chromium } from 'playwright';
import { authenticate, redactSecrets } from '../tests/browser_auth.mjs';

const token = process.env.OPENAI4S_TOKEN;
const base = 'http://127.0.0.1:18760/';
const browser = await chromium.launch({ headless: true });
try {
  const page = await browser.newPage();
  const errors = [];
  page.on('pageerror', error => errors.push(redactSecrets(error.message, token)));
  assert(await authenticate(page, base, token), 'the token bootstrap did not complete');
  const landed = new URL(page.url());
  assert(!landed.searchParams.has('token'), 'the token stayed in the address bar');
  const body = (await page.locator('body').innerText()).slice(0, 2000);
  assert(!/\b401\b|unauthori[sz]ed/i.test(body), 'the page shows an authentication refusal');
  const projects = await page.request.get(base + 'api/v1/projects');
  assert.equal(projects.status(), 200, 'the signed-in browser cannot list projects');
  await page.waitForTimeout(1500);
  await page.screenshot({ path: 'platform-evidence/windows-workbench.png', fullPage: true });
  assert.deepEqual(errors, []);
  fs.writeFileSync(
    'platform-evidence/windows-browser.json',
    JSON.stringify({ passed: true, browser: 'Windows Chromium (Playwright, headless)', projects_status: 200, page_errors: errors }, null, 2),
  );
} catch (error) {
  throw new Error(redactSecrets(String(error?.message || error), token));
} finally {
  await browser.close();
}
