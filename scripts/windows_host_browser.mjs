// Step 4 of the Windows host checklist: the authenticated workbench in a
// Windows browser (Playwright's Chromium on a desktop-less runner).
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { chromium } from 'playwright';
import { authenticate, skipFirstRunWizard, redactSecrets } from '../tests/browser_auth.mjs';

const token = process.env.OPENAI4S_TOKEN;
const base = process.env.OPENAI4S_BROWSER_URL;
const evidence = process.env.OPENAI4S_EVIDENCE_DIR || 'host-check';
assert(token && base, 'OPENAI4S_TOKEN and OPENAI4S_BROWSER_URL are required');
const browser = await chromium.launch({ headless: true });
try {
  const page = await browser.newPage();
  const errors = [];
  page.on('pageerror', (error) => errors.push(redactSecrets(error.message, token)));
  assert(await authenticate(page, base, token));
  await skipFirstRunWizard(page, base);
  await page.locator('#dashboard').waitFor({ state: 'visible', timeout: 30000 });
  await page.locator('#dash-projects .dash-empty, #dash-projects .d-row:not(.skeleton-row)').first().waitFor({ state: 'visible' });
  await page.locator('#dashboard .skeleton-row').first().waitFor({ state: 'hidden' });
  assert.equal(await page.locator('#dash-projects-retry').count(), 0);
  assert.equal((await page.request.get(base + 'api/v1/projects')).status(), 200);
  await page.screenshot({ path: path.join(evidence, 'windows-workbench.png'), fullPage: true });
  assert.deepEqual(errors, []);
  fs.writeFileSync(
    path.join(evidence, 'windows-browser.json'),
    JSON.stringify({ passed: true, browser: 'Windows Chromium', authenticated_dashboard: true, page_errors: errors }, null, 2),
  );
} catch (error) {
  throw new Error(redactSecrets(error.message, token));
} finally {
  await browser.close();
}
