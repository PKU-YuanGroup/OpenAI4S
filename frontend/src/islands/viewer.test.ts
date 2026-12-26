import { describe, expect, it, vi } from "vitest";
import { isTextEditable, paintAnswerNote, renderViewer, retrievalSourcePanel, showVersions } from "./viewer";
import { answerVersionNote } from "../features/artifacts/state";
import { hint } from "../features/sessions/chrome";
import { translate } from "../features/artifacts/api";
import { filesT } from "../features/artifacts/copy";
import { stubDocument, stubRoot, type StubNode } from "../features/artifacts/viewer-dom-stub";
import { LANG, setLang } from "../i18n/runtime";
import { copyFailedText } from "../features/chrome/clipboard";
import { sessionBusyText } from "../features/chrome/session-busy";
import { _artBust, dockArtifact } from "../stores/artifacts";
import { resetStoreFields } from "../stores/signal-field";
const menu = vi.hoisted(() => ({ open: vi.fn() }));
vi.mock("../features/sessions/chrome", () => ({ openMenu: (...args: unknown[]) => menu.open(...args), hint: vi.fn() }));
vi.mock("../features/artifacts/renderers", () => ({ renderArtifactBody: vi.fn(), setVersionHistoryOpener: vi.fn() }));
vi.mock("../features/execution/provenance", () => ({ renderProvenanceInto: vi.fn(), decorateViewerWithProvenance: vi.fn() }));
vi.mock("../features/autocomplete/editor", () => ({ edacTeardown: vi.fn(), bindEditorAutocomplete: vi.fn() }));
vi.mock("./mol", () => ({ molTeardown: vi.fn() }));
vi.mock("../features/chrome/modal", () => ({ openModalEl: vi.fn() }));
// M-45: the rename prompt and the delete confirmation are the workbench's own dialog.
vi.mock("../features/chrome/dialog", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../features/chrome/dialog")>()),
  askConfirm: async () => true,
  askText: async () => "renamed.txt",
}));

describe("isTextEditable (app.js:9458-9461)", () => {
  it("rejects images, structures, and PDFs", () => {
    expect(isTextEditable({ id: "1", filename: "plot.png" })).toBe(false);
    expect(isTextEditable({ id: "1", filename: "struct.pdb" })).toBe(false);
    expect(isTextEditable({ id: "1", filename: "paper.pdf" })).toBe(false);
    expect(isTextEditable({ id: "1", filename: "x.mol" })).toBe(false);
    expect(isTextEditable({ id: "1", content_type: "image/png", filename: "x" })).toBe(false);
  });

  it("accepts text-like extensions and content types", () => {
    expect(isTextEditable({ id: "1", filename: "notes.md" })).toBe(true);
    expect(isTextEditable({ id: "1", filename: "table.csv" })).toBe(true);
    expect(isTextEditable({ id: "1", filename: "run.py" })).toBe(true);
    expect(isTextEditable({ id: "1", filename: "blob", content_type: "text/plain" })).toBe(true);
    expect(isTextEditable({ id: "1", filename: "blob", content_type: "application/json" })).toBe(true);
  });

  it("never offers a text editor over a gzip stream or a workbook (ART-11)", () => {
    // `…openxmlformats…` contains "xml"; a stale `.csv.gz` row still says text/csv.
    expect(
      isTextEditable({
        id: "1",
        filename: "cohort.xlsx",
        content_type: "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
      }),
    ).toBe(false);
    expect(isTextEditable({ id: "1", filename: "counts.csv.gz", content_type: "text/csv" })).toBe(false);
    expect(isTextEditable({ id: "1", filename: "data.csv", content_type: "application/gzip" })).toBe(false);
  });
});


it.each([true, false])("the Viewer copy link is one absolute URL that respects exact=%s (ART-12)", async (exact) => {
  class Node {
    children: Node[] = [];
    innerHTML = ""; textContent = ""; className = ""; title = "";
    onclick?: () => void;
    appendChild(child: Node) { this.children.push(child); return child; }
    append(...children: Node[]) { this.children.push(...children); }
    dataset: Record<string, string> = {};
    setAttribute() {}
  }
  resetStoreFields(); menu.open.mockReset();
  const root = new Node();
  const writeText = vi.fn();
  vi.stubGlobal("document", { getElementById: () => root, createElement: () => new Node() });
  vi.stubGlobal("navigator", { clipboard: { writeText } });
  vi.stubGlobal("location", { origin: "http://localhost", pathname: "/", search: "" });
  try {
    dockArtifact.value = { id: "a", filename: "plot.png", version_id: "v1", _exactVersion: exact };
    renderViewer();
    const walk = (node: Node): Node[] => [node, ...node.children.flatMap(walk)];
    // The menu no longer carries a second copy of the header's button.
    walk(root).find((node) => node.innerHTML.includes('cx="12" cy="5"'))?.onclick?.();
    expect(menu.open).toHaveBeenCalledTimes(1);
    const items = menu.open.mock.calls[0]?.[1] as { icon?: string; onClick?: () => void }[];
    expect(items.some((item) => item.icon === "link")).toBe(false);
    walk(root).find((node) => node.textContent === filesT("files.deeplink.copy"))?.onclick?.();
    await vi.waitFor(() => expect(writeText).toHaveBeenCalledTimes(1));
    const copied = String(writeText.mock.calls[0]?.[0]);
    expect(copied.startsWith("http://localhost/?")).toBe(true);
    expect(copied).toContain("artifact=a");
    if (exact) expect(copied).toContain("version_id=v1");
    else expect(copied).not.toContain("version_id=");
  } finally { vi.unstubAllGlobals(); resetStoreFields(); }
});


describe("Viewer Copy link (AUDIT A17, A19)", () => {
  class Node {
    children: Node[] = [];
    innerHTML = ""; textContent = ""; className = ""; title = "";
    onclick?: () => void;
    appendChild(child: Node) { this.children.push(child); return child; }
    append(...children: Node[]) { this.children.push(...children); }
    dataset: Record<string, string> = {};
    setAttribute() {}
  }
  const walk = (node: Node): Node[] => [node, ...node.children.flatMap(walk)];

  function mountExactViewer(clipboard: unknown): { root: Node; button: Node | undefined } {
    resetStoreFields(); vi.mocked(hint).mockClear();
    const root = new Node();
    // No `body`: the selection-copy fallback has nothing to select into.
    vi.stubGlobal("document", { getElementById: () => root, createElement: () => new Node() });
    vi.stubGlobal("navigator", { clipboard });
    vi.stubGlobal("location", { pathname: "/", search: "" });
    dockArtifact.value = { id: "a", filename: "plot.png", version_id: "v1", _exactVersion: true };
    renderViewer();
    return { root, button: walk(root).find((node) => node.textContent === filesT("files.deeplink.copy")) };
  }

  it("writes through the clipboard object and says Copied only once the write lands", async () => {
    const clipboard = {
      written: "",
      async writeText(this: { written: string }, text: string) {
        // A detached call has no receiver: browsers throw Illegal invocation.
        if (this !== clipboard) throw new TypeError("Illegal invocation");
        this.written = text;
      },
    };
    try {
      const { button } = mountExactViewer(clipboard);
      button?.onclick?.();
      await vi.waitFor(() => expect(button?.textContent).toBe(filesT("files.deeplink.copied")));
      expect(clipboard.written).toBe("/?artifact=a&version_id=v1");
      expect(hint).not.toHaveBeenCalled();
    } finally { vi.unstubAllGlobals(); resetStoreFields(); }
  });

  it("shows the link to copy by hand when the write is refused", async () => {
    try {
      const { button } = mountExactViewer({ writeText: () => Promise.reject(new Error("denied")) });
      button?.onclick?.();
      await vi.waitFor(() => expect(hint).toHaveBeenCalled());
      expect(hint).toHaveBeenCalledWith(copyFailedText() + " /?artifact=a&version_id=v1", true);
      expect(button?.textContent).toBe(filesT("files.deeplink.copy"));
    } finally { vi.unstubAllGlobals(); resetStoreFields(); }
  });

  it.each([
    ["refused", { writeText: () => Promise.reject(new Error("denied")) }],
    ["insecure context", undefined],
  ])("the button shows the link instead of Copied when the clipboard is %s", async (_label, clipboard) => {
    try {
      const { button } = mountExactViewer(clipboard);
      button?.onclick?.();
      await vi.waitFor(() => expect(hint).toHaveBeenCalled());
      expect(hint).toHaveBeenCalledWith(copyFailedText() + " /?artifact=a&version_id=v1", true);
      expect(button?.textContent).toBe(filesT("files.deeplink.copy"));
    } finally { vi.unstubAllGlobals(); resetStoreFields(); }
  });
});


it.each([true, false])("Edit is offered only on the latest tab (exact=%s)", (exact) => {
  class Node {
    children: Node[] = [];
    innerHTML = ""; textContent = ""; className = ""; title = "";
    onclick?: () => void;
    appendChild(child: Node) { this.children.push(child); return child; }
    append(...children: Node[]) { this.children.push(...children); }
    dataset: Record<string, string> = {};
    setAttribute() {}
  }
  resetStoreFields(); menu.open.mockReset();
  const root = new Node();
  vi.stubGlobal("document", { getElementById: () => root, createElement: () => new Node() });
  try {
    dockArtifact.value = { id: "a", filename: "notes.txt", content_type: "text/plain", version_id: "v1", _exactVersion: exact };
    renderViewer();
    const walk = (node: Node): Node[] => [node, ...node.children.flatMap(walk)];
    const editButtons = walk(root).filter((node) => node.className === "icon-ghost" && node.title === translate("common.edit"));
    expect(editButtons).toHaveLength(exact ? 0 : 1);
    walk(root).find((node) => node.innerHTML.includes('cx="12" cy="5"'))?.onclick?.();
    const items = menu.open.mock.calls[0]?.[1] as { label?: string; onClick?: () => void }[];
    vi.mocked(hint).mockClear();
    items.find((item) => item.label === translate("common.edit"))?.onClick?.();
    if (exact) expect(hint).toHaveBeenCalledWith(filesT("artifact.editPinned"));
    else expect(hint).not.toHaveBeenCalled();
  } finally { vi.unstubAllGlobals(); resetStoreFields(); }
});

import { setArtifactsFetch } from "../features/artifacts/api";
import type { ArtifactRow } from "../features/artifacts/types";

class MetadataNode {
  children: MetadataNode[] = [];
  innerHTML = ""; textContent = ""; className = ""; title = "";
  href = ""; download = ""; dataset: Record<string, string> = {};
  onclick?: () => void;
  appendChild(child: MetadataNode) { this.children.push(child); return child; }
  append(...children: MetadataNode[]) { this.children.push(...children); }
  setAttribute() {}
  click() {}
}

/** Render a version's source panel with the inert DOM stub and flatten it. */
function sourcePanelNodes(src: Record<string, unknown>): MetadataNode[] {
  vi.stubGlobal("document", { createElement: () => new MetadataNode() });
  try {
    const walk = (node: MetadataNode): MetadataNode[] => [node, ...node.children.flatMap(walk)];
    return walk(retrievalSourcePanel(src) as unknown as MetadataNode);
  } finally { vi.unstubAllGlobals(); }
}

it.each(["en", "zh"] as const)("shows dataset identities, unknowns and recorded hashes in %s", async (locale) => {
  const previousLanguage = LANG;
  await setLang(locale);
  try {
    const nodes = sourcePanelNodes({
      database: "zenodo", response_sha256: "metadata-response-hash",
      dataset: {
        record_doi: "10.5281/zenodo.123", concept_doi: "10.5281/zenodo.122",
        file_key: " spectrum.csv ", declared_license: null, record_url: "https://zenodo.org/records/123",
        declared_size_bytes: 0, local_sha256: "actual-file-hash", file_verification: "not_downloaded",
        title: '<img src=x onerror="bad()">',
      },
    });
    const values = nodes.map((node) => node.textContent);
    expect(values).toContain("10.5281/zenodo.123");
    expect(values).toContain("10.5281/zenodo.122");
    expect(values).toContain('" spectrum.csv "');
    expect(values).toContain("0");
    expect(values).toContain(locale === "en" ? "Not reported" : "未提供");
    expect(values).toContain(locale === "en" ? "Record DOI" : "记录 DOI");
    expect(values).toContain(filesT("versions.datasetNotDownloaded"));
    expect(values).toContain("actual-file-hash");
    expect(values).toContain("metadata-response-hash");
    expect(values).toContain('<img src=x onerror="bad()">');
    expect(nodes.every((node) => node.innerHTML === "")).toBe(true);
    expect(nodes.find((node) => node.href === "https://zenodo.org/records/123")).toBeDefined();
  } finally { await setLang(previousLanguage); }
});

it.each(["javascript:alert(1)", "https://user:password@example.org/record"])("keeps unsafe source URL %s as text", (url) => {
  const nodes = sourcePanelNodes({ dataset: { record_url: url } });
  expect(nodes.some((node) => !!node.href)).toBe(false);
  expect(nodes.map((node) => node.textContent)).toContain(url);
});

it("does not link to a truncated record URL or infer a successful download", () => {
  const nodes = sourcePanelNodes({ dataset: {
    record_url: "https://zenodo.org/records/12", truncated_fields: ["record_url"],
    file_verification: null, local_sha256: null,
  } });
  expect(nodes.some((node) => !!node.href)).toBe(false);
  expect(nodes.map((node) => node.textContent)).toContain(filesT("versions.datasetUnknown"));
  expect(nodes.map((node) => node.textContent)).not.toContain(filesT("versions.datasetChecksMatched"));
});

it("shows a withheld response digest as hidden instead of the marker text", () => {
  const digest = "a".repeat(64);
  const hidden = sourcePanelNodes({ database: "uniprot", response_sha256: "<redacted:credential>" });
  const hiddenValues = hidden.map((node) => node.textContent);
  expect(hiddenValues).toContain(filesT("science.responseHidden"));
  expect(hiddenValues).toContain(filesT("science.responseHiddenNote"));
  expect(hiddenValues.some((value) => value.includes("<redacted"))).toBe(false);

  const marked = sourcePanelNodes({ database: "uniprot", hidden_fields: ["response_sha256"] });
  expect(marked.map((node) => node.textContent)).toContain(filesT("science.responseHidden"));

  // A published digest is still shown verbatim.
  const shown = sourcePanelNodes({ database: "uniprot", response_sha256: digest });
  expect(shown.map((node) => node.textContent)).toContain(digest);
});

it("names conflicting source fields and normalized legacy aliases", () => {
  const values = sourcePanelNodes({
    database: "uniprot",
    response_sha256: "a".repeat(64),
    conflict_fields: ["request_url"],
    normalized_fields: ["endpoint"],
  }).map((node) => node.textContent);
  expect(values).toContain(filesT("science.conflictNote", "request_url"));
  expect(values).toContain(filesT("science.aliasNote", "endpoint"));
});

it("reads the S1 projection keys for hidden digests, aliases and conflicts", () => {
  const hidden = sourcePanelNodes({
    database: "uniprot",
    response_sha256: "<redacted:credential>",
    response_sha256_state: "hidden",
  }).map((node) => node.textContent);
  expect(hidden).toContain(filesT("science.responseHidden"));
  expect(hidden.some((value) => value.includes("<redacted"))).toBe(false);

  const shown = sourcePanelNodes({
    database: "uniprot",
    response_sha256: "a".repeat(64),
    response_sha256_state: "shown",
    legacy_normalized: ["request_url"],
    alias_conflicts: ["request_url"],
  }).map((node) => node.textContent);
  expect(shown).toContain("a".repeat(64));
  expect(shown).toContain(filesT("science.aliasNote", "request_url"));
  expect(shown).toContain(filesT("science.conflictNote", "request_url"));

  // The pre-S1 spelling is still understood by an upgraded client.
  const legacy = sourcePanelNodes({
    database: "uniprot",
    response_sha256: "a".repeat(64),
    source_conflicts: ["request_url"],
  }).map((node) => node.textContent);
  expect(legacy).toContain(filesT("science.conflictNote", "request_url"));
});

it.each(["en", "zh"] as const)(
  "labels the retrieval response digest and names a conflict, in %s",
  async (locale) => {
    const previousLanguage = LANG;
    await setLang(locale);
    try {
      const values = sourcePanelNodes({
        kind: "science_search",
        database: "clinvar",
        request_url: "https://eutils.ncbi.nlm.nih.gov/example",
        response_sha256: "a".repeat(64),
        alias_conflicts: ["request_url"],
      }).map((node) => node.textContent);
      // The label says which digest this is: the recorded retrieval response,
      // separate from the Artifact file's own checksum.
      expect(values).toContain(filesT("science.field.responseSha256"));
      expect(filesT("science.field.responseSha256")).not.toBe(
        filesT("versions.datasetRecordedHash"),
      );
      if (locale === "zh") {
        expect(values).toContain("检索响应摘要（来源记录）");
        expect(values).toContain("来源字段冲突，已显示规范字段（request_url）。");
      } else {
        expect(values).toContain("Retrieval response digest (source record)");
        expect(values).toContain(
          "Source fields conflict; the canonical fields are shown (request_url).",
        );
      }
    } finally {
      await setLang(previousLanguage);
    }
  },
);

it("shows a hidden response digest as the explicit 已隐藏 state, not a verified value", () => {
  const values = sourcePanelNodes({
    kind: "science_search",
    database: "clinvar",
    response_sha256: "<redacted:credential>",
    response_sha256_state: "hidden",
  }).map((node) => node.textContent);
  expect(values).toContain(filesT("science.responseHidden"));
  expect(values).not.toContain("<redacted:credential>");
});

it.each(["en", "zh"] as const)("names a clipped dataset field by its %s row label", async (locale) => {
  const previousLanguage = LANG;
  await setLang(locale);
  try {
    const values = sourcePanelNodes({ dataset: { title: "t", record_url: "u", truncated_fields: ["title", "record_url"] } })
      .map((node) => node.textContent);
    const note = translate("versions.retrievalTruncated",
      `${filesT("versions.datasetTitle")}, ${filesT("versions.datasetRecordUrl")}`);
    expect(values).toContain(note);
    expect(values.some((value) => value.includes("record_url"))).toBe(false);
  } finally { await setLang(previousLanguage); }
});

it("does not link to a source URL whose private query was redacted", () => {
  const nodes = sourcePanelNodes({ dataset: {
    record_url: "https://zenodo.org/records/123?api_key=%3Credacted%3Aabc%3E",
    redacted_fields: ["record_url"],
  } });
  expect(nodes.some((node) => !!node.href)).toBe(false);
  expect(nodes.map((node) => node.textContent)).toContain("https://zenodo.org/records/123?api_key=%3Credacted%3Aabc%3E");
});

async function metadataExportFixture(art: ArtifactRow, read: (url: string) => Promise<Response>, check: (blobs: Blob[], urls: string[]) => Promise<void>) {
  resetStoreFields(); menu.open.mockReset(); vi.mocked(hint).mockClear();
  const root = new MetadataNode(); const blobs: Blob[] = []; const urls: string[] = [];
  vi.stubGlobal("document", { getElementById: () => root, createElement: () => new MetadataNode() });
  vi.spyOn(URL, "createObjectURL").mockImplementation((blob) => { blobs.push(blob as Blob); return "blob:metadata"; });
  vi.spyOn(URL, "revokeObjectURL").mockImplementation(() => {});
  setArtifactsFetch(async (url) => { urls.push(url); return read(url); });
  try {
    dockArtifact.value = art; renderViewer();
    const walk = (node: MetadataNode): MetadataNode[] => [node, ...node.children.flatMap(walk)];
    walk(root).find((node) => node.innerHTML.includes('cx="12" cy="5"'))?.onclick?.();
    const items = menu.open.mock.calls[0]?.[1] as { label?: string; onClick?: () => void }[];
    items.find((item) => item.label === translate("menu.exportMetadata"))?.onClick?.();
    await check(blobs, urls);
  } finally { setArtifactsFetch(null); vi.restoreAllMocks(); vi.unstubAllGlobals(); resetStoreFields(); }
}

it.each([
  ["versions", "http"], ["versions", {}], ["versions", { versions: [null] }],
  ["versions", { versions: [{ version_id: "" }] }],
  ["lineage", "http"], ["lineage", null], ["lineage", {}],
])("metadata export refuses required %s read failure or malformed 200: %j", async (surface, fault) => {
  await metadataExportFixture({ id: "a", filename: "plot.png" }, async (url) => {
    if (url.endsWith(`/${surface}`)) return new Response(JSON.stringify(fault === "http" ? { error: "read failed" } : fault), { status: fault === "http" ? 500 : 200 });
    return new Response(JSON.stringify(url.endsWith("/versions") ? { versions: [] } : { artifact_id: "a", interactions: [], dependency_mappings: { inputs: [] } }));
  }, async (blobs) => {
    await vi.waitFor(() => expect(hint).toHaveBeenCalled());
    expect(blobs).toHaveLength(0);
    expect(hint).toHaveBeenLastCalledWith(expect.any(String), true);
  });
});

it("metadata export freezes a known latest version and matching output identity before reads", async () => {
  const art = { id: "a", filename: "original.png", version_id: "v1", size_bytes: 10 };
  let release!: () => void;
  const gate = new Promise<void>((resolve) => { release = resolve; });
  await metadataExportFixture(art, async (url) => {
    await gate;
    return new Response(JSON.stringify(url.endsWith("/versions") ? { versions: [] } : { artifact_id: "a", version_id: "v1", interactions: [], dependency_mappings: { inputs: [] } }));
  }, async (blobs, urls) => {
    art.version_id = "v2"; art.filename = "changed.png"; art.size_bytes = 20;
    release();
    await vi.waitFor(() => expect(blobs).toHaveLength(1));
    const exported = JSON.parse(await blobs[0]!.text());
    expect(exported).toMatchObject({ version_id: "v1", filename: "original.png", size_bytes: 10, lineage: { version_id: "v1" } });
    expect(urls).toContain("/api/v1/artifacts/a/lineage?version=v1");
  });
});


it("a successful unbound legacy export stays unknown despite an available versions head", async () => {
  await metadataExportFixture({ id: "a", filename: "legacy.png" }, async (url) => new Response(JSON.stringify(
    url.endsWith("/versions") ? { versions: [{ version_id: "head", is_latest: true }] } : { artifact_id: "a", interactions: [], dependency_mappings: { inputs: [] } },
  )), async (blobs) => {
    await vi.waitFor(() => expect(blobs).toHaveLength(1));
    const exported = JSON.parse(await blobs[0]!.text());
    expect(exported.version_id).toBeNull(); expect(exported.lineage.version_id).toBeUndefined();
    expect(hint).toHaveBeenLastCalledWith(translate("artifact.metadataExported"));
  });
});

it("an exact legacy version's unknown metadata is exported without borrowing current head values", async () => {
  const { resolveArtifactVersion } = await import("../features/artifacts/deeplink");
  const result = await resolveArtifactVersion({ artifactId: "a", versionId: "v1" },
    async () => [{ version_id: "v1", filename: null, size_bytes: null, content_type: null, checksum: null, producing_cell_id: null }],
    async () => ({ id: "a", version_id: "v2", filename: "head.png", size_bytes: 100, content_type: "image/png", checksum: "head-checksum", producing_cell_id: "head-cell" }));
  expect(result.status).toBe("exact"); if (result.status !== "exact") throw new Error("expected exact version");
  expect(result.artifact).toMatchObject({ version_id: "v1", filename: null, size_bytes: null, content_type: null, checksum: null, producing_cell_id: null });
  await metadataExportFixture(result.artifact, async (url) => new Response(JSON.stringify(
    url.endsWith("/versions") ? { versions: [{ version_id: "v1", size_bytes: null }] } : { artifact_id: "a", version_id: "v1", interactions: [], dependency_mappings: { inputs: [] } },
  )), async (blobs) => {
    await vi.waitFor(() => expect(blobs).toHaveLength(1));
    expect(JSON.parse(await blobs[0]!.text())).toMatchObject({ version_id: "v1", filename: null, size_bytes: null, content_type: null });
  });
});


describe("versions modal ownership (AUDIT A29)", () => {
  class ModalNode {
    children: ModalNode[] = [];
    parent: ModalNode | null = null;
    root = false;
    className = ""; title = ""; href = ""; target = ""; disabled = false;
    dataset: Record<string, string> = {};
    style: Record<string, string> = {};
    onclick?: () => unknown;
    private text = "";
    get isConnected(): boolean {
      let node: ModalNode | null = this;
      while (node && !node.root) node = node.parent;
      return !!node;
    }
    get textContent(): string { return this.text + this.children.map((c) => c.textContent).join(""); }
    set textContent(value: string) { this.clear(); this.text = value; }
    set innerHTML(_value: string) { this.clear(); }
    appendChild(child: ModalNode) { child.parent = this; this.children.push(child); return child; }
    setAttribute() {}
    private clear() {
      for (const child of this.children) child.parent = null;
      this.children = []; this.text = "";
    }
  }
  const walk = (n: ModalNode): ModalNode[] => [n, ...n.children.flatMap(walk)];
  const listFor = (id: string, count: number) => ({
    versions: Array.from({ length: count }, (_, i) => ({ version_id: `${id}-v${i + 1}`, ordinal: i + 1, is_latest: i === count - 1 })),
  });

  function mountModal() {
    resetStoreFields();
    const modal = new ModalNode(); modal.root = true;
    const body = modal.appendChild(new ModalNode());
    const nodes: Record<string, ModalNode> = {
      "#modal": modal, "#modal-body": body,
      "#modal-title": modal.appendChild(new ModalNode()), "#modal-download": modal.appendChild(new ModalNode()),
    };
    vi.stubGlobal("document", { querySelector: (sel: string) => nodes[sel] ?? null, createElement: () => new ModalNode() });
    return { body, rows: () => walk(body).filter((n) => n.className.startsWith("ver-row")) };
  }

  it("drops a late list for the artifact whose modal was replaced", async () => {
    const { body, rows } = mountModal();
    let releaseA!: () => void;
    const heldA = new Promise<void>((resolve) => { releaseA = resolve; });
    setArtifactsFetch(async (url) => {
      if (url.includes("/artifacts/A/versions")) { await heldA; return new Response(JSON.stringify(listFor("A", 3))); }
      return new Response(JSON.stringify(listFor("B", 1)));
    });
    try {
      const { showVersions } = await import("./viewer");
      void showVersions({ id: "A", filename: "a.png" });
      void showVersions({ id: "B", filename: "b.png" });
      await vi.waitFor(() => expect(rows()).toHaveLength(1));
      releaseA();
      for (let i = 0; i < 5; i++) await new Promise((resolve) => setTimeout(resolve, 0));
      expect(rows()).toHaveLength(1);
      expect(body.textContent).toContain("v1");
      expect(body.textContent).not.toContain("v3");
    } finally { setArtifactsFetch(null); vi.unstubAllGlobals(); resetStoreFields(); }
  });

  it.each([false, true])("offers version comparison only when the workbench serves diffs (ART-3, flag=%s)", async (flag) => {
    const { body, rows } = mountModal();
    setArtifactsFetch(async () => new Response(JSON.stringify(listFor("A", 3))));
    try {
      const { showVersions } = await import("./viewer");
      const { artifactWorkbench } = await import("../stores/notebook");
      artifactWorkbench.value = flag;
      void showVersions({ id: "A", filename: "notes.md" });
      await vi.waitFor(() => expect(rows()).toHaveLength(3));
      const compares = walk(body).filter((n) => n.dataset.action === "compare-artifact-versions");
      expect(compares).toHaveLength(flag ? 2 : 0);
    } finally { setArtifactsFetch(null); vi.unstubAllGlobals(); resetStoreFields(); }
  });

  // P1-2: the exact read serves only a verified snapshot, so a version
  // without one gets a reason instead of a View link that would 404.
  it("says 快照不可用 for a version whose snapshot cannot be served", async () => {
    const { body, rows } = mountModal();
    const list = listFor("A", 3);
    list.versions[0] = { ...list.versions[0]!, snapshot_available: false } as (typeof list.versions)[number];
    list.versions[1] = { ...list.versions[1]!, snapshot_available: true } as (typeof list.versions)[number];
    setArtifactsFetch(async () => new Response(JSON.stringify(list)));
    try {
      const { showVersions } = await import("./viewer");
      void showVersions({ id: "A", filename: "a.csv" });
      await vi.waitFor(() => expect(rows()).toHaveLength(3));
      const views = walk(body).filter((n) => n.textContent === translate("common.view") && n.href);
      // v1 is unavailable; v2 says it is available; v3 comes from an older
      // server that sends no flag and keeps its link.
      expect(views.map((n) => n.href)).toEqual([
        "/api/v1/artifacts/versions/A-v2",
        "/api/v1/artifacts/versions/A-v3",
      ]);
      const notes = walk(body).filter((n) => n.textContent === filesT("versions.snapshotUnavailable"));
      expect(notes).toHaveLength(1);
      expect(walk(rows()[0]!).includes(notes[0]!)).toBe(true);
    } finally { setArtifactsFetch(null); vi.unstubAllGlobals(); resetStoreFields(); }
  });

  it("a restore publishes a new cache-bust map (AUDIT S04)", async () => {
    const { body, rows } = mountModal();
    let listReads = 0;
    setArtifactsFetch(async (url) => {
      if (url.endsWith("/restore")) return new Response(JSON.stringify({ artifact: { id: "A", version_id: "A-v1" } }));
      listReads += 1;
      return new Response(JSON.stringify(listFor("A", 2)));
    });
    try {
      const { showVersions } = await import("./viewer");
      void showVersions({ id: "A", filename: "a.png" });
      await vi.waitFor(() => expect(rows()).toHaveLength(2));
      const before = _artBust.value;
      await walk(body).find((n) => n.textContent === translate("versions.restore"))?.onclick?.();
      expect(_artBust.value).not.toBe(before);
      expect(_artBust.value).toHaveProperty("A");
      // The restore repaints the list; let it finish before the fixture goes.
      await vi.waitFor(() => expect(listReads).toBe(2));
      for (let i = 0; i < 3; i++) await new Promise((resolve) => setTimeout(resolve, 0));
    } finally { setArtifactsFetch(null); vi.unstubAllGlobals(); resetStoreFields(); }
  });
});

/**
 * The session gate refuses a person's change to a file while a run holds the
 * workspace. The page printed the server's English sentence and its request
 * id, in either language, and did not say that waiting is all it takes.
 */
describe("a change refused because the session is running", () => {
  type Change = "restore" | "rename" | "delete";
  const file = { id: "a", filename: "notes.txt", version_id: "v2" };
  const busy = {
    error: "session workspace is busy with another execution", code: "trusted_capture_busy", status: 409, request_id: "r1",
  };

  /** Makes one change that the server refuses with `answer`; returns what the page says about it. */
  async function refused(change: Change, lang: "zh" | "en", answer: unknown): Promise<string> {
    const before = LANG;
    await setLang(lang);
    resetStoreFields(); menu.open.mockReset(); vi.mocked(hint).mockClear();
    const viewer = stubRoot(), history = stubRoot();
    const nodes: Record<string, StubNode> = { "#modal": stubRoot(), "#modal-body": history };
    vi.stubGlobal("document", { ...stubDocument(), getElementById: () => viewer, querySelector: (sel: string) => nodes[sel] ?? null });
    setArtifactsFetch(async (url) => url.endsWith("/versions")
      ? new Response(JSON.stringify({ versions: [
        { version_id: "v2", ordinal: 2, is_latest: true }, { version_id: "v1", ordinal: 1, is_latest: false },
      ] }))
      : new Response(JSON.stringify(answer), { status: 409 }));
    try {
      dockArtifact.value = file;
      if (change === "restore") {
        void showVersions(file);
        const button = () => history.descendants().find((node) => node.textContent === translate("versions.restore"));
        const said = () => history.descendants().filter((node) => node.attrs.role === "alert");
        // Tried twice: the button works again, and the second answer replaces the first.
        for (let attempt = 0; attempt < 2; attempt++) {
          await vi.waitFor(() => expect(button()?.disabled).toBe(false));
          button()!.onclick!();
          expect(said()).toEqual([]);
          await vi.waitFor(() => expect(said()).toHaveLength(1));
        }
        // In the dialog, beside that button: the dialog covers the session's status line.
        expect(said()[0]!.parentNode!.parentNode).toBe(button()!.parentNode!.parentNode);
        expect(hint).not.toHaveBeenCalled();
        return said()[0]!.textContent;
      }
      renderViewer();
      viewer.descendants().find((node) => node.innerHTML.includes('cx="12" cy="5"'))!.onclick!();
      const items = menu.open.mock.calls[0]![1] as { label?: string; onClick?: () => void }[];
      const label = translate(change === "rename" ? "folder.menu.rename" : "common.delete");
      items.find((item) => item.label === label)!.onClick!();
      await vi.waitFor(() => expect(hint).toHaveBeenCalled());
      expect(vi.mocked(hint).mock.calls).toEqual([[expect.any(String), true]]);
      return String(vi.mocked(hint).mock.calls[0]![0]);
    } finally { setArtifactsFetch(null); vi.unstubAllGlobals(); resetStoreFields(); await setLang(before); }
  }

  it("a restore answered after its dialog closed says so on the session's status line", async () => {
    resetStoreFields(); vi.mocked(hint).mockClear();
    const modal = stubRoot(), history = stubRoot();
    const nodes: Record<string, StubNode> = { "#modal": modal, "#modal-body": history };
    vi.stubGlobal("document", { ...stubDocument(), querySelector: (sel: string) => nodes[sel] ?? null });
    let answer!: () => void;
    const held = new Promise<void>((resolve) => { answer = resolve; });
    setArtifactsFetch(async (url) => {
      if (url.endsWith("/versions")) return new Response(JSON.stringify({ versions: [{ version_id: "v1", ordinal: 1, is_latest: false }] }));
      await held;
      return new Response(JSON.stringify(busy), { status: 409 });
    });
    try {
      void showVersions(file);
      const button = () => history.descendants().find((node) => node.textContent === translate("versions.restore"));
      await vi.waitFor(() => expect(button()).toBeDefined());
      button()!.onclick!();
      modal.classList.add("hidden");
      answer();
      await vi.waitFor(() => expect(hint).toHaveBeenCalledWith(translate("versions.restore.err", sessionBusyText(busy)), true));
      expect(history.descendants().some((node) => node.attrs.role === "alert")).toBe(false);
    } finally { setArtifactsFetch(null); vi.unstubAllGlobals(); resetStoreFields(); }
  });

  it.each([
    ["restore", "恢复失败", "Restore failed"], ["rename", "重命名失败", "Rename failed"], ["delete", "删除失败", "Delete failed"],
  ] as const)("a %s says so in the page's language, and that it can be tried again", async (change, zh, en) => {
    expect(await refused(change, "zh", busy)).toBe(zh + "：会话正忙，请等当前任务或后台任务结束后再试");
    expect(await refused(change, "en", busy)).toBe(en + ": the session is busy; try again when the current run or background job finishes");
    // Any other refusal keeps the server's words and the request id.
    expect(await refused(change, "en", { error: "project deletion is in progress", request_id: "r2" }))
      .toBe(en + ": project deletion is in progress [r2]");
  });
});

it.each(["en", "zh"] as const)("distinguishes unknown verification from unreported metadata in %s", async (locale) => {
  const previousLanguage = LANG;
  await setLang(locale);
  try {
    const rows = sourcePanelNodes({ dataset: { declared_license: null, file_verification: null } })
      .filter((node) => node.className === "ver-src-row");
    const valueFor = (label: string) => rows.find((node) => node.children[0]?.textContent === label)?.children[1]?.textContent;
    expect(valueFor(filesT("versions.datasetRecordedCheck")))
      .toBe(locale === "en" ? "Verification status unknown" : "核验状态未知");
    expect(valueFor(filesT("versions.datasetLicense")))
      .toBe(locale === "en" ? "Not reported" : "未提供");
  } finally { await setLang(previousLanguage); }
});

// ART-5: opened from an older answer, the Viewer showed the redrawn file
// without a word.
it("says the file moved on since the answer and offers the version from then", () => {
  class Node {
    children: Node[] = [];
    className = ""; textContent = "";
    onclick?: () => void;
    constructor(readonly tag = "div") {}
    get firstChild(): Node | null { return this.children[0] || null; }
    appendChild(child: Node) { this.children.push(child); return child; }
    insertBefore(child: Node, _before: Node | null) { this.children.unshift(child); return child; }
    remove() { viewer.children = viewer.children.filter((node) => node !== this); }
    setAttribute() {}
  }
  const viewer = new Node();
  viewer.appendChild(new Node());
  resetStoreFields();
  vi.stubGlobal("document", {
    getElementById: (id: string) => (id === "dock-viewer" ? viewer : null),
    createElement: (tag: string) => new Node(tag),
  });
  try {
    dockArtifact.value = { id: "a1", filename: "Fig3.png", version_id: "v3" };
    answerVersionNote.value = { artifactId: "a1", versionId: "v2", newer: 1 };
    const note = viewer.children[0]!;
    expect(note.className).toContain("viewer-answer-note");
    expect(note.children[0]!.textContent).toBe(filesT("viewer.answer.newer", 1));
    expect(note.children[1]!.textContent).toBe(filesT("viewer.answer.open"));
    // Another file in the Viewer, or a pinned version: the note does not apply.
    dockArtifact.value = { id: "a1", filename: "Fig3.png", version_id: "v2", _exactVersion: true };
    paintAnswerNote();
    expect(viewer.children.some((node) => node.className.includes("viewer-answer-note"))).toBe(false);
    answerVersionNote.value = null;
  } finally {
    vi.unstubAllGlobals();
    resetStoreFields();
  }
});
