import { withBase } from "../../base-path";
import { el, previewObjectUrl, previewReadSignal } from "./api";
import { viewerT } from "./viewer-copy";
import "./structure-depiction.css";

/**
 * H-99: a read-only 2D drawing of every structure in a `.smi` (one per
 * SMILES line) or `.sdf` (one per record) file, on by default.
 *
 * The drawing engine is the vendored Ketcher (3.7.0, already in the tree for
 * the flag-gated editor): one hidden, same-origin frame of its own entry page
 * (`/static/vendor/ketcher/index.html`, served with its own policy), loaded
 * once per page and reused. Each structure goes through
 * `ketcher.generateImage(…, {outputFormat: "svg"})`, one at a time, and the
 * SVG is shown as an `<img>` from a blob URL the view owns: an image, so
 * nothing in it runs, and the workbench policy (`img-src blob:`) is
 * unchanged. Editing stays behind `OPENAI4S_STAGE9_ARTIFACT_WORKBENCH`; this
 * view has no editor and saves nothing. When Ketcher cannot load, the viewer
 * keeps what it showed before (the SMILES list, the first record's drawing).
 */

export type StructureInput = { label: string; data: string };
/** One engine's drawing call; `retire` stops that engine for good (R1-UIB-17). */
export type Depict = ((data: string) => Promise<Blob>) & { retire?: () => void };
type DepicterLoader = () => Promise<Depict>;

/** Structures drawn per file; the rest stay in the source listing. */
export const MAX_DEPICTIONS = 24;
/** How long the engine may take to start, and one drawing to finish. */
const ENGINE_START_MS = 60_000;
const DEPICT_MS = 20_000;

type KetcherApi = { generateImage: (data: string, options: { outputFormat: "svg" }) => Promise<Blob> };

class DrawingTimeout extends Error {}

function withTimeout<T>(promise: Promise<T>, ms: number, what: string): Promise<T> {
  return new Promise<T>((resolve, reject) => {
    const timer = setTimeout(() => reject(new DrawingTimeout(`${what} timed out`)), ms);
    promise.then(
      (value) => {
        clearTimeout(timer);
        resolve(value);
      },
      (error: unknown) => {
        clearTimeout(timer);
        reject(error);
      },
    );
  });
}

/** The vendored Ketcher in a hidden frame, once it exposes `window.ketcher`. */
const ketcherLoader: DepicterLoader = () =>
  new Promise<Depict>((resolve, reject) => {
    const frame = document.createElement("iframe");
    frame.className = "structure-engine";
    frame.title = "Ketcher";
    frame.setAttribute("aria-hidden", "true");
    frame.tabIndex = -1;
    frame.src = withBase("/static/vendor/ketcher/index.html");
    document.body.appendChild(frame);
    const started = Date.now();
    const poll = (): void => {
      let api: KetcherApi | null = null;
      try {
        api = (frame.contentWindow as (Window & { ketcher?: KetcherApi }) | null)?.ketcher || null;
      } catch {
        api = null;
      }
      if (api && typeof api.generateImage === "function") {
        const ketcher = api;
        // Removing the frame ends its page, and with it the worker still
        // drawing a structure that ran out of time.
        resolve(Object.assign((data: string) => ketcher.generateImage(data, { outputFormat: "svg" }), { retire: () => frame.remove() }));
        return;
      }
      if (Date.now() - started > ENGINE_START_MS) {
        frame.remove();
        reject(new Error("the structure engine did not start"));
        return;
      }
      setTimeout(poll, 250);
    };
    poll();
  });

let loader: DepicterLoader = ketcherLoader;
let loading: Promise<Depict> | null = null;
/** Drawings run one after another: one engine, one structure at a time. */
let queue: Promise<unknown> = Promise.resolve();

/** Test seam: replace (or, with null, restore) the drawing engine. */
export function setStructureDepicter(next: DepicterLoader | null): void {
  loader = next || ketcherLoader;
  loading = null;
  queue = Promise.resolve();
}

function loadDepicter(): Promise<Depict> {
  if (!loading) {
    loading = Promise.resolve()
      .then(() => loader())
      .catch((error: unknown) => {
        loading = null;
        throw error;
      });
  }
  return loading;
}

/**
 * R1-UIB-17: Ketcher draws one structure at a time and cannot be told to
 * stop. A drawing that ran out of time kept its engine busy, so the next
 * one spent its own 20 s waiting behind it: after three slow structures,
 * benzene and ethanol were marked "could not be drawn". A drawing that runs
 * out of time now retires its engine, and the next starts a fresh one.
 */
function drawOne(data: string): Promise<Blob> {
  const step = (): Promise<Blob> => {
    const engine = loadDepicter();
    return engine.then((depict) =>
      withTimeout(depict(data), DEPICT_MS, "drawing").catch((error: unknown) => {
        if (error instanceof DrawingTimeout && loading === engine) {
          loading = null;
          depict.retire?.();
        }
        throw error;
      }),
    );
  };
  const run = queue.then(step, step);
  queue = run.catch(() => undefined);
  return run;
}

/** The records of an SD file: each molblock (through `M  END`) and its title line. */
export function sdfRecords(text: string): Array<{ title: string; molblock: string }> {
  const records: Array<{ title: string; molblock: string }> = [];
  const chunks = String(text || "").replace(/\r\n?/g, "\n").split(/^\$\$\$\$[ \t]*$/m);
  for (const [index, chunk] of chunks.entries()) {
    // A record after a `$$$$` starts past that line's own newline. The first
    // starts at its title line, which RDKit leaves empty for an unnamed
    // molecule: that line is the molblock's first header line, kept.
    const body = index ? chunk.replace(/^\n/, "") : chunk;
    if (!body.trim()) continue;
    // The molblock ends at `M  END`; data items after it are not structure.
    const lines = body.split("\n");
    const end = lines.findIndex((line) => /^M {2}END\s*$/.test(line));
    const molblock = (end >= 0 ? lines.slice(0, end + 1) : lines).join("\n") + "\n";
    records.push({ title: (lines[0] || "").trim(), molblock });
  }
  return records;
}

/** What to draw for this file: one entry per SMILES line or SD record, at most `MAX_DEPICTIONS`. */
export function structureInputs(
  text: string,
  filename: string,
  smilesLines: ((text: string) => Array<{ smiles: string; name: string }>) | null,
): { items: StructureInput[]; total: number } {
  const name = String(filename || "").toLowerCase();
  let all: StructureInput[] = [];
  if (/\.(smi|smiles)$/.test(name) && smilesLines) {
    // R1-UIB-18: the list cuts a SMILES at 2000 characters, and a drawing of
    // the cut text is another molecule under this line's name. Draw the
    // whole SMILES of the same line (the list's lines are the text's
    // non-empty, non-comment lines, in order; a line the cut text does not
    // start is never used).
    const whole = String(text || "")
      .replace(/\r\n?/g, "\n")
      .split("\n")
      .map((line) => line.trim())
      .filter((line) => line && line[0] !== "#")
      .map((line) => line.split(/\s+/)[0] || "");
    all = smilesLines(text)
      .map((line, index) => {
        const full = whole[index] || "";
        return { line, smiles: full.length > line.smiles.length && full.startsWith(line.smiles) ? full : line.smiles };
      })
      .filter(({ smiles }) => !!smiles)
      .map(({ line, smiles }) => ({ label: line.name || line.smiles, data: smiles }));
  } else if (/\.sdf$/.test(name)) {
    all = sdfRecords(text).map((record, index) => ({
      label: record.title || viewerT("viewer.structure.record", index + 1),
      data: record.molblock,
    }));
  }
  return { items: all.slice(0, MAX_DEPICTIONS), total: all.length };
}

/**
 * Draw `items` as a grid at the top of `wrap`. `onDrawn` runs once at least
 * one structure was drawn, so the caller can retire what the drawings
 * replace; when the engine does not load, `wrap` is left as it was.
 */
export function renderStructureDepictions(
  wrap: HTMLElement,
  items: StructureInput[],
  total: number,
  onDrawn: () => void,
): void {
  if (!items.length) return;
  const status = el("div", "renderer-note structure-status", viewerT("viewer.structure.drawing"));
  const grid = el("div", "structure-grid");
  wrap.insertBefore(grid, wrap.firstChild);
  wrap.insertBefore(status, grid);
  const signal = previewReadSignal(wrap);
  const gone = (): boolean => !wrap.isConnected || !!signal?.aborted;
  loadDepicter()
    .then(async () => {
      let drawn = 0;
      for (const item of items) {
        if (gone()) return;
        const figure = el("figure", "structure-depiction");
        try {
          const blob = await drawOne(item.data);
          const bytes = new Uint8Array(await blob.arrayBuffer());
          if (!bytes.length) throw new Error("empty drawing");
          if (gone()) return;
          const img = el("img", "structure-image");
          img.alt = item.label;
          img.src = previewObjectUrl(bytes, "image/svg+xml", wrap);
          figure.appendChild(img);
          drawn += 1;
        } catch {
          if (gone()) return;
          figure.appendChild(el("div", "structure-failed", viewerT("viewer.structure.failed")));
        }
        figure.appendChild(el("figcaption", "structure-caption", item.label));
        grid.appendChild(figure);
      }
      status.remove();
      if (total > items.length) {
        wrap.insertBefore(el("div", "renderer-note structure-more", viewerT("viewer.structure.more", items.length)), grid.nextSibling);
      }
      if (drawn) onDrawn();
      else grid.remove();
    })
    .catch(() => {
      status.remove();
      grid.remove();
    });
}
