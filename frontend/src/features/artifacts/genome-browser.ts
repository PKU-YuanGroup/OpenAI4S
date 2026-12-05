import { el, previewReadSignal } from "./api";
import type { GenomeParse } from "./catalog";
import { viewerT } from "./viewer-copy";
import "./genome-browser.css";

/**
 * H-97: VCF / BED / GFF / GTF / bedGraph open in an embedded genome browser
 * (igv.js, MIT), with the interval list as a tab beside it.
 *
 * - igv.js is loaded on demand (`import("igv")`, its own chunk), only when a
 *   genome file is opened, so the main bundle does not grow.
 * - Nothing is fetched from anywhere: the track is the text the viewer already
 *   read through the bounded preview read, handed to igv as a `File`, and the
 *   reference is a chromosome-sizes table built from the file itself (VCF
 *   `##contig` / GFF `##sequence-region` lengths, else the furthest interval).
 *   igv's genome list and its locus web service are switched off; the
 *   workbench CSP (`connect-src 'self'`) would refuse them anyway. No reference
 *   genome or annotation is loaded, which the pane says.
 * - igv writes popups, track names and multi-locus labels with `innerHTML`.
 *   The track name is escaped here, popups are rebuilt from igv's name/value
 *   list as escaped text (`trackclick`), and a file whose contig names carry
 *   markup characters is not opened in the browser at all.
 * - When igv cannot load (chunk, parse, no contigs), the interval list is
 *   shown, as before H-97, with a note.
 */

type IgvBrowser = {
  on: (event: string, handler: (...args: unknown[]) => unknown) => void;
  visibilityChange?: () => unknown;
};
export type IgvApi = {
  createBrowser: (div: HTMLElement, config: Record<string, unknown>) => Promise<IgvBrowser>;
  removeBrowser: (browser: IgvBrowser) => void;
};
type IgvLoader = () => Promise<IgvApi>;

const defaultLoader: IgvLoader = () =>
  import("./igv-entry").then((mod) => {
    const api = ((mod as { default?: unknown }).default ?? mod) as IgvApi;
    if (!api || typeof api.createBrowser !== "function") throw new Error("igv.js did not load");
    return api;
  });

let loader: IgvLoader = defaultLoader;
let loading: Promise<IgvApi> | null = null;

/** Test seam: replace (or, with null, restore) how igv.js is loaded. */
export function setIgvLoader(next: IgvLoader | null): void {
  loader = next || defaultLoader;
  loading = null;
}

/** The igv.js chunk, loaded once; a failed load is retried next time. */
function loadIgv(): Promise<IgvApi> {
  if (!loading) {
    loading = loader().catch((error: unknown) => {
      loading = null;
      throw error;
    });
  }
  return loading;
}

export type IgvTrackSpec = { type: "annotation" | "variant" | "wig"; format: string };

/** igv's track type and format for what `parseGenome` recognised. */
export function igvTrack(format: string, filename: string): IgvTrackSpec | null {
  const name = String(filename || "").toLowerCase();
  switch (format) {
    case "VCF":
      return { type: "variant", format: "vcf" };
    case "GTF":
      return { type: "annotation", format: "gtf" };
    case "GFF":
      return { type: "annotation", format: /\.gff3$/.test(name) ? "gff3" : "gff" };
    case "bedGraph":
      return { type: "wig", format: "bedgraph" };
    case "BED":
      return { type: "annotation", format: "bed" };
    default:
      return null;
  }
}

/** Header lines a contig length is read from, at most. */
const HEADER_LINES = 100_000;

/** Lengths the file declares: VCF `##contig=<ID=…,length=…>`, GFF `##sequence-region id start end`. */
export function declaredContigs(text: string): Map<string, number> {
  const lengths = new Map<string, number>();
  let start = 0;
  for (let count = 0; count < HEADER_LINES && start < text.length; count += 1) {
    let end = text.indexOf("\n", start);
    if (end < 0) end = text.length;
    const line = text.slice(start, end).replace(/\r$/, "");
    start = end + 1;
    if (!line) continue;
    if (line[0] !== "#" && !/^(track|browser)\s/i.test(line)) break;
    const contig = /^##contig=<(.*)>\s*$/i.exec(line);
    if (contig) {
      const id = /(?:^|,)ID=([^,>]+)/i.exec(contig[1] || "");
      const length = /(?:^|,)length=(\d+)/i.exec(contig[1] || "");
      if (id && length) lengths.set(id[1] as string, Number(length[1]));
      continue;
    }
    const region = /^##sequence-region\s+(\S+)\s+(\d+)\s+(\d+)/i.exec(line);
    if (region) lengths.set(region[1] as string, Number(region[3]));
  }
  return lengths;
}

/** A contig name igv may write into markup: no whitespace, no markup characters. */
const SAFE_CONTIG = /^[^\s<>&"'`\\]+$/;

export type GenomeBrowserPlan = {
  track: IgvTrackSpec;
  contigs: Array<{ name: string; length: number }>;
  locus: string;
};

/** What igv is given, or null when the browser should not open on this file. */
export function genomeBrowserPlan(text: string, parsed: GenomeParse, filename: string): GenomeBrowserPlan | null {
  const track = igvTrack(parsed.format, filename);
  if (!track || !parsed.features.length) return null;
  const furthest = new Map<string, number>();
  for (const chromosome of parsed.chromosomes) {
    furthest.set(chromosome.chrom, Math.max(furthest.get(chromosome.chrom) || 0, chromosome.end));
  }
  const declared = declaredContigs(text);
  const contigs: Array<{ name: string; length: number }> = [];
  const seen = new Set<string>();
  const add = (name: string, length: number) => {
    if (seen.has(name)) return;
    seen.add(name);
    contigs.push({ name, length: Math.max(1, length, furthest.get(name) || 0) });
  };
  for (const [name, length] of declared) add(name, length);
  for (const chromosome of parsed.chromosomes) add(chromosome.chrom, chromosome.end);
  if (!contigs.every((contig) => SAFE_CONTIG.test(contig.name))) return null;
  const first = parsed.chromosomes[0];
  if (!first) return null;
  // The first stretch of the file that holds features, with a margin so the
  // outermost ones are not on the edge, never under igv's 40 bp.
  const length = contigs.find((contig) => contig.name === first.chrom)?.length || first.end;
  const margin = Math.max(20, Math.round((first.end - first.start) * 0.05));
  const from = Math.max(1, first.start + 1 - margin);
  const to = Math.min(length, Math.max(first.end + margin, from + 40));
  return { track, contigs, locus: `${first.chrom}:${from}-${to}` };
}

const ESCAPES: Record<string, string> = { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" };

export function escapeHtml(value: unknown): string {
  return String(value ?? "").replace(/[&<>"']/g, (ch) => ESCAPES[ch] as string);
}

// Sticky: tried only at the `<` it is given, never searched for.
const LINE_BREAK = /<br\s*\/?>/iy;
const ENTITY = /^&(?:(?:amp|lt|gt|quot|#39|nbsp);|nbsp)/i;
const DECODED: Record<string, string> = {
  "&amp;": "&",
  "&lt;": "<",
  "&gt;": ">",
  "&quot;": '"',
  "&#39;": "'",
  "&nbsp;": " ",
  "&nbsp": " ",
};

/**
 * igv's own HTML fragments, as plain text (they quote file content). Three
 * passes, each linear, give the text the chain of replacements before them
 * gave (genome-browser.textof.json holds it): every line break becomes a
 * space; then every tag, a `<` to the first `>` after it, is left out, and a
 * `<` with no `>` after it stays; then the entities igv writes are decoded,
 * each once. The result is text, not markup, and may hold `<` or `&`: every
 * caller escapes it.
 */
function textOf(html: unknown): string {
  return decodedEntities(withoutTags(spacedLineBreaks(String(html ?? ""))));
}

function spacedLineBreaks(source: string): string {
  let text = "";
  let from = 0;
  // A line break holds only its first `<`, so the next `<` is past its end.
  for (let at = source.indexOf("<"); at !== -1; at = source.indexOf("<", at + 1)) {
    LINE_BREAK.lastIndex = at;
    if (!LINE_BREAK.test(source)) continue;
    text += `${source.slice(from, at)} `;
    from = LINE_BREAK.lastIndex;
  }
  return text + source.slice(from);
}

function withoutTags(source: string): string {
  let text = "";
  let from = 0;
  for (let open = source.indexOf("<"); open !== -1; open = source.indexOf("<", from)) {
    const close = source.indexOf(">", open);
    // No `>` after this `<` means none after any later `<`: the rest is text.
    if (close === -1) break;
    text += source.slice(from, open);
    from = close + 1;
  }
  return text + source.slice(from);
}

function decodedEntities(source: string): string {
  let text = "";
  let from = 0;
  for (let at = source.indexOf("&"); at !== -1; at = source.indexOf("&", at + 1)) {
    const entity = ENTITY.exec(source.slice(at, at + 6));
    if (!entity) continue;
    text += source.slice(from, at) + (DECODED[entity[0].toLowerCase()] as string);
    from = at + entity[0].length;
  }
  return text + source.slice(from);
}

/**
 * A feature popup rebuilt from igv's name/value list, every piece escaped.
 * igv's default puts the file's INFO/attribute values into `innerHTML`.
 * `false` tells igv to show no popup.
 */
export function popupHtml(_track: unknown, data: unknown): string | false {
  if (!Array.isArray(data) || !data.length) return false;
  // igv shows this inside its shadow root: plain elements, its own styles.
  const fragment = (html: unknown): string => {
    const text = textOf(html);
    // igv's own separators (`<hr>`, `<hr/>`) stay rules; nothing else is markup.
    if (!text.trim() && /<hr\b/i.test(String(html ?? ""))) return "<hr>";
    return `<div>${escapeHtml(text)}</div>`;
  };
  const rows = data.map((item) => {
    if (item && typeof item === "object") {
      const rec = item as { name?: unknown; value?: unknown; html?: unknown };
      if (rec.name != null) {
        return `<div><strong>${escapeHtml(textOf(rec.name))}</strong> ${escapeHtml(textOf(rec.value))}</div>`;
      }
      if (rec.html != null) return fragment(rec.html);
    }
    return fragment(item);
  });
  return rows.join("");
}

function igvConfig(plan: GenomeBrowserPlan, text: string, filename: string): Record<string, unknown> {
  const name = filename || "track";
  const sizes = plan.contigs.map((contig) => `${contig.name}\t${contig.length}\n`).join("");
  return {
    reference: {
      // igv shows the id in its bar; the pane's note says what it is.
      id: "file",
      name: "file",
      format: "chromsizes",
      fastaURL: new File([sizes], "contigs.chrom.sizes", { type: "text/plain" }),
      wholeGenomeView: false,
    },
    // Nothing from the internet: no hosted genome list, no locus web service.
    loadDefaultGenomes: false,
    search: false,
    queryParametersSupported: false,
    // The viewer is narrow: keep the locus box, chromosome list and zoom in view.
    showCircularViewButton: false,
    showCenterGuideButton: false,
    showCursorTrackingGuideButton: false,
    locus: plan.locus,
    tracks: [
      {
        ...plan.track,
        name: escapeHtml(name),
        url: new File([text], name, { type: "text/plain" }),
        indexed: false,
      },
    ],
  };
}

/**
 * R1-UIB-1: igv draws inside its own shadow root and resets its root with
 * `all: initial`, so in the dark theme its text and inputs took the page's
 * dark-scheme colours (white) on the light canvas the host keeps: the locus
 * box, track names and popups read white on white. This sheet, added after
 * igv's own in that shadow root, keeps igv's UI in the light scheme.
 *
 * R1-UIB-2: igv's error dialog ("Unrecognized locus", a failed track) is
 * fixed to the window, 400 px wide and centred on it, so beside the
 * conversation it covered the chat and on a phone it was wider than the
 * screen. It is placed inside igv's own (positioned) root instead, above
 * igv's popups (same z-index, later in the tree), which could now cover its
 * OK button.
 *
 * R1-UIB-6: igv's toolbar is one row that never wraps. In the dock
 * (40% of a 1280 px window) a file with more than one sequence, which adds a
 * sequence menu, pushed the zoom buttons past the window's edge, out of
 * reach. The toolbar wraps its buttons onto a second row instead.
 *
 * R1-UIB-16: the toolbar's left half (logo, sequence menu, locus box with
 * its search button, window size) is itself rows igv never wraps; on a
 * 375 px phone it stayed 404-470 px wide in igv's 346 px box, so the search
 * button and the window size were cut off at the right edge. That half
 * wraps too, and the locus box narrows (igv's 240 px stays its widest)
 * rather than run past the edge. The selectors repeat igv's own, so this
 * later sheet wins over them.
 */
const IGV_LEFT = ".igv-navbar .igv-navbar-left-container";
const IGV_LOCUS = IGV_LEFT + " .igv-navbar-genomic-location";
const IGV_SIZE_GROUP = IGV_LOCUS + " .igv-locus-size-group";
export const IGV_SHADOW_CSS =
  ".igv-container{color-scheme:light;color:#141413}" +
  ".igv-ui-alert-dialog-container{position:absolute;top:8px;z-index:2049;box-sizing:border-box;max-width:calc(100% - 16px)}" +
  ".igv-navbar{flex-wrap:wrap;height:auto;min-height:32px}" +
  ".igv-navbar-right-container{margin-left:auto}" +
  IGV_LEFT + "{flex-wrap:wrap;justify-content:flex-start;height:auto;min-width:0;max-width:100%}" +
  IGV_LOCUS + "{flex-wrap:wrap;height:auto;min-width:0;max-width:100%}" +
  IGV_LOCUS + " .igv-chromosome-select-widget-container{height:32px}" +
  IGV_SIZE_GROUP + "{min-width:0;max-width:100%}" +
  IGV_SIZE_GROUP + " .igv-search-container{flex:0 1 auto;min-width:0}" +
  IGV_SIZE_GROUP + " .igv-search-container input.igv-search-input{min-width:0}" +
  IGV_SIZE_GROUP + " .igv-search-container .igv-search-icon-container{flex:none}" +
  IGV_SIZE_GROUP + " .igv-windowsize-panel-container{flex:none;white-space:nowrap}";

function styleIgv(host: HTMLElement): void {
  const root = host.shadowRoot;
  if (!root || typeof CSSStyleSheet !== "function") return;
  const sheet = new CSSStyleSheet();
  sheet.replaceSync(IGV_SHADOW_CSS);
  root.adoptedStyleSheets = [...root.adoptedStyleSheets, sheet];
}

/**
 * The browser and the interval list as two tabs. `renderIntervals` draws the
 * list (the viewer's table before H-97) into the pane it is given; it is the
 * fallback when the browser cannot open.
 */
export function renderGenomeBrowser(
  container: HTMLElement,
  text: string,
  parsed: GenomeParse,
  filename: string,
  renderIntervals: (pane: HTMLElement) => void,
): void {
  const plan = genomeBrowserPlan(text, parsed, filename);
  if (!plan) {
    container.appendChild(el("div", "renderer-note genome-browser-note", viewerT("viewer.igv.unavailable")));
    renderIntervals(container);
    return;
  }
  const tabs = el("div", "genome-browser-tabs");
  tabs.setAttribute("role", "tablist");
  const tab = (label: string): HTMLButtonElement => {
    const button = el("button", "genome-browser-tab", label);
    button.setAttribute("type", "button");
    button.setAttribute("role", "tab");
    tabs.appendChild(button);
    return button;
  };
  const browserTab = tab(viewerT("viewer.igv.tab.browser"));
  const listTab = tab(viewerT("viewer.igv.tab.intervals"));
  const browserPane = el("div", "genome-browser-pane");
  const listPane = el("div", "genome-browser-pane");
  browserPane.setAttribute("role", "tabpanel");
  listPane.setAttribute("role", "tabpanel");
  container.appendChild(tabs);
  container.appendChild(browserPane);
  container.appendChild(listPane);
  renderIntervals(listPane);

  let browser: IgvBrowser | null = null;
  const show = (list: boolean): void => {
    browserPane.hidden = list;
    listPane.hidden = !list;
    browserTab.setAttribute("aria-selected", String(!list));
    listTab.setAttribute("aria-selected", String(list));
    browserTab.classList.toggle("active", !list);
    listTab.classList.toggle("active", list);
    // igv sizes itself from its parent; a pane that was hidden needs a redraw.
    if (!list && browser && typeof browser.visibilityChange === "function") void browser.visibilityChange();
  };
  browserTab.onclick = () => show(false);
  listTab.onclick = () => show(true);
  show(false);

  const contigs = plan.contigs.length;
  browserPane.appendChild(
    el(
      "div",
      "renderer-note genome-browser-reference",
      contigs === 1 ? viewerT("viewer.igv.reference.one") : viewerT("viewer.igv.reference", contigs.toLocaleString()),
    ),
  );
  const status = el("div", "renderer-note genome-browser-status", viewerT("viewer.igv.loading"));
  browserPane.appendChild(status);
  const host = el("div", "genome-browser-host");
  browserPane.appendChild(host);

  const fallBack = (): void => {
    if (!container.isConnected) return;
    tabs.remove();
    browserPane.remove();
    listPane.hidden = false;
    container.insertBefore(el("div", "renderer-note genome-browser-note", viewerT("viewer.igv.unavailable")), listPane);
  };
  const signal = previewReadSignal(container);
  loadIgv()
    .then((igv) => {
      if (!container.isConnected || signal?.aborted) return;
      return igv.createBrowser(host, igvConfig(plan, text, filename)).then((created) => {
        if (!container.isConnected || signal?.aborted) {
          igv.removeBrowser(created);
          return;
        }
        browser = created;
        styleIgv(host);
        created.on("trackclick", popupHtml as (...args: unknown[]) => unknown);
        signal?.addEventListener("abort", () => igv.removeBrowser(created), { once: true });
        status.remove();
      });
    })
    .catch(() => fallBack());
}
