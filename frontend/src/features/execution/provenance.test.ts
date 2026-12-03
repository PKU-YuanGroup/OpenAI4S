import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { dockArtifact, _envSnapById } from "../../stores/artifacts";
import { cells, lineage, _lineageFor } from "../../stores/notebook";
import { currentId, _openGen } from "../../stores/session";
import { resetStoreFields } from "../../stores/signal-field";
import { setLang } from "../../i18n/runtime";
import { provMode, provSub } from "../../stores/ui";
import { artifactMetadataCacheKey } from "../artifacts/cache";
import { filesT } from "../artifacts/copy";
import type { ArtifactRow } from "../artifacts/types";
import { renderNotebook } from "../notebook/Notebook";
import { fetchRecentMessages } from "../sessions/messages";
import { setExecutionFetch } from "./api";
import { provenanceT } from "./copy";
import { renderProvenanceInto, renderProvReview, showProvenance } from "./provenance";
import { validateEnvironment, validateLineage } from "./validation";

vi.mock("../artifacts/ui", () => ({ addOpenTab: vi.fn(), setActiveTab: vi.fn() }));
vi.mock("../notebook/Notebook", () => ({ renderNotebook: vi.fn(), cellNode: vi.fn() }));
vi.mock("../sessions/messages", () => ({ fetchRecentMessages: vi.fn() }));

class Node {
  children: Node[] = [];
  className = "";
  textContent = "";
  onclick: (() => void) | null = null;
  attributes: Record<string, string> = {};
  parentElement: Node | null = null;
  tagName = "DIV";
  open = false;
  scrollIntoView = vi.fn();
  classList = { add: vi.fn(), remove: vi.fn() };
  set innerHTML(_html: string) { this.children = []; this.textContent = ""; }
  setAttribute(key: string, value: string) { this.attributes[key] = value; }
  getAttribute(key: string) { return this.attributes[key] ?? null; }
  appendChild(child: Node) { child.parentElement = this; this.children.push(child); return child; }
  querySelectorAll() { return this.children; }
}
function walk(node: Node): Node[] { return [node, ...node.children.flatMap(walk)]; }
function text(node: Node): string { return walk(node).map((n) => n.textContent).join(" "); }
function button(node: Node): Node { return walk(node).find((n) => n.className.includes("prov-retry"))!; }
function view(art = dockArtifact.value as ArtifactRow): Node {
  const root = new Node(); renderProvenanceInto(root as unknown as HTMLElement, art); return root;
}
function open(art: ArtifactRow, sub: string): void { dockArtifact.value = art; provMode.value = true; provSub.value = sub; }
function response(value: unknown, status = 200): Response { return new Response(JSON.stringify(value), { status }); }
function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason: unknown) => void;
  const promise = new Promise<T>((yes, no) => { resolve = yes; reject = no; });
  return { promise, resolve, reject };
}
const empty = { interactions: [], dependency_mappings: { inputs: [] } };
const settle = () => new Promise((resolve) => setTimeout(resolve, 0));

let testNavigation = 0;
beforeEach(() => {
  resetStoreFields(); currentId.value = "test-" + ++testNavigation; vi.clearAllMocks();
  vi.stubGlobal("document", { createElement: () => new Node(), getElementById: () => null });
});
afterEach(() => { setExecutionFetch(null); vi.unstubAllGlobals(); });

describe("provenance reads keep failure, absence, and ownership distinct", () => {
  it.each([null, {}, { interactions: [], dependency_mappings: { inputs: [42] } }, "network", 404, 500])("lineage failure %j exposes only a read retry", async (fault) => {
    const urls: string[] = [];
    let retry = false;
    setExecutionFetch(async (url, init) => {
      urls.push(url); expect(init?.method || "GET").toBe("GET");
      if (retry) return response({ ...empty, artifact_id: "a", version_id: "v1" });
      if (fault === "network") throw new Error("offline");
      return response(typeof fault === "number" ? { error: "read failed" } : fault, typeof fault === "number" ? fault : 200);
    });
    open({ id: "a", version_id: "v1" }, "review");
    showProvenance(dockArtifact.value);
    expect(text(view())).not.toContain(provenanceT("noLineage"));
    await settle();
    const failed = view();
    expect(button(failed)).toBeTruthy();
    expect(text(failed)).not.toContain(provenanceT("noLineage"));
    expect(lineage.value).toBeNull();
    retry = true; button(failed).onclick!(); await settle();
    expect(text(view())).toContain(provenanceT("noLineage"));
    expect(text(view())).toContain(provenanceT("noInputs"));
    expect(urls).toEqual(Array(2).fill("/api/v1/artifacts/a/lineage?version=v1"));
  });

  it.each(["success", "failure"])("A → B → A ignores old lineage %s after the newer A", async (old) => {
    const pending = [deferred<Response>(), deferred<Response>(), deferred<Response>()];
    let count = 0; setExecutionFetch(() => pending[count++]!.promise);
    open({ id: "a", version_id: "v1" }, "review"); showProvenance(dockArtifact.value);
    showProvenance({ id: "b", version_id: "v1" });
    showProvenance({ id: "a", version_id: "v1" });
    pending[2]!.resolve(response({ ...empty, artifact_id: "a", version_id: "v1", evidence: "new" })); await settle();
    pending[0]!.resolve(response(old === "success" ? { ...empty, version_id: "v1", evidence: "old" } : { error: "old error" }, old === "success" ? 200 : 500));
    pending[1]!.resolve(response({ ...empty, artifact_id: "b", version_id: "v1" })); await settle();
    expect(lineage.value).toMatchObject({ artifact_id: "a", evidence: "new" });
    expect(_lineageFor.value).toBe("a:v1");
    expect(button(view())).toBeUndefined();
  });

  it("a sidebar-only navigation preserves the retained frame's in-flight read and retry", async () => {
    const pending = deferred<Response>(); let calls = 0;
    setExecutionFetch(async () => ++calls === 1 ? pending.promise : response(empty));
    open({ id: "a" }, "review"); showProvenance(dockArtifact.value);
    _openGen.value++;
    pending.resolve(response({ error: "visible failure" }, 500)); await settle();
    const failed = view(); expect(text(failed)).toContain("visible failure");
    _openGen.value++;
    button(failed).onclick!(); await settle();
    expect(text(view())).toContain(provenanceT("noLineage")); expect(calls).toBe(2);
  });

  it("a recorded delegated Cell keeps its identity in Code without claiming the source was not recorded", () => {
    open({ id: "a" }, "code");
    lineage.value = { ...empty, producer: { kind: "cell", cell_recorded: true, producing_cell_id: "child-cell", frame_id: "child-frame", frame_kind: "delegate" } };
    _lineageFor.value = 'artifact-metadata-latest:["a","unknown"]';
    const root = view();
    expect(text(root)).toContain(provenanceT("codeElsewhere"));
    expect(text(root)).toContain("child-cell"); expect(text(root)).toContain("child-frame");
    expect(text(root)).not.toContain(provenanceT("noCode"));
    expect(walk(root).filter((n) => n.className === "prov-link")).toHaveLength(0);
  });

  it("a late lineage success cannot replace the new visit's error", async () => {
    const old = deferred<Response>(); let count = 0;
    setExecutionFetch(() => count++ === 0 ? old.promise : Promise.resolve(response({ error: "current failure" }, 500)));
    open({ id: "a" }, "review"); showProvenance(dockArtifact.value);
    _openGen.value++; showProvenance({ id: "a" }); await settle();
    old.resolve(response(empty)); await settle();
    expect(text(view())).toContain("current failure"); expect(button(view())).toBeTruthy();
    expect(lineage.value).toBeNull();
  });

  it.each([null, {}, { packages: [null] }, { source: "captured", packages: [], remote: [null] }, { source: "captured", packages: [], remote: {} }, 404, 500])("environment %j is a failed read, not an empty snapshot", async (fault) => {
    let calls = 0;
    setExecutionFetch(async (_url, init) => {
      expect(init?.method || "GET").toBe("GET"); calls++;
      return calls === 1 ? response(typeof fault === "number" ? { error: "failure", code: "environment_snapshot_unavailable" } : fault, typeof fault === "number" ? fault : 200)
        : response({ source: "captured", kind: "r", python_version: null, packages: [], package_count: 0 });
    });
    open({ id: "a", version_id: "v1" }, "environment");
    const root = view(); await settle();
    if (fault === 404) { expect(button(root)).toBeUndefined(); expect(_envSnapById.value["a:v1"]).toBeUndefined(); return; }
    expect(button(root)).toBeTruthy(); expect(_envSnapById.value["a:v1"]).toBeUndefined();
    button(root).onclick!(); await settle();
    expect(button(root)).toBeUndefined();
    expect(_envSnapById.value["a:v1"]).toMatchObject({ kind: "r" });
    expect(text(root)).not.toContain("Python"); expect(calls).toBe(2);
  });

  it("an unavailable historical package count is not reported as a measured zero", async () => {
    setExecutionFetch(async () => response({ source: "captured", kind: null, packages: [], package_count: null }));
    open({ id: "a" }, "environment"); const root = view(); await settle();
    const chips = walk(root).filter((node) => node.className === "env-chip");
    expect(text(chips.find((node) => text(node).includes("Packages"))!)).toContain(filesT("prov.env.packagesUnknown"));
    expect(text(root)).not.toContain("Python");
  });

  it.each(["success", "failure"])("an old environment %s cannot overwrite a newer same-key result or its cache", async (old) => {
    const pending = [deferred<Response>(), deferred<Response>(), deferred<Response>()]; let count = 0;
    setExecutionFetch(() => pending[count++]!.promise);
    open({ id: "a", version_id: "v1" }, "environment"); const oldRoot = view();
    open({ id: "b", version_id: "v1" }, "environment"); view();
    open({ id: "a", version_id: "v1" }, "environment"); const latest = view();
    pending[2]!.resolve(response({ source: "captured", packages: [], environment_name: "new A" })); await settle();
    pending[0]!.resolve(response(old === "success" ? { source: "captured", packages: [], environment_name: "old A" } : { error: "old failure" }, old === "success" ? 200 : 500));
    pending[1]!.resolve(response({ source: "captured", packages: [], environment_name: "B" })); await settle();
    expect(_envSnapById.value["a:v1"]).toMatchObject({ environment_name: "new A" });
    expect(_envSnapById.value["b:v1"]).toBeUndefined();
    expect(text(latest)).toContain("new A"); expect(text(latest)).not.toContain("old");
    expect(text(oldRoot)).not.toContain("old A");
  });

  it("reads messages from the artifact's owner and ignores stale replies", async () => {
    const first = deferred<{ messages: []; complete: boolean }>();
    vi.mocked(fetchRecentMessages).mockReturnValueOnce(first.promise).mockResolvedValueOnce({ messages: [] });
    currentId.value = "current-A";
    open({ id: "a", root_frame_id: "owner-B" }, "messages"); const firstView = view();
    expect(fetchRecentMessages).toHaveBeenCalledWith("owner-B", 500);
    open({ id: "b", root_frame_id: "owner-C" }, "messages"); const latest = view(); await settle();
    first.reject(new Error("stale B failure")); await settle();
    expect(button(firstView)).toBeUndefined(); expect(text(latest)).not.toContain("stale B failure");
    expect(fetchRecentMessages).toHaveBeenLastCalledWith("owner-C", 500);
    // H-96: the exec tab reads that owner's log, read-only (provenance.h96.test.ts).
    const logs: string[] = [];
    setExecutionFetch(async (url) => { logs.push(url); return response({ entries: [], kernels: [] }); });
    provSub.value = "exec";
    const exec = view(); await settle();
    expect(logs).toEqual(["/api/v1/frames/owner-C/execution-log"]);
    expect(text(exec)).toContain(provenanceT("execSource"));
  });
});

describe("record validation keeps legitimate historical evidence", () => {
  it("accepts save-only, nullable producer, unknown historic kinds and extension fields", () => {
    const value = { ...empty, interactions: [{ kind: "save", at: null }], producer: { kind: "non_cell", producing_cell_id: null, cell_recorded: false }, extra: { retained: true } };
    expect(validateLineage(value, { id: "a" })).toBe(value);
    expect(validateLineage({ ...empty, interactions: [{ kind: "historic-extension" }] }, { id: "a" }).interactions).toHaveLength(1);
  });
  it("accepts missing runtime fields, null remote environments, and both package formats without guessing Python", () => {
    const value = { source: "captured", packages: [], kind: null, package_count: null, implementation: null, generation_id: null, remote: [
      { host: "lab", service: "fold", engine: null, env: null },
      { host: "lab", service: "fold", env: { packages: ["torch==2.4.0"] } },
      { host: "lab", service: "fold", env: { packages: { torch: "2.4.0" } } },
    ] };
    expect(validateEnvironment(value)).toBe(value);
  });
  it.each([undefined, null, "bogus"])("rejects unverified environment source %j", (source) => {
    expect(() => validateEnvironment({ source, packages: [] })).toThrow();
  });
  it("never accepts a live daemon environment for an exact artifact version", () => {
    expect(() => validateEnvironment({ source: "live", packages: [] }, { id: "a", version_id: "v1", _exactVersion: true })).toThrow();
    expect(validateEnvironment({ source: "live", packages: [] }, { id: "a" }).source).toBe("live");
  });
  it.each([{ ...empty, producer: {} }, { ...empty, capture_observations: [{}] }, { ...empty, artifact_id: "other" }])("rejects malformed or wrong-owner evidence %j", (value) => {
    expect(() => validateLineage(value, { id: "a" })).toThrow();
  });
});

describe("the Review card lists only bound versions as inputs (P0-3)", () => {
  const a = { id: "a", root_frame_id: "f" };
  function rows(root: Node): Record<string, string[]> {
    const out: Record<string, string[]> = {};
    for (const row of walk(root).filter((n) => n.className === "prov-row")) {
      const label = row.children.find((n) => n.className === "prov-lbl")?.textContent || "";
      out[label] = walk(row).filter((n) => n.className === "prov-pill").map((n) => n.textContent);
    }
    return out;
  }
  function review(cell: Record<string, unknown>): Node {
    const root = new Node();
    renderProvReview(root as unknown as HTMLElement, a, { ...empty, interactions: [{ kind: "cell", cell_index: 2, ...cell }] });
    return root;
  }

  it("shows read versions and observed-but-unlinked reads as separate rows", () => {
    const root = review({
      files_read: ["a.csv", "notes.csv"],
      read_versions: [{ version_id: "v-a1", filename: "a.csv" }],
      unlinked_reads: ["notes.csv"],
    });
    const shown = rows(root);
    expect(shown[provenanceT("readVersions")]).toEqual(["a.csv · v-a1"]);
    expect(shown[provenanceT("unlinkedReads")]).toEqual(["notes.csv"]);
    expect(shown[provenanceT("inputs")]).toBeUndefined();
    expect(text(root)).toContain(provenanceT("unlinkedNote"));
    expect(text(root)).not.toContain(provenanceT("noInputs"));
  });

  it("an all-bound Cell has no unlinked row or note", () => {
    const root = review({
      files_read: ["a.csv"],
      read_versions: [{ version_id: "v-a1", filename: "a.csv" }],
      unlinked_reads: [],
    });
    expect(rows(root)[provenanceT("unlinkedReads")]).toBeUndefined();
    expect(text(root)).not.toContain(provenanceT("unlinkedNote"));
  });

  it("a record from an older daemon keeps the merged inputs row", () => {
    const shown = rows(review({ files_read: ["in.csv"] }));
    expect(shown[provenanceT("inputs")]).toEqual(["in.csv"]);
    expect(shown[provenanceT("readVersions")]).toBeUndefined();
    expect(shown[provenanceT("unlinkedReads")]).toBeUndefined();
  });

  it("a Cell that read nothing still says no inputs were recorded", () => {
    expect(text(review({ files_read: [], read_versions: [], unlinked_reads: [] }))).toContain(provenanceT("noInputs"));
  });

  it("validation accepts the split and rejects malformed rows", () => {
    const cell = { kind: "cell", files_read: ["a.csv"], read_versions: [{ version_id: "v-a1", filename: null }], unlinked_reads: [] };
    expect(validateLineage({ ...empty, interactions: [cell] }, { id: "a" }).interactions).toHaveLength(1);
    for (const bad of [
      { ...cell, read_versions: [{ filename: "a.csv" }] },
      { ...cell, read_versions: [{ version_id: "v", filename: 7 }] },
      { ...cell, read_versions: "v-a1" },
      { ...cell, unlinked_reads: [1] },
    ]) expect(() => validateLineage({ ...empty, interactions: [bad] }, { id: "a" })).toThrow();
  });
});

describe("recorded Cell links preserve identity", () => {
  const a = { id: "a", root_frame_id: "f" };
  const producer = { kind: "cell", producing_cell_id: "c-real", frame_id: "f", frame_kind: "session", cell_recorded: true };
  function review(p = producer): Node {
    const root = new Node(); renderProvReview(root as unknown as HTMLElement, a, { ...empty, producer: p, interactions: [{ kind: "cell", cell_index: 1, kernel_id: "r" }] }); return root;
  }
  function links(root: Node) { return walk(root).filter((n) => n.className === "prov-link"); }
  it("requires the owning session and an actual recorded identity; click rechecks navigation", () => {
    currentId.value = "other"; cells.value = [{ producing_cell_id: "c-real", cell_index: 1 }]; expect(links(review())).toHaveLength(0);
    currentId.value = "f"; cells.value = [{ producing_cell_id: "wrong", cell_index: 1 }]; expect(links(review())).toHaveLength(0);
    cells.value = [{ producing_cell_id: "c-real", cell_index: 1 }]; const root = review(); expect(links(root)).toHaveLength(1);
    expect(links(review({ ...producer, frame_kind: "delegate" }))).toHaveLength(0);
    currentId.value = "other"; links(root)[0]!.onclick!(); expect(renderNotebook).not.toHaveBeenCalled();
  });
  it("scrolls only to the producing identity, including a folded revision", () => {
    currentId.value = "f"; cells.value = [{ producing_cell_id: "new", _revisions: [{ producing_cell_id: "c-real", cell_index: 1, kernel_id: "r" }] }];
    const notebook = new Node(); const wrong = new Node(); wrong.setAttribute("data-producing-cell", "wrong");
    const selected = new Node(); selected.setAttribute("data-producing-cell", "c-real");
    const details = new Node(); details.tagName = "DETAILS"; details.appendChild(selected); details.parentElement = notebook;
    notebook.querySelectorAll = () => [wrong, selected];
    vi.stubGlobal("document", { createElement: () => new Node(), getElementById: () => notebook });
    vi.useFakeTimers();
    let frame!: () => void; vi.stubGlobal("requestAnimationFrame", (callback: () => void) => { frame = callback; });
    try { links(review())[0]!.onclick!(); frame(); expect(selected.scrollIntoView).toHaveBeenCalledOnce(); expect(wrong.scrollIntoView).not.toHaveBeenCalled(); expect(details.open).toBe(true); }
    finally { vi.runOnlyPendingTimers(); vi.useRealTimers(); }
  });
});

describe("a downloaded file's provenance (SCI-10)", () => {
  const a = { id: "a", root_frame_id: "f" };
  const download = {
    tool: "web_download",
    url: "https://files.rcsb.org/download/1CRN.pdb",
    downloaded_at: "2026-11-19T08:00:00Z",
    size_bytes: 47061,
    sha256: "ab".repeat(32),
    approval: { how: "approved", scope: "conversation", target: "files.rcsb.org" },
  };
  const lin = {
    ...empty,
    interactions: [{ kind: "save", at: "2026-11-19T08:00:01Z" }],
    producer: { kind: "non_cell", frame_id: "f", frame_kind: "turn" },
    download,
  };

  it("Review names the source URL, size, digest and approval instead of a non-Cell action", () => {
    const root = new Node();
    renderProvReview(root as unknown as HTMLElement, a, lin);
    const shown = text(root);
    expect(shown).toContain(provenanceT("downloadTitle"));
    expect(shown).toContain(download.url);
    expect(shown).toContain(download.sha256);
    expect(shown).toContain("47,061 B");
    expect(shown).toContain(provenanceT("approvalConversation", "files.rcsb.org"));
    expect(shown).not.toContain("non-Cell");
    expect(shown).not.toContain(provenanceT("noInputs"));
    const link = walk(root).find((n) => n.className.includes("prov-url")) as unknown as { href?: string; rel?: string };
    expect(link?.href).toBe(download.url);
    expect(link?.rel).toBe("noopener noreferrer");
  });

  it("Code says it was saved by the download tool, not that code is missing", () => {
    const art = { id: "a", root_frame_id: "f" };
    lineage.value = lin; _lineageFor.value = artifactMetadataCacheKey(art);
    open(art, "code");
    const root = view();
    expect(text(root)).toContain(provenanceT("downloadTitle"));
    expect(text(root)).not.toContain(provenanceT("noCode"));
  });

  it("a download nobody was asked about says so", () => {
    const root = new Node();
    renderProvReview(root as unknown as HTMLElement, a, { ...lin, download: { ...download, approval: { how: "no_prompt" } } });
    expect(text(root)).toContain(provenanceT("approvalNoPrompt"));
  });

  it("a non-http URL is shown as text, never as a link", () => {
    const root = new Node();
    renderProvReview(root as unknown as HTMLElement, a, { ...lin, download: { ...download, url: "javascript:alert(1)" } });
    expect(walk(root).some((n) => n.className.includes("prov-url"))).toBe(false);
    expect(text(root)).toContain("javascript:alert(1)");
  });
});

describe("the drawer's tabs speak the UI language (I18N-1)", () => {
  afterEach(async () => { await setLang("en"); });
  it("labels every tab in Chinese, and names the origin tab for what it shows", async () => {
    const tabs = () => walk(view({ id: "a" })).filter((n) => /^prov-subtab( |$)/.test(n.className)).map((n) => n.textContent);
    // A language switch repaints the page's static labels too.
    vi.stubGlobal("document", {
      createElement: () => new Node(), getElementById: () => null, querySelectorAll: () => [],
      documentElement: { lang: "", setAttribute: () => {} },
    });
    open({ id: "a" }, "environment");
    await setLang("zh");
    // G-109 added the Review tab after Origin.
    expect(tabs()).toEqual(["代码", "执行日志", "消息", "环境", "来源", "审阅"]);
    await setLang("en");
    expect(tabs()).toEqual(["Code", "Execution Log", "Messages", "Environment", "Origin", "Review"]);
  });
});

describe("a file a background job wrote names the job, not a Cell (R1-UIA-10)", () => {
  // A language switch repaints the page's static labels too.
  beforeEach(() => {
    vi.stubGlobal("document", {
      createElement: () => new Node(), getElementById: () => null, querySelectorAll: () => [],
      documentElement: { lang: "", setAttribute: () => {} },
    });
  });
  afterEach(async () => { await setLang("en"); });
  const producer = { kind: "cell", producing_cell_id: "exec-58de10b3906b", frame_id: "f", frame_kind: "turn", cell_recorded: true };
  function heads(interaction: Record<string, unknown>, p: Record<string, unknown> = producer): string[] {
    const root = new Node();
    renderProvReview(root as unknown as HTMLElement, { id: "a", root_frame_id: "f" }, { ...empty, producer: p, interactions: [{ kind: "cell", cell_index: 2, ...interaction }] });
    return walk(root).filter((n) => n.className === "prov-h").map((n) => n.textContent);
  }
  it("says which job produced it and how the job ended, in the UI language", async () => {
    await setLang("en");
    expect(heads({ kernel_id: "python — background", exit_status: "ok" })[0]).toBe("produced by background job exec-58de10b3906b · completed");
    expect(heads({ kernel_id: "python — background", exit_status: "error" })[0]).toBe("produced by background job exec-58de10b3906b · failed");
    await setLang("zh");
    expect(heads({ kernel_id: "python — background", exit_status: "ok" })[0]).toBe("由后台任务 exec-58de10b3906b 生成 · 已完成");
  });
  it("labels the files the producer wrote in the UI language (R1-UIA-11)", async () => {
    const label = () => {
      const root = new Node();
      renderProvReview(root as unknown as HTMLElement, { id: "a", root_frame_id: "f" }, { ...empty, producer, interactions: [{ kind: "cell", cell_index: 2, files_written: ["bg_out.csv"] }] });
      const row = walk(root).find((n) => n.className === "prov-row");
      return row?.children.find((n) => n.className === "prov-lbl")?.textContent;
    };
    await setLang("zh");
    expect(label()).toBe("写入");
    await setLang("en");
    expect(label()).toBe("wrote");
  });
  it("an ordinary Cell, even in an env named background, still reads as its Cell", async () => {
    await setLang("en");
    const cellProducer = { ...producer, producing_cell_id: "c-1" };
    expect(heads({ kernel_id: "python — background" }, cellProducer)[0]).toBe("produced by cell 2");
    expect(heads({ kernel_id: "python" }, cellProducer)[0]).toBe("produced by cell 2");
  });
});

// R1-UIA-17: R2-8 binds a sub-agent's file to the Cell that delegated it. The
// lineage the lane daemon returned for SCN-DELEG's kid_out.csv: the parent's
// delegating Cell, and a producer in the child frame.
describe("a file a sub-agent wrote reads as the sub-agent's (R1-UIA-17)", () => {
  beforeEach(() => {
    vi.stubGlobal("document", {
      createElement: () => new Node(), getElementById: () => null, querySelectorAll: () => [],
      documentElement: { lang: "", setAttribute: () => {} },
    });
  });
  afterEach(async () => { await setLang("en"); });
  const lineage = (frameKind: string) => ({
    ...empty,
    producer: { kind: "cell", frame_id: "f-d0e464639169", frame_kind: frameKind, producing_cell_id: "c-75ddfe73770f", cell_recorded: true },
    interactions: [{ kind: "cell", cell_index: 1, kernel_id: "python", language: "python", exit_status: "ok", files_written: ["kid_out.csv", "sim.py"] }],
  });
  function texts(frameKind: string): { head: string; meta: string[] } {
    const root = new Node();
    renderProvReview(root as unknown as HTMLElement, { id: "a-ed7efeea3959", root_frame_id: "f-ee1f38a4ba31" }, lineage(frameKind));
    const nodes = walk(root);
    return {
      head: nodes.find((n) => n.className === "prov-h")!.textContent,
      meta: nodes.filter((n) => n.className === "prov-meta").map((n) => n.textContent),
    };
  }
  it("says a sub-agent wrote it and names that sub-agent's record, in the UI language", async () => {
    await setLang("en");
    let seen = texts("delegate");
    expect(seen.head).toBe("Written by a sub-agent (cell 1 delegated the work)");
    expect(seen.meta).toContain("Sub-agent record: f-d0e464639169");
    expect(seen.meta.join(" ")).not.toContain("delegate frame");
    await setLang("zh");
    seen = texts("delegate");
    expect(seen.head).toBe("由子智能体写出（单元 1 委派了这项工作）");
    expect(seen.meta).toContain("子智能体记录：f-d0e464639169");
  });
  it("a file the session's own Cell wrote still reads as that Cell's", async () => {
    await setLang("en");
    expect(texts("turn").head).toBe("produced by cell 1");
  });
});

// R1-UIA-19: the Origin card printed "python · ok · python — background" and
// "turn frame · f-803c05384250" on a zh page (SCN-BGFILE's bg_out.csv).
describe("the Origin card's runtime and record lines are worded (R1-UIA-19)", () => {
  beforeEach(() => {
    vi.stubGlobal("document", {
      createElement: () => new Node(), getElementById: () => null, querySelectorAll: () => [],
      documentElement: { lang: "", setAttribute: () => {} },
    });
  });
  afterEach(async () => { await setLang("en"); });
  function metas(interaction: Record<string, unknown>, producer: Record<string, unknown>, captures: unknown[] = []): string[] {
    const root = new Node();
    renderProvReview(root as unknown as HTMLElement, { id: "a", root_frame_id: "f-803c05384250" }, {
      ...empty,
      producer,
      captures,
      interactions: [{ kind: "cell", cell_index: 2, language: "python", exit_status: "ok", ...interaction }],
    } as never);
    return walk(root).filter((n) => n.className === "prov-meta").map((n) => n.textContent);
  }
  const job = { kind: "cell", frame_id: "f-803c05384250", frame_kind: "turn", producing_cell_id: "exec-58de10b3906b", cell_recorded: true };
  const cell = { ...job, producing_cell_id: "c-1" };

  it("a background job's file: the runtime and outcome in the UI language, the session's record", async () => {
    await setLang("zh");
    const lines = metas({ kernel_id: "python — background" }, job);
    expect(lines).toContain("Python · 完成");
    expect(lines).toContain("会话记录：f-803c05384250");
    expect(lines.join(" ")).not.toMatch(/background|turn frame| ok /);
    await setLang("en");
    expect(metas({ kernel_id: "python — background" }, job)).toContain("Session record: f-803c05384250");
  });

  it("a Cell's kernel is named only when it is not just the language", async () => {
    await setLang("en");
    expect(metas({ kernel_id: "python" }, cell)).toContain("Python · ok");
    expect(metas({ kernel_id: "python — struct", exit_status: "error" }, cell)).toContain("Python · error · Python — struct");
    await setLang("zh");
    expect(metas({ kernel_id: "python", exit_status: "interrupted" }, cell)).toContain("Python · 已中断");
  });

  it("a frame kind it has no words for keeps the kind and id", async () => {
    await setLang("en");
    expect(metas({ kernel_id: "python" }, { ...cell, frame_kind: "review" })).toContain("review frame · f-803c05384250");
  });
});
