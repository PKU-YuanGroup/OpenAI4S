// A manual Notebook Cell whose 202 is lost, in a real browser (P0-2).
//
// The property only a browser can show: the page survives losing its own
// answer to `POST /frames/{fid}/kernel/execute`. The POST reaches the daemon
// and the Cell really runs -- it appends one byte to a counter file and then
// sleeps -- and only the response is destroyed on its way back. The page must
// have stored its receipt key before the answer, say "Submission pending
// confirmation" instead of "failed", offer no Interrupt while nothing names
// the execution, never resend, and after a reload find the very same Python
// execution through `GET /frames/{fid}/kernel/admissions/{id}`. The counter
// file then holds exactly one byte: one side effect for one click.
//
// Then the 202 is lost again while the page's first receipt read is held
// open. "Check again" is offered before that read answers, and when it finds
// the Cell accepted, the code that ran leaves the REPL input and its draft
// right then, so the next Shift+Enter cannot run it a second time.
//
// Then the three answers that must stay "pending confirmation": a 503 that
// never reached the daemon (its receipt is 404), a request that never left
// (offline), and a stored key the server never heard of. "Check again" asks
// the receipt again and sends nothing.
//
// R's at-most-once is counted in pytest (tests/test_gateway_kernel_routes.py,
// `test_an_r_cell_replayed_after_a_lost_answer_runs_once`): this job has no R.
//
// Run against a daemon already serving with OPENAI4S_NOTEBOOK_REPL=1, on
// OPENAI4S_BROWSER_URL (default http://127.0.0.1:8760/).

import { chromium } from "playwright";

import { authenticate } from "./browser_auth.mjs";

const baseUrl = process.env.OPENAI4S_BROWSER_URL || "http://127.0.0.1:8760/";
const executablePath = process.env.OPENAI4S_BROWSER_EXECUTABLE || undefined;
const failures = [];
const note = (ok, what, detail = "") => {
  if (!ok) failures.push(`${what}${detail ? `: ${detail}` : ""}`);
  console.log(`${ok ? "ok  " : "FAIL"}  ${what}${detail ? `  ${detail}` : ""}`);
};

const PENDING = /Submission pending confirmation|提交待确认/;
const RECEIPT_GET = /\/kernel\/admissions\/([0-9a-f]{32})(?:[?#]|$)/;
const nonce = [...crypto.getRandomValues(new Uint8Array(8))]
  .map((b) => b.toString(16).padStart(2, "0"))
  .join("");
const counterExpr = `os.path.join(tempfile.gettempdir(), "repl-receipt-counter-${nonce}.txt")`;

const browser = await chromium.launch({ headless: true, executablePath });
const page = await browser.newPage({ viewport: { width: 1280, height: 900 } });
const token = await authenticate(page, baseUrl);
const api = async (path, init = {}) => {
  const response = await page.request.fetch(new URL(path, baseUrl).toString(), {
    headers: { "X-OpenAI4S-Token": token, "content-type": "application/json" },
    ...init,
  });
  return { status: response.status(), body: await response.json().catch(() => null) };
};

async function until(what, probe, timeoutMs = 20000) {
  const deadline = Date.now() + timeoutMs;
  let last;
  while (Date.now() < deadline) {
    last = await probe();
    if (last) return last;
    await page.waitForTimeout(150);
  }
  throw new Error(`timed out waiting for ${what}: ${JSON.stringify(last)}`);
}

async function openNotebook(fid) {
  await page.goto(baseUrl);
  await page.waitForTimeout(800);
  await page.evaluate(async (id) => {
    if (typeof openConversation === "function") await openConversation(id);
  }, fid);
  if (await page.locator("#rightdock.collapsed").count()) {
    await page.locator(".nb-tray").click();
  }
  await page.evaluate(() => window.setActiveTab("notebook"));
  await page.locator(".nb-repl-input").waitFor({ state: "visible", timeout: 20000 });
}

const receiptKeys = (fid) =>
  page.evaluate((f) => {
    const prefix = "openai4s.repl-receipt." + f + ".";
    const out = [];
    for (let i = 0; i < localStorage.length; i++) {
      const key = localStorage.key(i);
      if (key && key.startsWith(prefix)) out.push([key.slice(prefix.length), localStorage.getItem(key)]);
    }
    return out;
  }, fid);

async function runInRepl(code) {
  await page.locator(".nb-repl-input").fill(code);
  await page.locator(".nb-live-input-actions button.solid-btn").click();
}

const replState = () =>
  page.evaluate(() => {
    const notice = document.querySelector(".nb-repl-notice");
    const run = document.querySelector(".nb-live-input-actions button.solid-btn");
    return {
      notice: notice ? notice.textContent : null,
      checkAgain: !!(notice && notice.querySelector("button.nb-receipt-check")),
      runDisabled: !!(run && run.disabled),
      interrupts: document.querySelectorAll('[data-action="interrupt-repl"], [data-action="interrupt-cell"]').length,
      pending: S.pendingReplIdentity || null,
    };
  });

// The page asks an unconfirmed receipt once and then re-asks on its own
// three times, three seconds apart. "Check again" is clicked only once those
// are spent and the asks have gone quiet, so the ask that follows the click
// can only be the click's: a Check again that did nothing must fail here,
// not pass on the next automatic re-ask.
const OWN_ASKS = 4;
async function checkAgainAsks(what, count) {
  await until(`${what}: the automatic re-asks to be spent`, async () => count() >= OWN_ASKS, 30000);
  const spent = count();
  await page.waitForTimeout(3500);
  note(count() === spent, `${what}: the page stopped re-asking on its own after three`, `asks=${count()}`);
  const before = count();
  await page.locator(".nb-repl-notice button.nb-receipt-check").click();
  const deadline = Date.now() + 2000;
  while (Date.now() < deadline && count() <= before) await page.waitForTimeout(50);
  return count() > before;
}

async function newSession(projectId) {
  const frame = (await api("/api/v1/frames", { method: "POST", data: { project_id: projectId } })).body;
  return frame && (frame.id || frame.frame_id);
}

async function loggedCells(fid, source) {
  const log = (await api(`/api/v1/frames/${fid}/execution-log`)).body;
  return ((log && log.entries) || []).filter((entry) => entry.source === source);
}

try {
  const project = (await api("/api/v1/projects", { method: "POST", data: { name: "repl-admission-fault" } })).body;
  const projectId = project && (project.project_id || project.id);
  const fid = await newSession(projectId);
  note(!!fid, "created a session", String(fid));

  // --- the fault: the POST runs on the daemon, the page never sees the 202 ---
  const cellCode = [
    "import os, tempfile, time",
    `with open(${counterExpr}, "a") as handle:`,
    '    handle.write("x")',
    "time.sleep(12)",
  ].join("\n");
  let posts = 0;
  let posted = null;
  let storedBeforeAnswer = null;
  let daemonAnswer = null;
  await page.route(`**/api/v1/frames/${fid}/kernel/execute`, async (route) => {
    posts += 1;
    posted = route.request().postDataJSON() || {};
    const response = await route.fetch();
    daemonAnswer = { status: response.status(), body: await response.json().catch(() => null) };
    storedBeforeAnswer = await receiptKeys(fid);
    await route.abort("connectionfailed");
  });
  // The page's own questions are lost too, so it has to say it does not know.
  await page.route(`**/api/v1/frames/${fid}/kernel/admissions/**`, (route) => route.abort("connectionfailed"));

  await openNotebook(fid);
  await runInRepl(cellCode);
  await until("the POST", async () => posts >= 1 && daemonAnswer);
  const unconfirmed = await until("the pending notice", async () => {
    const state = await replState();
    return state.notice && PENDING.test(state.notice) ? state : null;
  });

  note(posts === 1, "the Cell was dispatched exactly once", `posts=${posts}`);
  const clientRequestId = posted && posted.client_request_id;
  note(
    typeof clientRequestId === "string" && /^[0-9a-f]{32}$/.test(clientRequestId),
    "it carried a 32-hex client_request_id",
    String(clientRequestId),
  );
  note(!!posted && !("execution_id" in posted), "and no execution_id of the page's own", JSON.stringify(posted));
  note(
    Array.isArray(storedBeforeAnswer) &&
      storedBeforeAnswer.length === 1 &&
      storedBeforeAnswer[0][0] === clientRequestId &&
      /^\d+$/.test(storedBeforeAnswer[0][1]),
    "the receipt key was durable BEFORE the answer, holding only its mint time",
    JSON.stringify(storedBeforeAnswer),
  );
  note(
    !!daemonAnswer && daemonAnswer.status === 202 && daemonAnswer.body && daemonAnswer.body.admission_state === "accepted",
    "the daemon really accepted it (the answer that was destroyed)",
    JSON.stringify(daemonAnswer),
  );
  const executionId = daemonAnswer && daemonAnswer.body && daemonAnswer.body.execution_id;
  note(unconfirmed.checkAgain, "the notice offers Check again", JSON.stringify(unconfirmed));
  note(unconfirmed.runDisabled, "Run stays disabled while it is unconfirmed", JSON.stringify(unconfirmed));
  note(unconfirmed.interrupts === 0, "no Interrupt is offered before a confirmed target", JSON.stringify(unconfirmed));
  note(
    !!unconfirmed.pending && unconfirmed.pending.unconfirmed === true && !unconfirmed.pending.execution_id,
    "the page names no execution it was not told about",
    JSON.stringify(unconfirmed.pending),
  );

  // --- reload: the receipt finds the same execution; nothing is resent ------
  await page.unroute(`**/api/v1/frames/${fid}/kernel/execute`);
  await page.unroute(`**/api/v1/frames/${fid}/kernel/admissions/**`);
  let resent = 0;
  await page.route(`**/api/v1/frames/${fid}/kernel/execute`, async (route) => {
    resent += 1;
    await route.continue();
  });
  const pageAsked = [];
  page.on("response", async (response) => {
    const m = RECEIPT_GET.exec(response.url());
    if (!m) return;
    pageAsked.push({ id: m[1], status: response.status(), body: await response.json().catch(() => null) });
  });

  await openNotebook(fid);
  const restored = await until("the restored execution", async () => {
    const state = await replState();
    return state.pending && state.pending.confirmed ? state : null;
  });
  const answered = pageAsked.find((item) => item.id === clientRequestId && item.status === 200);
  note(
    !!answered && answered.body && answered.body.admission_state === "accepted",
    "the PAGE asked the receipt and was told the Cell was accepted",
    JSON.stringify(pageAsked),
  );
  note(
    !!answered && answered.body && answered.body.execution_id === executionId && !!executionId,
    "the receipt names the execution the destroyed 202 named",
    JSON.stringify(answered && answered.body),
  );
  note(
    restored.pending.execution_id === executionId &&
      restored.pending.owner &&
      restored.pending.owner.kind === "user_repl" &&
      restored.pending.owner.id === executionId,
    "the reopened page follows that exact execution",
    JSON.stringify(restored.pending),
  );
  note(restored.interrupts >= 1, "and offers Interrupt for it now that it is confirmed", JSON.stringify(restored));
  const queue = (await api(`/api/v1/frames/${fid}/execution-queue`)).body;
  note(
    !!queue && queue.owner && queue.owner.execution_id === executionId,
    "it is the Cell the daemon is running",
    JSON.stringify(queue && queue.owner),
  );
  note((await receiptKeys(fid)).length === 0, "an accepted receipt is cleared from storage");

  // The Cell finishes; the REPL is the user's again.
  await until(
    "the Cell to finish",
    async () => {
      const state = await replState();
      return !state.pending && !state.runDisabled ? state : null;
    },
    40000,
  );
  note(resent === 0, "the reloaded page did not resend the Cell", `resent=${resent}`);

  // One side effect, read back through a plain legacy `wait:true` cell.
  const readBack = await api(`/api/v1/frames/${fid}/kernel/execute`, {
    method: "POST",
    data: {
      language: "python",
      wait: true,
      code: [
        "import os, tempfile",
        `p = ${counterExpr}`,
        'print(open(p).read() if os.path.exists(p) else "<missing>")',
        "os.path.exists(p) and os.remove(p)",
      ].join("\n"),
    },
  });
  const counter = String((readBack.body && readBack.body.cell && readBack.body.cell.stdout) || "").trim();
  note(readBack.status === 200 && counter === "x", "the counter file holds exactly one side effect", JSON.stringify(counter));
  const ran = await loggedCells(fid, cellCode);
  note(ran.length === 1, "the execution log has the Cell once", `cells=${ran.length}`);
  const receipt = (await api(`/api/v1/frames/${fid}/kernel/admissions/${clientRequestId}`)).body;
  note(
    !!receipt && ran.length === 1 && receipt.producing_cell_id === ran[0].producing_cell_id,
    "the receipt names the Cell the execution log has",
    JSON.stringify({ receipt: receipt && receipt.producing_cell_id, logged: ran[0] && ran[0].producing_cell_id }),
  );

  // --- the first receipt read hangs; Check again finds the Cell accepted -----
  // The 202 is destroyed again, and the page's first receipt read is held: it
  // neither answers nor fails until this scene lets it fail. The page re-asks
  // on its own only after an answer, so the one other read is the click's.
  // The Cell sleeps 8 s once its kernel is up; Check again is answered within
  // a second or two of the POST, so it finds the Cell running.
  const heldFid = await newSession(projectId);
  const heldCode = ["import time", "time.sleep(8)", `held_${nonce} = 1`].join("\n");
  let heldPosts = 0;
  let heldAnswer = null;
  let heldPostedAt = 0;
  await page.route(`**/api/v1/frames/${heldFid}/kernel/execute`, async (route) => {
    heldPosts += 1;
    heldPostedAt = Date.now();
    const response = await route.fetch();
    heldAnswer = { status: response.status(), body: await response.json().catch(() => null) };
    await route.abort("connectionfailed");
  });
  let heldReads = 0;
  let firstRead = null;
  await page.route(`**/api/v1/frames/${heldFid}/kernel/admissions/**`, async (route) => {
    heldReads += 1;
    if (!firstRead) {
      // Held, not answered: released below, after Check again has answered.
      firstRead = route;
      return;
    }
    await route.continue();
  });
  const heldInput = () =>
    page.evaluate(() => {
      const box = document.querySelector(".nb-repl-input");
      return { input: box ? box.value : null, draft: S._replDrafts ? S._replDrafts.python : null };
    });

  await openNotebook(heldFid);
  await runInRepl(heldCode);
  await until("the held scene's POST", async () => heldPosts >= 1 && heldAnswer);
  await until("the first receipt read to be held", async () => firstRead);
  const heldPending = await until("the held scene's pending notice", async () => {
    const state = await replState();
    return state.notice && PENDING.test(state.notice) && state.checkAgain ? state : null;
  });
  note(
    heldReads === 1 && heldPending.runDisabled && heldPending.interrupts === 0,
    "Check again is offered while the first receipt read is still out",
    JSON.stringify({ reads: heldReads, state: heldPending }),
  );
  const unanswered = await heldInput();
  note(
    unanswered.input === heldCode && unanswered.draft === heldCode,
    "the code stays in the input while nothing has answered",
    JSON.stringify(unanswered),
  );
  const heldExecutionId = heldAnswer && heldAnswer.body && heldAnswer.body.execution_id;
  await page.locator(".nb-repl-notice button.nb-receipt-check").click();
  const heldAdopted = await until("Check again to find the Cell accepted", async () => {
    const state = await replState();
    return state.pending && state.pending.confirmed ? state : null;
  });
  note(
    !!heldExecutionId && heldAdopted.pending.execution_id === heldExecutionId && heldAdopted.interrupts >= 1,
    "Check again found the running execution the lost 202 named",
    JSON.stringify({
      named: heldExecutionId,
      pending: heldAdopted.pending,
      interrupts: heldAdopted.interrupts,
      msAfterPost: Date.now() - heldPostedAt,
    }),
  );
  const letGo = await heldInput();
  note(
    letGo.input === "" && letGo.draft === "",
    "the code that ran left the input and its draft as soon as Check again found it accepted",
    JSON.stringify(letGo),
  );
  // Only now does the first read fail: superseded, it changes nothing.
  await firstRead.abort("connectionfailed");
  await until(
    "the held scene's Cell to finish",
    async () => {
      const state = await replState();
      return !state.pending && !state.runDisabled ? state : null;
    },
    40000,
  );
  const heldAfter = await heldInput();
  note(
    heldAfter.input === "" && heldAfter.draft === "",
    "once the Cell ended, Run is free with nothing left in the input to run twice",
    JSON.stringify(heldAfter),
  );
  note(
    heldPosts === 1 && heldReads === 2,
    "one POST, and two receipt reads: the held one and Check again's",
    JSON.stringify({ posts: heldPosts, reads: heldReads }),
  );
  note((await loggedCells(heldFid, heldCode)).length === 1, "the execution log has the held scene's Cell once");
  await page.unroute(`**/api/v1/frames/${heldFid}/kernel/execute`);
  await page.unroute(`**/api/v1/frames/${heldFid}/kernel/admissions/**`);

  // --- a 503 that never reached the daemon: its receipt is 404 -------------
  const proxyFid = await newSession(projectId);
  const proxyCode = `proxy_${nonce} = 1`;
  let proxyPosts = 0;
  await page.route(`**/api/v1/frames/${proxyFid}/kernel/execute`, async (route) => {
    proxyPosts += 1;
    await route.fulfill({ status: 503, contentType: "application/json", body: '{"error":"service unavailable"}' });
  });
  const proxyAsks = [];
  page.on("response", (response) => {
    if (response.url().includes(`/frames/${proxyFid}/kernel/admissions/`)) proxyAsks.push(response.status());
  });
  await openNotebook(proxyFid);
  await runInRepl(proxyCode);
  const proxyState = await until("the 503's pending notice", async () => {
    const state = await replState();
    return state.notice && PENDING.test(state.notice) ? state : null;
  });
  note(proxyState.checkAgain && proxyState.interrupts === 0, "a 503 reads as pending confirmation, not failed", JSON.stringify(proxyState));
  const proxyAsked = await checkAgainAsks("the 503", () => proxyAsks.length);
  note(
    proxyAsked && proxyAsks.every((status) => status === 404),
    "Check again asked the receipt again, and the daemon never heard of it",
    JSON.stringify(proxyAsks),
  );
  note(proxyPosts === 1, "and nothing was resent", `posts=${proxyPosts}`);
  note((await loggedCells(proxyFid, proxyCode)).length === 0, "the daemon ran nothing");
  await page.unroute(`**/api/v1/frames/${proxyFid}/kernel/execute`);

  // --- offline: the request never left, and neither do the questions -------
  const offlineFid = await newSession(projectId);
  const offlineCode = `offline_${nonce} = 1`;
  let offlinePosts = 0;
  let offlineAsks = 0;
  await page.route(`**/api/v1/frames/${offlineFid}/kernel/execute`, async (route) => {
    offlinePosts += 1;
    await route.abort("internetdisconnected");
  });
  await page.route(`**/api/v1/frames/${offlineFid}/kernel/admissions/**`, async (route) => {
    offlineAsks += 1;
    await route.abort("internetdisconnected");
  });
  await openNotebook(offlineFid);
  await runInRepl(offlineCode);
  const offlineState = await until("the offline pending notice", async () => {
    const state = await replState();
    return state.notice && PENDING.test(state.notice) ? state : null;
  });
  note(offlineState.checkAgain, "offline reads as pending confirmation", JSON.stringify(offlineState));
  const offlineAsked = await checkAgainAsks("offline", () => offlineAsks);
  note(offlineAsked, "Check again asked the receipt again while offline", `asks=${offlineAsks}`);
  const stillPending = await replState();
  note(stillPending.notice && PENDING.test(stillPending.notice), "and stays pending", JSON.stringify(stillPending));
  note(offlinePosts === 1, "nothing was resent while offline", `posts=${offlinePosts}`);
  note((await loggedCells(offlineFid, offlineCode)).length === 0, "the daemon ran nothing");
  await page.unroute(`**/api/v1/frames/${offlineFid}/kernel/execute`);
  await page.unroute(`**/api/v1/frames/${offlineFid}/kernel/admissions/**`);

  // --- a stored key the server never heard of -------------------------------
  const unknownFid = await newSession(projectId);
  const unknownId = [...crypto.getRandomValues(new Uint8Array(16))]
    .map((b) => b.toString(16).padStart(2, "0"))
    .join("");
  let unknownPosts = 0;
  await page.route(`**/api/v1/frames/${unknownFid}/kernel/execute`, async (route) => {
    unknownPosts += 1;
    await route.continue();
  });
  const unknownAsks = [];
  page.on("response", (response) => {
    const m = RECEIPT_GET.exec(response.url());
    if (m && m[1] === unknownId) unknownAsks.push(response.status());
  });
  const stamp = (age) =>
    page.evaluate(
      ([f, id, minted]) => localStorage.setItem("openai4s.repl-receipt." + f + "." + id, String(minted)),
      [unknownFid, unknownId, Date.now() - age],
    );
  await stamp(0);
  await openNotebook(unknownFid);
  await until("the fresh unknown key to be asked", async () => unknownAsks.length >= 1);
  const quiet = await replState();
  note(
    unknownAsks.every((status) => status === 404) && !quiet.notice && !quiet.runDisabled,
    "a fresh key the server never claimed is asked quietly (another tab may be mid-POST)",
    JSON.stringify({ asks: unknownAsks, quiet }),
  );
  await stamp(10 * 60 * 1000);
  await openNotebook(unknownFid);
  const aged = await until("the aged unknown key's notice", async () => {
    const state = await replState();
    return state.notice && PENDING.test(state.notice) ? state : null;
  });
  note(aged.checkAgain && !aged.runDisabled, "past its grace it reads pending, without locking the REPL", JSON.stringify(aged));
  note(unknownPosts === 0, "and asking about it sent nothing", `posts=${unknownPosts}`);
} finally {
  await browser.close();
}

if (failures.length) {
  console.error(`\n${failures.length} failure(s):`);
  failures.forEach((f) => console.error(`  - ${f}`));
  process.exit(1);
}
console.log("\nREPL admission fault case: all checks passed");
