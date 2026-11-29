// End-to-end acceptance for the A1–A4 artifact-preview work, driven in the
// real committed Preact workbench against a disposable daemon.
//
// Opening a saved artifact is the one path where "the bytes are fine" and
// "the viewer told the truth about them" are different claims. Unit tests can
// prove the budgets and parsers; only a browser can prove the failure card is
// actually shown, that Retry re-reads, that a partial Markdown says so, that a
// fixed version stays fixed after a second version exists, and that opening a
// notebook executes nothing and calls no other origin.
//
// This harness owns its daemon, port, data directory and artifacts:
//   OPENAI4S_PYTHON          python used to start the daemon (default: repo .venv)
//   OPENAI4S_BROWSER_EXECUTABLE  optional Chromium path
//   OPENAI4S_PLAYWRIGHT_MODULE   optional playwright entry (for checkouts whose
//                                node_modules live outside this worktree)
// It drives whatever `openai4s/server/webui/dist/` this checkout serves, so run
// `npm run build --prefix frontend` first; the lane that changes frontend source
// verifies with a local build and leaves the committed dist to the integrator.
// Stdout carries exactly one machine-readable record: SUMMARY { ... }.
// It never prints the access token; a failure summary is redacted.

import { spawn } from "node:child_process";
import fs from "node:fs";
import net from "node:net";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";
import zlib from "node:zlib";
import {
  authenticate,
  boundedLogCollector,
  minimalChildEnvironment,
  redactSecrets,
  waitUntil,
} from "./browser_auth.mjs";

const workspaceRoot = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const pythonPath = process.env.OPENAI4S_PYTHON
  ? path.resolve(process.env.OPENAI4S_PYTHON)
  : path.join(workspaceRoot, ".venv", "bin", "python");
const executablePath = process.env.OPENAI4S_BROWSER_EXECUTABLE || undefined;

const summary = {
  schema_version: 1,
  name: "artifact_preview_browser_acceptance",
  cases: [],
  ok: false,
};

function assertion(condition, message) {
  if (!condition) throw new Error(message);
}

async function allocateLoopbackPort() {
  return await new Promise((resolve, reject) => {
    const probe = net.createServer();
    probe.once("error", reject);
    probe.listen(0, "127.0.0.1", () => {
      const { port } = probe.address();
      probe.close(() => resolve(port));
    });
  });
}

const PNG_1X1 =
  "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==";

function crc32(bytes) {
  let crc = 0xffffffff;
  for (const byte of bytes) {
    crc ^= byte;
    for (let bit = 0; bit < 8; bit++) crc = crc & 1 ? (crc >>> 1) ^ 0xedb88320 : crc >>> 1;
  }
  return (crc ^ 0xffffffff) >>> 0;
}

/** A grey RGB PNG of the given size: two versions of one figure tell apart by width. */
function pngOfWidth(width, height = 1) {
  const chunk = (type, data) => {
    const body = Buffer.concat([Buffer.from(type, "latin1"), data]);
    const length = Buffer.alloc(4);
    length.writeUInt32BE(data.length);
    const crc = Buffer.alloc(4);
    crc.writeUInt32BE(crc32(body));
    return Buffer.concat([length, body, crc]);
  };
  const header = Buffer.alloc(13);
  header.writeUInt32BE(width, 0);
  header.writeUInt32BE(height, 4);
  header[8] = 8; // bit depth
  header[9] = 2; // truecolour
  const row = Buffer.concat([Buffer.from([0]), Buffer.alloc(width * 3, 0x80)]);
  return Buffer.concat([
    Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]),
    chunk("IHDR", header),
    chunk("IDAT", zlib.deflateSync(Buffer.concat(Array.from({ length: height }, () => row)))),
    chunk("IEND", Buffer.alloc(0)),
  ]);
}

// A small multiple-sequence alignment: the sequence-family renderer a file can
// select by extension (a bare .fasta capture is stamped text/plain by the
// Gateway's content-type guess, so it would exercise the text path instead).
const SMALL_MSA = [
  ">spike_human",
  "ACDEFGHIKLMNPQRSTVWY",
  ">spike_mouse",
  "ACDEFGHIKLMNPQRSAVWY",
  ">spike_bat",
  "ACDEYGHIKLMNPQRSTVWY",
].join("\n");
const PDB = [
  "ATOM      1  N   ALA A   1      11.000  12.000  13.000  1.00  0.00           N",
  "ATOM      2  CA  ALA A   1      21.000  22.000  23.000  1.00  0.00           C",
  "ATOM      3  C   ALA A   1      31.000  32.000  33.000  1.00  0.00           C",
  "ATOM      4  CA  ALA A   2      41.000  42.000  43.000  1.00  0.00           C",
  "ATOM      5  CA  ALA A   3      51.000  52.000  53.000  1.00  0.00           C",
  "ATOM      6  CA  ALA A   4      61.000  62.000  63.000  1.00  0.00           C",
].join("\n");
const SMALL_CSV = "gene,logFC\nTP53,2.4\nBRCA1,-1.1\n";
const SMALL_MARKDOWN = "# Short report\n\nAll rows are present.\n";
const SCIENCE_SEARCH = JSON.stringify({
  query: "tp53",
  request_url: "https://api.example.org/search?q=tp53",
  retrieved_at: "2026-10-20T10:00:00Z",
  response_sha256: "a".repeat(64),
  result: {
    database: "uniprot",
    next_cursor: "page-2",
    results: [
      {
        id: "P04637",
        title: "Cellular tumor antigen p53",
        url: "https://www.uniprot.org/uniprotkb/P04637",
        type: "protein",
        attributes: { organism: "Homo sapiens", length: 393 },
      },
      { id: "P04638", title: "p53 isoform", url: "javascript:alert(1)", type: "protein" },
      { id: "P04639", title: "p53 fragment", url: "data:text/html,<b>x</b>", type: "protein" },
    ],
  },
});

const NOTEBOOK = JSON.stringify({
  nbformat: 4,
  nbformat_minor: 5,
  metadata: { kernelspec: { display_name: "Python 3", language: "python", name: "python3" } },
  cells: [
    {
      cell_type: "markdown",
      metadata: {},
      source: [
        "# Saved analysis\n\n",
        "![inline](data:image/png;base64," + PNG_1X1 + ")\n\n",
        "![external](https://example.invalid/x.png)\n\n",
        "[paper](https://example.com/paper)\n",
      ],
    },
    {
      cell_type: "code",
      execution_count: 1,
      metadata: {},
      source: "print('saved output')\n",
      outputs: [
        { output_type: "stream", name: "stdout", text: ["saved output\n", "[OpenAI4S artifacts] figure.png\n"] },
        {
          output_type: "display_data",
          metadata: {},
          data: { "image/png": PNG_1X1, "text/plain": "<Figure size 1x1>" },
        },
        {
          output_type: "display_data",
          metadata: {},
          data: { "text/html": "<img src=x onerror=window.__notebookHtmlRan=1>" },
        },
      ],
    },
  ],
});

async function runCase(page, name, body) {
  const result = { name, ok: false };
  try {
    await body();
    result.ok = true;
  } catch (error) {
    result.error = redactSecrets(error?.stack || String(error));
    process.exitCode = 1;
  }
  summary.cases.push(result);
  return result;
}

async function main() {
  const port = await allocateLoopbackPort();
  assertion(port !== 8760, "the acceptance must not use the user's daemon port");
  const dataDir = fs.mkdtempSync(path.join(os.tmpdir(), "openai4s-artifact-preview-"));
  const appOrigin = `http://127.0.0.1:${port}`;
  const daemon = spawn(
    pythonPath,
    ["-m", "openai4s", "serve", "--no-browser", "--port", String(port)],
    {
      cwd: workspaceRoot,
      env: minimalChildEnvironment({
        OPENAI4S_DATA_DIR: dataDir,
        OPENAI4S_HOST: "127.0.0.1",
        OPENAI4S_PORT: String(port),
        OPENAI4S_ALLOW_NETWORK: "0",
        OPENAI4S_WEBUI: "",
      }),
      stdio: ["ignore", "pipe", "pipe"],
    },
  );
  const daemonStdout = boundedLogCollector(daemon.stdout);
  const daemonStderr = boundedLogCollector(daemon.stderr);
  let startupError = null;
  daemon.once("error", (error) => {
    startupError = error;
  });
  let browser = null;
  let token = null;
  let page = null;
  try {
    await waitUntil(
      "daemon startup",
      async () => {
        if (startupError) throw startupError;
        if (daemon.exitCode !== null) throw new Error(`daemon exited with ${daemon.exitCode}`);
        if (!fs.existsSync(path.join(dataDir, "access-token"))) return false;
        return (await fetch(`${appOrigin}/health`)).ok;
      },
      60000,
      250,
    );
    token = fs.readFileSync(path.join(dataDir, "access-token"), "utf8").trim();
    const headers = { "content-type": "application/json", "X-OpenAI4S-Token": token };
    const api = async (route, body) => {
      const response = await fetch(`${appOrigin}/api/v1${route}`, {
        method: body === undefined ? "GET" : "POST",
        headers,
        body: body === undefined ? undefined : JSON.stringify(body),
      });
      assertion(response.ok, `${route} answered ${response.status}`);
      return await response.json();
    };
    const projects = await api("/projects");
    const projectId = projects.projects?.[0]?.project_id;
    assertion(projectId, "no project to attach a session to");
    const frame = await api("/frames", { title: "artifact preview", project_id: projectId });
    const fid = frame.id || frame.frame_id;
    const upload = async (filename, contentType, bytes, frameId = fid) => {
      const result = await api("/uploads", {
        frame_id: frameId,
        project_id: projectId,
        filename,
        content_type: contentType,
        content_base64: Buffer.from(bytes).toString("base64"),
      });
      const artifactId = result.artifact_id || result.id;
      assertion(artifactId, `${filename} upload returned no artifact id`);
      const versions = await api(`/artifacts/${artifactId}/versions`);
      const versionId = versions.versions?.[0]?.version_id;
      assertion(versionId, `${filename} upload has no immutable version`);
      return { artifactId, versionId };
    };

    const sequence = await upload("alignment.a3m", "application/octet-stream", SMALL_MSA);
    const broken = await upload("broken-stream.a3m", "application/octet-stream", SMALL_MSA);
    const molecule = await upload("peptide.pdb", "chemical/x-pdb", PDB);
    const csv = await upload("counts.csv", "text/csv", SMALL_CSV);
    const markdown = await upload("report.md", "text/markdown", SMALL_MARKDOWN);
    const largeMarkdown = await upload(
      "large-report.md",
      "text/markdown",
      "# Large report\n\n" + "row of a long report\n".repeat(60000),
    );
    const oversized = await upload(
      "oversized.a3m",
      "application/octet-stream",
      ">oversized\n" + "ACDEFGHIKLMNPQRSTVWY".repeat(Math.ceil((8 * 1024 * 1024 + 64) / 20)),
    );
    const notebook = await upload("session.python.ipynb", "application/x-ipynb+json", NOTEBOOK);
    const scienceSearch = await upload("science-search.json", "application/json", SCIENCE_SEARCH);
    // Two immutable versions of the same artifact, to prove a fixed-version
    // preview and its download keep addressing version one.
    const history = await upload("history.csv", "text/csv", "revision,value\n1,11\n");
    await api(`/artifacts/${history.artifactId}/edit`, { content: "revision,value\n2,22\n" });
    const historyVersions = (await api(`/artifacts/${history.artifactId}/versions`)).versions || [];
    assertion(historyVersions.length >= 2, "history.csv did not keep two immutable versions");
    const firstVersion =
      historyVersions.find((row) => row.is_latest === false) || historyVersions[historyVersions.length - 1];
    // NV-02: a figure redrawn under the same name (V1 one pixel wide, V2 two),
    // and a file only another session of the project holds.
    const plot = await upload("plot.png", "image/png", pngOfWidth(1));
    const plotHead = await upload("plot.png", "image/png", pngOfWidth(2));
    assertion(plotHead.artifactId === plot.artifactId, "plot.png did not version in place");
    const plotV2 = ((await api(`/artifacts/${plot.artifactId}/versions`)).versions || []).find(
      (row) => row.version_id !== plot.versionId,
    )?.version_id;
    assertion(plotV2, "plot.png did not keep two immutable versions");
    // P1-2: a file whose first version's snapshot will be removed, so its
    // exact read must answer "unavailable" while the live file holds V2.
    const gone = await upload("gone.csv", "text/csv", "state,value\nfirst,1\n");
    await api(`/artifacts/${gone.artifactId}/edit`, { content: "state,value\nsecond,2\n" });
    const sibling = await api("/frames", { title: "artifact preview sibling", project_id: projectId });
    const elsewhere = await upload(
      "elsewhere.csv",
      "text/csv",
      "site,reading\nsibling-only,77\n",
      sibling.id || sibling.frame_id,
    );

    const playwrightModule = process.env.OPENAI4S_PLAYWRIGHT_MODULE;
    let playwright;
    try {
      playwright = await import("playwright");
    } catch (error) {
      if (!playwrightModule) throw error;
      playwright = await import(playwrightModule);
    }
    const { chromium } = playwright;
    browser = await chromium.launch({ headless: true, executablePath });
    const context = await browser.newContext({ viewport: { width: 1440, height: 1000 } });
    page = await context.newPage();
    const pageErrors = [];
    page.on("pageerror", (error) => pageErrors.push(String(error)));
    const requests = [];
    page.on("request", (request) => requests.push(request.url()));
    // Pass the token this harness read from its own data dir: authenticate()'s
    // default lookup would read the developer's ~/.openai4s token instead.
    await authenticate(page, appOrigin + "/", token);
    await page.waitForFunction(() => typeof window.openViewer === "function", null, {
      timeout: 30000,
    });
    // The dock only has a box once the workspace it belongs to is open; a bare
    // home page renders every pane with a zero-size parent.
    await page.evaluate(
      async ({ frameId, project }) => window.openConversation(frameId, project),
      { frameId: fid, project: projectId },
    );
    await page.locator("#workspace:not(.hidden)").waitFor({ state: "visible", timeout: 30000 });

    const open = async ({ artifactId, versionId }, filename) => {
      await page.evaluate(async (a) => window.openViewer(a), {
        id: artifactId,
        filename,
        version_id: versionId,
      });
      await page.locator("#dock-viewer .renderer-shell, #dock-viewer .dock-empty").waitFor({
        state: "visible",
        timeout: 30000,
      });
    };

    await runCase(page, "small sequence alignment renders", async () => {
      await open(sequence, "alignment.a3m");
      await page.locator("#dock-viewer .msa-viewport").waitFor({ timeout: 30000 });
      const text = await page.locator("#dock-viewer .bio-summary").innerText();
      assertion(/sequences|序列/i.test(text), `alignment summary missing: ${text}`);
    });

    // ART-2 (487e2489): a read over the limit is refused the same way every
    // time, so the card offers the exact download and no Retry.
    await runCase(page, "over-budget file fails honestly with exact download and no retry", async () => {
      await open(oversized, "oversized.a3m");
      await page.locator("#dock-viewer .renderer-fallback").waitFor({ timeout: 30000 });
      const card = await page.locator("#dock-viewer .renderer-fallback").innerText();
      assertion(/read limit|读取上限/i.test(card), `failure card did not name the limit: ${card}`);
      assertion(
        (await page
          .locator("#dock-viewer .renderer-fallback button", { hasText: /retry|重试/i })
          .count()) === 0,
        "an over-limit read still offers a Retry that can only be refused again",
      );
      const href = await page
        .locator("#dock-viewer .renderer-fallback a")
        .first()
        .getAttribute("href");
      assertion(
        href === `/api/v1/artifacts/versions/${oversized.versionId}`,
        `download is not the exact version: ${href}`,
      );
      // F2 rejects from Content-Length when it is oversized; the header request
      // itself is expected, the body must never be parsed into a preview.
      const reads = requests.filter((url) => url.includes(`/artifacts/versions/${oversized.versionId}`));
      assertion(reads.length <= 1, `over-budget artifact was fetched ${reads.length} times`);
      assertion(
        (await page.locator("#dock-viewer .bio-summary").count()) === 0,
        "an over-budget structure was parsed anyway",
      );
    });

    await runCase(page, "interrupted read shows failure and Retry re-reads", async () => {
      const byteUrl = `**/api/v1/artifacts/versions/${broken.versionId}`;
      let aborted = 0;
      await page.route(byteUrl, async (route) => {
        aborted += 1;
        await route.abort("failed");
      });
      try {
        await open(broken, "broken-stream.a3m");
        await page.locator("#dock-viewer .renderer-fallback").waitFor({ timeout: 30000 });
        assertion(aborted >= 1, "the byte read was never intercepted");
      } finally {
        await page.unroute(byteUrl);
      }
      await page.locator("#dock-viewer .renderer-fallback button").first().click();
      await page.locator("#dock-viewer .msa-viewport").waitFor({ timeout: 30000 });
    });

    await runCase(page, "molecule opens without falling back to a blank", async () => {
      await open(molecule, "peptide.pdb");
      await page.locator("#dock-viewer .mol-wrap").waitFor({ timeout: 30000 });
      // The frame is built before the bytes are read; wait for either the drawn
      // canvas or the documented text fallback rather than racing the read.
      await page
        .locator("#dock-viewer .mol-wrap canvas, #dock-viewer .mol-wrap pre")
        .first()
        .waitFor({ timeout: 30000 });
    });

    await runCase(page, "fullscreen molecule preserves the dock WebGL context", async () => {
      await open(molecule, "peptide.pdb");
      const dockCanvas = page.locator("#dock-viewer .mol-wrap canvas").first();
      await dockCanvas.waitFor({ timeout: 30000 });
      // The visible canvas may only be a bitmaprenderer. Read the actual
      // (possibly offscreen WebGL2) context through 3Dmol's renderer API.
      const currentContext = () => window.S?._molViewer?.getRenderer?.().getContext?.();
      const currentViewer = () => window.S?._molViewer;
      const contextAlive = (gl) => Boolean(gl && !gl.isContextLost());
      const atomCount = (viewer) => viewer.selectedAtoms({}).length;
      const dockModel = await page.evaluateHandle(currentViewer);
      const dockContext = await page.evaluateHandle(currentContext);
      assertion(await dockContext.evaluate(contextAlive), "dock did not create a live WebGL context");
      assertion(await dockModel.evaluate(atomCount) > 0, "dock molecule has no atoms");
      await page.locator("#dock-viewer").getByTitle(/Full.?screen|全屏/i).click();
      const modalCanvas = page.locator("#modal .mol-wrap canvas").first();
      let modalContext;
      let modalModel;
      try {
        await modalCanvas.waitFor({ timeout: 30000 });
        modalContext = await page.evaluateHandle(currentContext);
        modalModel = await page.evaluateHandle(currentViewer);
        assertion(await dockContext.evaluate(contextAlive), "fullscreen destroyed the dock WebGL context");
        assertion(await modalContext.evaluate(contextAlive), "fullscreen did not create a live WebGL context");
        assertion(await dockModel.evaluate(atomCount) > 0, "fullscreen cleared the dock molecule");
        assertion(await modalModel.evaluate(atomCount) > 0, "fullscreen molecule has no atoms");
        for (const [theme, color] of [["dark", 0x1c1c19], ["light", 0xffffff]]) {
          // The fresh profile follows the system theme, including while a
          // fullscreen modal covers the toolbar's manual toggle.
          await page.emulateMedia({ colorScheme: theme });
          await waitUntil(`both molecule backgrounds follow ${theme}`, async () =>
            await dockModel.evaluate((viewer) => viewer.bgColor) === color &&
            await modalModel.evaluate((viewer) => viewer.bgColor) === color, 5000, 50);
        }
      } finally {
        await page.locator("#modal-close").click();
      }
      assertion(await dockContext.evaluate(contextAlive), "closing fullscreen destroyed the dock WebGL context");
      assertion(await dockModel.evaluate(atomCount) > 0, "closing fullscreen cleared the dock molecule");
      assertion(await modalModel.evaluate(atomCount) === 0, "closing fullscreen retained its model");
      // Some 3Dmol renderers share an offscreen context; release it only when
      // the final viewer closes, which this dock transition exercises.
      await open(csv, "counts.csv");
      await waitUntil("last molecule WebGL cleanup", async () => !(await dockContext.evaluate(contextAlive)), 5000, 50);
      assertion(!(await modalContext.evaluate(contextAlive)), "fullscreen context leaked");
      await dockContext.dispose();
      await modalContext.dispose();
      await dockModel.dispose();
      await modalModel.dispose();
    });

    await runCase(page, "csv renders as a table", async () => {
      await open(csv, "counts.csv");
      await page.locator("#dock-viewer table.sheet").waitFor({ timeout: 30000 });
      const text = await page.locator("#dock-viewer table.sheet").innerText();
      assertion(text.includes("TP53") && text.includes("BRCA1"), "table did not show the saved rows");
    });

    await runCase(page, "saved science search shows records and keeps raw JSON", async () => {
      const before = requests.length;
      await open(scienceSearch, "science-search.json");
      await page.locator("#dock-viewer .science-results").waitFor({ timeout: 30000 });
      const text = await page.locator("#dock-viewer").innerText();
      assertion(
        /This file contains 3 records|本文件保存 3 条记录/.test(text),
        `saved-record count missing: ${text.slice(0, 200)}`,
      );
      assertion(
        /later pages|后续页/.test(text),
        "a saved next_cursor was not reported as a later page",
      );
      const rows = page.locator("#dock-viewer .science-record:not(.science-record-head)");
      assertion((await rows.count()) === 3, `expected 3 record rows, saw ${await rows.count()}`);
      const links = page.locator("#dock-viewer .science-record a");
      assertion(
        (await links.count()) === 1,
        `only the http(s) record may be a link, saw ${await links.count()}`,
      );
      assertion(
        (await links.first().getAttribute("target")) === "_blank" &&
          (await links.first().getAttribute("rel")) === "noopener noreferrer",
        "record link is missing its safe target/rel",
      );
      const rendered = await page.locator("#dock-viewer").innerText();
      assertion(rendered.includes("javascript:alert(1)"), "javascript URL was not kept as plain text");
      // Raw JSON tab uses the shared raw-source view on the exact version.
      await page.locator("#dock-viewer .science-tab").nth(1).click();
      await page.locator("#dock-viewer .renderer-source").waitFor({ timeout: 30000 });
      const raw = await page.locator("#dock-viewer .renderer-source").innerText();
      assertion(raw.includes('"query":"tp53"'), "raw JSON tab does not show the saved bytes");
      const href = await page
        .locator("#dock-viewer .science-pane a.outline-btn")
        .last()
        .getAttribute("href");
      assertion(
        href === `/api/v1/artifacts/versions/${scienceSearch.versionId}`,
        `raw JSON download is not the exact version: ${href}`,
      );
      const during = requests.slice(before);
      assertion(
        !during.some((url) => /\/kernel|\/execut|\/host/.test(new URL(url).pathname)),
        "the records view called a kernel/Host endpoint",
      );
      assertion(
        during.every((url) => new URL(url).origin === appOrigin),
        "the records view reached another origin",
      );
    });

    await runCase(page, "markdown states complete vs partial with the full-file entry", async () => {
      await open(markdown, "report.md");
      await page.locator("#dock-viewer .md.renderer-markdown").waitFor({ timeout: 30000 });
      // A complete preview renders as before: no truncation notice is added.
      assertion(
        (await page.locator("#dock-viewer .renderer-completeness").count()) === 0,
        "a complete markdown preview claimed to be truncated",
      );
      assertion(
        (await page.locator("#dock-viewer h1").innerText()).includes("Short report"),
        "markdown heading missing",
      );
      await open(largeMarkdown, "large-report.md");
      const partial = page.locator('#dock-viewer .renderer-completeness[data-state="partial"]');
      await partial.first().waitFor({ timeout: 30000 });
      // One notice above and one below the rendered body (F3/A3).
      assertion(
        (await partial.count()) === 2,
        `expected two partial notices, saw ${await partial.count()}`,
      );
      const note = await partial.first().innerText();
      assertion(/Partial preview|部分预览/i.test(note), `partial state not announced: ${note}`);
      const href = await page
        .locator("#dock-viewer a.outline-btn")
        .last()
        .getAttribute("href");
      assertion(
        href === `/api/v1/artifacts/versions/${largeMarkdown.versionId}`,
        `partial preview full-file link is not the exact version: ${href}`,
      );
    });

    await runCase(page, "notebook renders saved cells without executing or calling out", async () => {
      const versionsBefore = await api(`/artifacts/${notebook.artifactId}/versions`);
      const before = requests.length;
      await open(notebook, "session.python.ipynb");
      await page.locator("#dock-viewer .notebook-preview").waitFor({ timeout: 30000 });
      await page.locator("#dock-viewer .notebook-png").waitFor({ timeout: 30000 });
      const banner = await page.locator("#dock-viewer .notebook-readonly").innerText();
      assertion(
        /nothing was executed|未在本次查看时执行/i.test(banner),
        `read-only label missing: ${banner}`,
      );
      assertion(
        (await page.locator("#dock-viewer .notebook-cell").count()) === 2,
        "notebook cells were not rendered",
      );
      assertion(
        (await page.locator("#dock-viewer .notebook-markdown img").count()) === 0,
        "markdown cell produced an image node",
      );
      assertion(
        (await page.locator("#dock-viewer .notebook-markdown a").count()) === 0,
        "markdown cell produced a navigable link",
      );
      assertion(
        (await page.locator("#dock-viewer .notebook-output-unsupported").count()) === 1,
        "html output was not handled as unsupported",
      );
      // F5: the code cell is the copy-enabled code block.
      assertion(
        (await page.locator("#dock-viewer .notebook-code .cb-copy").count()) === 1,
        "the notebook code cell has no Copy button",
      );
      // The saved artifact line stays plain text; it must not be fetched.
      assertion(
        (await page.locator("#dock-viewer .notebook-output-text").innerText()).includes(
          "[OpenAI4S artifacts] figure.png",
        ),
        "the saved artifact line is missing",
      );
      assertion(
        (await page.locator('#dock-viewer img[src^="http"]').count()) === 0,
        "the notebook rendered an external image",
      );
      assertion(
        (await page.locator("#dock-viewer script, #dock-viewer iframe").count()) === 0,
        "the notebook inserted a script or iframe",
      );
      assertion(
        (await page.evaluate(() => window.__notebookHtmlRan)) === undefined,
        "notebook HTML output executed",
      );
      const during = requests.slice(before);
      const forbidden = during.filter((url) =>
        /\/kernel|\/execut|\/host\b|renderers\?/.test(new URL(url).pathname + new URL(url).search),
      );
      assertion(forbidden.length === 0, `notebook preview called ${forbidden.join(", ")}`);
      const foreign = during.filter((url) => new URL(url).origin !== appOrigin);
      assertion(foreign.length === 0, `notebook preview reached another origin: ${foreign.join(", ")}`);
      const kernel = await api(`/frames/${fid}/kernel`);
      const python = (kernel.kernels || []).find((item) => item.language === "python") || {};
      assertion(
        kernel.alive !== true && python.alive !== true,
        "opening the notebook started a kernel",
      );
      // Viewing never rewrote the file: same version identity and bytes hash.
      const versionsAfter = await api(`/artifacts/${notebook.artifactId}/versions`);
      assertion(
        JSON.stringify(versionsAfter) === JSON.stringify(versionsBefore),
        "opening the notebook changed the artifact version history",
      );
    });

    await runCase(page, "fullscreen notebook leaves the dock preview intact", async () => {
      await open(notebook, "session.python.ipynb");
      await page.locator("#dock-viewer .notebook-preview").waitFor();
      await page.locator("#dock-viewer").getByTitle(/Full.?screen|全屏/i).click();
      await page.locator("#modal .notebook-preview").waitFor();
      assertion(await page.locator("#dock-viewer .notebook-preview").count() === 1,
        "opening fullscreen cleared the dock notebook");
      await page.locator("#modal-close").click();
      assertion(await page.locator("#dock-viewer .notebook-preview").count() === 1,
        "closing fullscreen cleared the dock notebook");
      assertion(await page.locator("#modal .notebook-preview").count() === 0,
        "closing fullscreen kept the notebook resources alive");
    });

    await runCase(page, "closing a preview rejects its delayed descriptor", async () => {
      const delayed = await upload("delayed.ipynb", "application/x-ipynb+json", NOTEBOOK);
      const descriptorUrl = `${appOrigin}/api/v1/artifacts/${delayed.artifactId}/renderer?version=${delayed.versionId}`;
      const byteUrl = `${appOrigin}/api/v1/artifacts/versions/${delayed.versionId}`;
      let release;
      let started;
      const gate = new Promise((resolve) => { release = resolve; });
      const requested = new Promise((resolve) => { started = resolve; });
      await page.route(descriptorUrl, async (route) => {
        started();
        await gate;
        await route.continue();
      });
      const before = requests.length;
      try {
        await page.evaluate((a) => window.openArtifact(a),
          { id: delayed.artifactId, filename: "delayed.ipynb",
            version_id: delayed.versionId, _exactVersion: true });
        await Promise.race([requested, new Promise((_, reject) =>
          setTimeout(() => reject(new Error("descriptor request did not start")), 5000))]);
        await page.locator("#modal-close").click();
        const responded = page.waitForResponse(descriptorUrl);
        release();
        await responded;
        await page.waitForTimeout(100);
        assertion(!requests.slice(before).includes(byteUrl),
          "the closed modal started downloading its notebook");
      } finally {
        release();
        await page.unroute(descriptorUrl);
      }
    });

    await runCase(page, "fixed-version preview and download keep version one", async () => {
      await open(
        { artifactId: history.artifactId, versionId: firstVersion.version_id },
        "history.csv",
      );
      await page.locator("#dock-viewer table.sheet").waitFor({ timeout: 30000 });
      const href = await page
        .locator("#dock-viewer .viewer-head a[download]")
        .first()
        .getAttribute("href");
      assertion(
        href === `/api/v1/artifacts/versions/${firstVersion.version_id}`,
        `fixed-version download moved off version one: ${href}`,
      );
      const text = await page.locator("#dock-viewer table.sheet").innerText();
      assertion(text.includes("1") && !text.includes("2,22"), "fixed version preview showed latest bytes");
    });

    // NV-02: history entries are drawn by the same window contracts the
    // transcript uses for stored rows (`renderMessageRefChips`,
    // `buildStepCard`), into this session's message list.
    const historyChips = async (cls, refs) => {
      await page.evaluate(
        ({ cls: name, refs: rows }) => {
          const host = document.createElement("div");
          host.className = "msg user " + name;
          document.getElementById("messages").appendChild(host);
          window.renderMessageRefChips(host, rows);
        },
        { cls, refs },
      );
      return page.locator(`.${cls} .msg-ref-chip`);
    };
    const historyCard = async (cls, artifacts) => {
      await page.evaluate(
        ({ cls: name, artifacts: rows }) => {
          const handle = window.buildStepCard({
            step_id: name,
            kind: "artifact",
            status: "done",
            output: { artifacts: rows },
          });
          handle.card.classList.add(name);
          document.getElementById("messages").appendChild(handle.card);
        },
        { cls, artifacts },
      );
      return page.locator(`.${cls}`);
    };
    const viewerText = async () => await page.locator("#dock-viewer table.sheet").innerText();
    const viewerDownload = async () =>
      await page.locator("#dock-viewer .viewer-head a[download]").first().getAttribute("href");

    await runCase(page, "a history ref chip opens its recorded version; Files opens the head", async () => {
      const openHead = async () => {
        await page.evaluate(() => window.setActiveTab("files"));
        await page.locator(`#results-list .art[data-artifact-id="${history.artifactId}"]`).click();
        await waitUntil("the head in the viewer", async () => (await viewerText()).includes("22"));
        const head = await viewerDownload();
        assertion(!String(head).includes("/versions/"), `the Files card pinned a version: ${head}`);
      };
      // The file is listed (and open) at its head, version two...
      await openHead();
      const chip = await historyChips("nv02-chip", [
        { display_name: "history.csv", artifact_id: history.artifactId, version_id: firstVersion.version_id },
      ]);
      // ...and the message's chip still opens the version it recorded.
      await chip.click();
      await waitUntil("the recorded version in the viewer", async () =>
        (await viewerDownload()) === `/api/v1/artifacts/versions/${firstVersion.version_id}`);
      const recorded = await viewerText();
      assertion(recorded.includes("11") && !recorded.includes("22"), `chip showed other bytes: ${recorded}`);
      await openHead();
    });

    await runCase(page, "a reopened step card draws and opens the figure version it recorded", async () => {
      const card = await historyCard("nv02-card", [
        { filename: "plot.png", artifact_id: plot.artifactId, version_id: plot.versionId },
      ]);
      const img = card.locator(".s-fig img");
      assertion(
        (await img.getAttribute("src")) === `/api/v1/artifacts/versions/${plot.versionId}`,
        "the card's figure is not the recorded version",
      );
      // V1 is one pixel wide; the head (V2) is two. The image is lazy: show it.
      await img.scrollIntoViewIfNeeded();
      const width = await waitUntil("the recorded figure to load", async () =>
        await img.evaluate((node) => (node.complete ? node.naturalWidth : 0)));
      assertion(width === 1, `the card drew ${width}px-wide bytes, not version one`);
      await card.locator(".s-fig").click();
      await waitUntil("the recorded figure in the viewer", async () =>
        (await viewerDownload()) === `/api/v1/artifacts/versions/${plot.versionId}`);
      assertion(plotV2 !== plot.versionId, "the head is a different version");
    });

    await runCase(page, "a card or chip that recorded no version says so and opens nothing", async () => {
      const card = await historyCard("nv02-unrecorded", [
        { filename: "plot.png", artifact_id: plot.artifactId },
      ]);
      assertion((await card.locator("img").count()) === 0, "an unrecorded figure drew the head");
      const note = await card.locator(".s-fig-note").innerText();
      assertion(/Historical version not recorded|历史版本未记录/.test(note), `no unrecorded note: ${note}`);
      const before = await viewerDownload();
      await card.locator(".s-fig").click();
      await waitUntil("the unrecorded hint", async () =>
        /Historical version not recorded|历史版本未记录/.test(await page.locator("#composer-hint").innerText()));
      const chip = await historyChips("nv02-chip-unrecorded", [
        { display_name: "history.csv", artifact_id: history.artifactId },
      ]);
      await chip.click();
      assertion((await viewerDownload()) === before, "an unrecorded entry changed the viewer");
    });

    await runCase(page, "an uncached ref to another session's file opens through the server", async () => {
      const chip = await historyChips("nv02-chip-elsewhere", [
        { display_name: "elsewhere.csv", artifact_id: elsewhere.artifactId, version_id: elsewhere.versionId },
      ]);
      await chip.click();
      await waitUntil("the other session's file", async () => (await viewerText()).includes("sibling-only"));
      assertion(
        (await viewerDownload()) === `/api/v1/artifacts/versions/${elsewhere.versionId}`,
        "the cross-session chip did not open its recorded version",
      );
    });

    await runCase(page, "a late version lookup does not replace the newer view", async () => {
      const held = `**/api/v1/artifacts/${history.artifactId}/versions`;
      let release;
      let started;
      const gate = new Promise((resolve) => { release = resolve; });
      const requested = new Promise((resolve) => { started = resolve; });
      await page.route(held, async (route) => {
        started();
        await gate;
        // A case that failed first has already unrouted this request.
        await route.continue().catch(() => {});
      });
      try {
        const chips = await historyChips("nv02-chip-race", [
          { display_name: "history.csv", artifact_id: history.artifactId, version_id: firstVersion.version_id },
          { display_name: "elsewhere.csv", artifact_id: elsewhere.artifactId, version_id: elsewhere.versionId },
        ]);
        await chips.nth(0).click();
        await Promise.race([requested, new Promise((_, reject) =>
          setTimeout(() => reject(new Error("the first lookup did not start")), 5000))]);
        await chips.nth(1).click();
        await waitUntil("the newer view", async () =>
          (await viewerDownload()) === `/api/v1/artifacts/versions/${elsewhere.versionId}`);
        const answered = page.waitForResponse((response) =>
          response.url().endsWith(`/api/v1/artifacts/${history.artifactId}/versions`));
        release();
        await answered;
        await page.waitForTimeout(300);
        assertion(
          (await viewerDownload()) === `/api/v1/artifacts/versions/${elsewhere.versionId}`,
          "the late answer replaced the newer view",
        );
        assertion((await viewerText()).includes("sibling-only"), "the newer preview was replaced");
      } finally {
        release();
        await page.unroute(held);
      }
    });

    // P1-2: a completion links the exact version its turn produced. The
    // answer is drawn by the workbench's own markdown renderer into this
    // session's message list, and clicked like a reader would.
    const answer = async (cls, markdown) => {
      await page.evaluate(
        ({ cls: name, md }) => {
          const host = document.createElement("div");
          host.className = "md " + name;
          host.innerHTML = window.renderMd(md);
          document.getElementById("messages").appendChild(host);
        },
        { cls, md: markdown },
      );
      return page.locator(`.${cls} a`).first();
    };
    const exactUrl = (versionId) => `/api/v1/artifacts/versions/${encodeURIComponent(versionId)}`;

    await runCase(page, "an exact completion link opens its own version; Files opens the head", async () => {
      const link = await answer(
        "p12-old-answer",
        `Artifacts:\n- [history.csv](${exactUrl(firstVersion.version_id)})`,
      );
      assertion(
        (await link.getAttribute("href")) === exactUrl(firstVersion.version_id),
        "the markdown renderer changed the exact link",
      );
      const tabs = context.pages().length;
      await link.click();
      await waitUntil("the answer's own version in the viewer", async () =>
        (await viewerDownload()) === exactUrl(firstVersion.version_id));
      const shown = await viewerText();
      assertion(shown.includes("11") && !shown.includes("22"), `the old answer showed other bytes: ${shown}`);
      assertion(context.pages().length === tabs, "the exact link left the workbench for a new tab");
      await page.evaluate(() => window.setActiveTab("files"));
      await page.locator(`#results-list .art[data-artifact-id="${history.artifactId}"]`).click();
      await waitUntil("the head in the viewer", async () => (await viewerText()).includes("22"));
      assertion(!String(await viewerDownload()).includes("/versions/"), "the Files card pinned a version");
    });

    await runCase(page, "an exact link to the head version opens it pinned", async () => {
      const head = historyVersions.find((row) => row.is_latest === true)?.version_id;
      assertion(head && head !== firstVersion.version_id, "history.csv has no distinct head");
      const link = await answer("p12-head-answer", `- [history.csv](${exactUrl(head)})`);
      await link.click();
      await waitUntil("the pinned head", async () => (await viewerDownload()) === exactUrl(head));
      assertion((await viewerText()).includes("22"), "the pinned head showed other bytes");
    });

    await runCase(page, "a version whose snapshot is gone says so and never shows the live bytes", async () => {
      const goneVersions = (await api(`/artifacts/${gone.artifactId}/versions`)).versions || [];
      const goneV1 = goneVersions.find((row) => row.is_latest === false)?.version_id;
      assertion(goneV1 === gone.versionId, "gone.csv did not keep its first version");
      const snapshots = path.join(dataDir, "artifact-versions");
      const named = fs.readdirSync(snapshots).filter((name) => name.startsWith(`${goneV1}__`));
      assertion(named.length === 1, `expected one snapshot for gone.csv v1, saw ${named.length}`);
      fs.unlinkSync(path.join(snapshots, named[0]));

      const response = await fetch(`${appOrigin}${exactUrl(goneV1)}`, { headers });
      const body = await response.text();
      assertion(response.status === 404, `the exact read answered ${response.status}`);
      assertion(JSON.parse(body).code === "artifact_version_unavailable", `unexpected refusal: ${body}`);
      assertion(!body.includes("second"), "the exact read answered with the live bytes");

      const link = await answer("p12-gone-answer", `- [gone.csv](${exactUrl(goneV1)})`);
      await link.click();
      const card = page.locator("#dock-viewer .renderer-fallback");
      await card.waitFor({ timeout: 30000 });
      const reason = await card.innerText();
      assertion(/snapshot is unavailable|快照不可用/.test(reason), `the pinned tab gave no reason: ${reason}`);
      assertion(!reason.includes("second"), "the pinned tab showed the live bytes");
      assertion(
        (await card.locator("button", { hasText: /retry|重试/i }).count()) === 0,
        "an unavailable snapshot still offers a Retry that can only be refused again",
      );

      await page.locator("#dock-viewer").getByTitle(/^(More|更多)$/).click();
      await page.getByText(/^(Version history|版本历史)$/).click();
      const rows = page.locator("#modal .ver-row");
      await waitUntil("both versions in the history", async () => (await rows.count()) === 2);
      const older = rows.nth(1);
      assertion(
        /Snapshot unavailable|快照不可用/.test(await older.innerText()),
        `the history row gave no reason: ${await older.innerText()}`,
      );
      assertion((await older.locator("a").count()) === 0, "the history still links a version it cannot serve");
      assertion((await rows.nth(0).locator("a").count()) >= 1, "the current version lost its View link");
      await page.locator("#modal-close").click();
    });

    await runCase(page, "no page errors during the preview cases", async () => {
      assertion(pageErrors.length === 0, `page errors: ${pageErrors.join(" | ")}`);
    });

    summary.ok = summary.cases.every((result) => result.ok);
    if (!summary.ok) process.exitCode = 1;
    await context.close();
  } finally {
    try {
      if (browser) await browser.close();
    } catch {
      /* already closed */
    }
    daemon.kill("SIGTERM");
    const exited = await Promise.race([
      new Promise((resolve) => daemon.once("exit", () => resolve(true))),
      new Promise((resolve) => setTimeout(() => resolve(false), 15000)),
    ]);
    summary.daemon_cleanup = exited;
    if (!exited) {
      daemon.kill("SIGKILL");
      summary.ok = false;
      process.exitCode = 1;
    }
    if (!summary.ok) {
      summary.daemon_log = redactSecrets(
        `${daemonStdout()}\n${daemonStderr()}`,
        token,
      ).trim().slice(-16 * 1024);
    }
    fs.rmSync(dataDir, { recursive: true, force: true });
    console.log("SUMMARY " + JSON.stringify(summary));
  }
}

await main();
