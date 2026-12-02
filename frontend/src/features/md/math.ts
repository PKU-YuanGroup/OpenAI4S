/**
 * Lazy TeX typesetting for the `.md-math` elements `renderMd(…, { math: true })`
 * leaves behind (ART-2).
 *
 * KaTeX, its stylesheet and its fonts are one separate chunk, fetched the first
 * time a document actually contains math, so no other surface pays for them.
 * The element holds the escaped TeX source until then, which is also what stays
 * on screen if the chunk cannot load.
 *
 * `trust: false` keeps `\href`, `\url`, `\includegraphics` and the like inert,
 * `maxExpand`/`maxSize` bound macro bombs, and `throwOnError: false` renders a
 * malformed formula as its red source instead of failing the whole document.
 *
 * H-36: `watchMath(document.documentElement)` (bound by `md/index.ts`)
 * typesets math on every surface that inserts rendered Markdown, so the
 * conversation and its previews render formulas the way the file viewer does.
 */

export type KatexApi = {
  render: (tex: string, element: HTMLElement, options: Record<string, unknown>) => void;
};

export const KATEX_OPTIONS: Readonly<Record<string, unknown>> = Object.freeze({
  throwOnError: false,
  trust: false,
  strict: "ignore",
  output: "htmlAndMathml",
  maxSize: 50,
  maxExpand: 1000,
});

let loading: Promise<KatexApi> | null = null;

/** Formulas already rendered (or refused) by some pass; a failed load adds none. */
const attempted = new WeakSet<object>();

/** The KaTeX chunk plus its stylesheet, loaded once; a failed load is retried next time. */
export function loadKatex(): Promise<KatexApi> {
  if (!loading) {
    loading = Promise.all([import("katex"), import("katex/dist/katex.min.css")])
      .then(([mod]) => {
        const api = ((mod as { default?: unknown }).default ?? mod) as KatexApi;
        if (!api || typeof api.render !== "function") throw new Error("KaTeX did not load");
        return api;
      })
      .catch((error: unknown) => {
        loading = null;
        throw error;
      });
  }
  return loading;
}

/**
 * Typeset every not-yet-rendered `.md-math` under `root`. Resolves to how many
 * formulas were rendered; never rejects. A formula KaTeX refuses keeps its
 * source, marked `md-math-raw`.
 */
export async function typesetMath(
  root: ParentNode,
  load: () => Promise<KatexApi> = loadKatex,
): Promise<number> {
  if (!root || typeof root.querySelectorAll !== "function") return 0;
  const nodes = Array.from(root.querySelectorAll<HTMLElement>(".md-math:not(.md-math-done)"));
  if (!nodes.length) return 0;
  let katex: KatexApi;
  try {
    katex = await load();
  } catch {
    nodes.forEach((node) => node.classList.add("md-math-raw"));
    return 0;
  }
  let rendered = 0;
  for (const node of nodes) {
    // The view may have been replaced while the chunk was loading.
    if (node.isConnected === false) continue;
    // H-36: two passes over the same nodes can overlap (the viewer's own call
    // and the page watcher both wait for the chunk). The second must not read
    // the first one's KaTeX output back as TeX, nor retry a refused formula.
    if (attempted.has(node)) continue;
    attempted.add(node);
    const tex = node.textContent || "";
    try {
      katex.render(tex, node, {
        ...KATEX_OPTIONS,
        displayMode: node.getAttribute("data-display") === "1",
      });
      node.classList.add("md-math-done");
      rendered++;
    } catch {
      node.textContent = tex;
      node.classList.add("md-math-raw");
    }
  }
  return rendered;
}

type WatchedNode = {
  nodeType: number;
  isConnected?: boolean;
  parentNode?: unknown;
  classList?: { contains: (name: string) => boolean };
  getElementsByClassName?: (name: string) => { length: number };
};

type MathObserver = { observe: (target: unknown, init: MutationObserverInit) => void; disconnect: () => void };
type MathObserverCtor = new (
  callback: (records: Array<{ addedNodes: ArrayLike<WatchedNode> }>) => void,
) => MathObserver;

/** The element to typeset for one added node, or null when it brings no math. */
function mathRoot(node: WatchedNode): ParentNode | null {
  if (node.nodeType !== 1) return null;
  if (node.classList?.contains("md-math")) {
    return node.classList.contains("md-math-done") ? null : ((node.parentNode as ParentNode | null) ?? null);
  }
  return node.getElementsByClassName && node.getElementsByClassName("md-math").length
    ? (node as unknown as ParentNode)
    : null;
}

/**
 * H-36: typeset math wherever rendered Markdown lands on the page.
 *
 * `renderMd` is a string renderer with a dozen callers (the live stream, the
 * history, step bodies, answer-card previews, the file viewer…), and each
 * puts its HTML into the page in its own way and at its own time. One
 * observer on `root` sees every `.md-math` element when it is inserted and
 * typesets it in the next microtask, so every surface renders math with the
 * file viewer's configuration and none of them needs its own call. It does
 * nothing until math appears (the KaTeX chunk is still loaded on first use),
 * and KaTeX's own output contains no `.md-math`, so it does not feed itself.
 * Returns the disconnect.
 */
export function watchMath(
  root: Node,
  load: () => Promise<KatexApi> = loadKatex,
  Observer: MathObserverCtor | undefined = (globalThis as { MutationObserver?: MathObserverCtor })
    .MutationObserver,
): () => void {
  if (!root || typeof Observer !== "function") return () => undefined;
  const roots = new Set<ParentNode>();
  let queued = false;
  const flush = (): void => {
    queued = false;
    const batch = Array.from(roots);
    roots.clear();
    for (const target of batch) {
      if ((target as { isConnected?: boolean }).isConnected === false) continue;
      void typesetMath(target, load);
    }
  };
  const observer = new Observer((records) => {
    for (const record of records) {
      const added = record.addedNodes;
      for (let i = 0; i < added.length; i++) {
        const node = added[i];
        const target = node ? mathRoot(node) : null;
        if (target) roots.add(target);
      }
    }
    if (roots.size && !queued) {
      queued = true;
      queueMicrotask(flush);
    }
  });
  observer.observe(root, { childList: true, subtree: true });
  // Whatever was rendered before the watcher started.
  void typesetMath(root as unknown as ParentNode, load);
  return () => observer.disconnect();
}
