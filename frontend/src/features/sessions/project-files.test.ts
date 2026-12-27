import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("./api", () => ({
  api: vi.fn(), apiErrorText: (error: unknown) => String(error), API: "/api/v1",
  ApiError: class extends Error {
    code: string;
    constructor(body: unknown, public status: number) {
      super("HTTP " + status);
      this.code = String((body as { code?: string } | null)?.code || "");
    }
  },
}));
vi.mock("../chrome/upload", async (original) => ({ ...(await original<object>()), uploadFiles: vi.fn() }));
vi.mock("../artifacts/load", async (original) => ({ ...(await original<object>()), loadArtifacts: vi.fn(async () => undefined) }));
vi.mock("../artifacts/ui", async (original) => ({ ...(await original<object>()), presentViewer: vi.fn() }));
vi.mock("./dashboard", () => ({ showDashboard: vi.fn(), showWorkspace: vi.fn() }));
vi.mock("./load", () => ({
  loadProjects: vi.fn(async () => undefined), loadSessions: vi.fn(),
  loadSessionsForScope: vi.fn(async () => ({ status: "loaded", rows: [] })),
  normalizeProjectQuery: (q: string) => q, sessionListScope: vi.fn(),
}));
vi.mock("./chrome", () => {
  const hint = vi.fn();
  return { hint, hintLine: () => null, hintRefusal: vi.fn((say: () => string) => hint(say(), true)), reportFailure: vi.fn() };
});
vi.mock("../chrome/dialog", async (original) => ({ ...(await original<object>()), showNotice: vi.fn(async () => undefined) }));
vi.mock("../messages/open", () => ({ openConversation: vi.fn(), recoverConversation: vi.fn(async () => undefined) }));

import { LANG, setLang, t } from "../../i18n";
import { api } from "./api";
import { binds } from "./binds";
import { projectFilesCopy as copy, projectHistoryCopy } from "./copy";
import { browseProjectFolder, entryMeta, openProjectFiles, projectFolderErrorText, resetProjectFolderPicker } from "./project-files";
import { UPLOAD_STATE, UPLOAD_TIMING, uploadFiles, uploadTarget } from "../chrome/upload";
import { _resetAttachments, composerAttachments } from "../chrome/attachments";
import { loadArtifacts } from "../artifacts/load";
import { presentViewer } from "../artifacts/ui";
import { artifacts, artifactsFrameGeneration, artifactsFrameId } from "../../stores/artifacts";
import {
  browseTypedProjectFolder,
  closeProjectModal,
  createProject,
  deleteProject,
  openProject,
  openProjectModal,
  renderProjMenu,
  submitProjectModal,
} from "./projects";
import { loadProjects, loadSessions, loadSessionsForScope } from "./load";
import { beginNavigation } from "./navigation";
import { _openGen, currentId, folders, openedFrameId, project, projects, sessions } from "../../stores/session";
import { recoverConversation } from "../messages/open";
import { hint, hintRefusal } from "./chrome";
import { showNotice } from "../chrome/dialog";
import { showDashboard } from "./dashboard";
import { newSession } from "./conversation";
import { _modalMode } from "../../stores/ui";
import { resetStoreFields } from "../../stores/signal-field";

class Node {
  className = "";
  textContent = "";
  value = "";
  type = "";
  title = "";
  placeholder = "";
  disabled = false;
  checked = false;
  style: Record<string, string> = {};
  attrs: Record<string, string> = {};
  children: Node[] = [];
  onclick: (() => void) | null = null;
  onchange: (() => void) | null = null;
  onblur: (() => void) | null = null;
  scrollIntoView = vi.fn();
  onkeydown: ((event: { key: string; isComposing?: boolean; keyCode?: number; preventDefault: () => void }) => void) | null = null;
  constructor(public tag = "div") {}
  classList = {
    contains: (cls: string) => this.className.split(" ").includes(cls),
    add: (cls: string) => { if (!this.classList.contains(cls)) this.className += ` ${cls}`; },
    remove: (cls: string) => { this.className = this.className.split(" ").filter((item) => item !== cls).join(" "); },
    toggle: (cls: string, force?: boolean) => {
      if (force ?? !this.classList.contains(cls)) this.classList.add(cls);
      else this.classList.remove(cls);
    },
  };
  parent: Node | null = null;
  set innerHTML(_value: string) {
    // The old children leave the tree, as Element.innerHTML does.
    for (const child of this.children) child.parent = null;
    this.children = [];
    this.textContent = "";
  }
  /** Node.isConnected: still under one of the page's own nodes. */
  get isConnected(): boolean {
    let root: Node = this;
    while (root.parent) root = root.parent;
    return Object.values(nodes).includes(root);
  }
  setAttribute(key: string, value: string) { this.attrs[key] = value; }
  removeAttribute(key: string) { delete this.attrs[key]; }
  appendChild(child: Node) { child.parent = this; this.children.push(child); return child; }
  /** Element.after: the import's status line goes right after its button, moved there if it was elsewhere. */
  after(sibling: Node) {
    const list = this.parent?.children;
    if (!list) return;
    const from = sibling.parent?.children;
    if (from?.includes(sibling)) from.splice(from.indexOf(sibling), 1);
    sibling.parent = this.parent;
    list.splice(list.indexOf(this) + 1, 0, sibling);
  }
  focus = vi.fn();
  all(): Node[] { return [this, ...this.children.flatMap((child) => child.all())]; }
  texts(): string[] { return this.all().map((node) => node.textContent).filter(Boolean); }
  click(label: string) {
    const node = this.all().find((item) => item.tag === "button" && item.textContent === label);
    expect(node, `button ${label}`).toBeDefined();
    node!.onclick!();
  }
}

let nodes: Record<string, Node>;
function deferred() {
  let resolve!: (value: unknown) => void;
  let reject!: (reason: unknown) => void;
  const promise = new Promise((yes, no) => { resolve = yes; reject = no; });
  return { resolve, reject, promise };
}
function listing(path: string, entries: Array<{ name: string; path: string; kind?: string }> = [], parent: string | null = null) {
  return { path, parent_path: parent, folder_path: "/research", entries, truncated: false };
}
function stubDom() {
  vi.stubGlobal("document", { createElement: (tag: string) => new Node(tag), querySelector: (sel: string) => nodes[sel] ?? null });
  vi.stubGlobal("requestAnimationFrame", (callback: () => void) => callback());
}
/** A refusal as `api()` throws it: the server's English text, its code and status. */
function refusal(code: string, status: number, message = "server text") {
  return Object.assign(new Error(message), { code, status, requestId: "req-1" });
}

beforeEach(() => {
  resetStoreFields();
  vi.mocked(api).mockReset();
  vi.mocked(loadSessionsForScope).mockReset().mockResolvedValue({ status: "loaded", rows: [] });
  vi.mocked(loadSessions).mockReset();
  vi.mocked(recoverConversation).mockClear();
  vi.mocked(hint).mockClear();
  nodes = Object.fromEntries([
    "#modal", "#modal-body", "#modal-title", "#modal-download", "#proj-modal", "#pm-folder", "#pm-folder-picker",
    "#pm-name", "#pm-desc", "#pm-ctx", "#pm-create", "#pm-delete", "#pm-error", "#proj-modal .modal-head span",
    "#proj-menu", "#proj-folder-path", "#proj-current", "#workspace",
  ].map((key) => [key, new Node()]));
  stubDom();
  binds.newSession = vi.fn();
  binds.openConversation = vi.fn((fid, pid) => {
    currentId.value = fid;
    project.value = pid || null;
  });
  resetProjectFolderPicker("");
});

afterEach(() => vi.unstubAllGlobals());

describe("local project folder selection", () => {
  it("browses nested directories and changes the binding only after Use this folder", async () => {
    nodes["#pm-folder"]!.value = "/research & data";
    vi.mocked(api).mockResolvedValueOnce(listing("/research & data", [{ name: "samples", path: "/research & data/samples" }], "/"));
    await browseProjectFolder();
    expect(api).toHaveBeenLastCalledWith("/local-folders?path=%2Fresearch%20%26%20data");
    vi.mocked(api).mockResolvedValueOnce(listing("/research & data/samples", [], "/research & data"));
    nodes["#pm-folder-picker"]!.click("samples/");
    await vi.waitFor(() => expect(nodes["#pm-folder-picker"]!.texts()).toContain("/research & data/samples"));
    expect(nodes["#pm-folder"]!.value).toBe("/research & data");
    nodes["#pm-folder-picker"]!.click(copy("choose"));
    expect(nodes["#pm-folder"]!.value).toBe("/research & data/samples");
    expect(nodes["#pm-folder-picker"]!.classList.contains("hidden")).toBe(true);
  });

  it.each(["late success", "late error"])("does not replace a newer folder selection with a %s", async (kind) => {
    const old = deferred();
    vi.mocked(api).mockReturnValueOnce(old.promise);
    const pending = browseProjectFolder("/old");
    vi.mocked(api).mockResolvedValueOnce(listing("/new"));
    await browseProjectFolder("/new");
    if (kind === "late success") old.resolve(listing("/old"));
    else old.reject(new Error("old folder unavailable"));
    await pending;
    expect(nodes["#pm-folder-picker"]!.texts()).toContain("/new");
    expect(nodes["#pm-folder-picker"]!.texts().join(" ")).not.toContain("/old");
  });

  it("retires a pending picker when another project editor is opened", async () => {
    const old = deferred();
    vi.mocked(api).mockReturnValueOnce(old.promise);
    const pending = browseProjectFolder("/old");
    openProjectModal({ project_id: "new", folder_path: "/new" });
    old.resolve(listing("/old"));
    await pending;
    expect(nodes["#pm-folder"]!.value).toBe("/new");
    expect(nodes["#pm-folder-picker"]!.texts()).toEqual([]);
  });

  it("reports denied access and retries the requested path", async () => {
    vi.mocked(api).mockRejectedValueOnce(new Error("local folders unavailable"));
    await browseProjectFolder("/denied");
    expect(nodes["#pm-folder-picker"]!.texts().join(" ")).toContain("local folders unavailable");
    vi.mocked(api).mockResolvedValueOnce(listing("/denied"));
    nodes["#pm-folder-picker"]!.click(copy("retry"));
    await vi.waitFor(() => expect(nodes["#pm-folder-picker"]!.texts()).toContain("/denied"));
  });

  it("asks for dot-folders only when Show hidden folders is on, and keeps it while browsing", async () => {
    const toggle = () => nodes["#pm-folder-picker"]!.all().find((node) => node.tag === "input" && node.type === "checkbox")!;
    vi.mocked(api).mockResolvedValueOnce(listing("/home/me", [{ name: "Documents", path: "/home/me/Documents" }]));
    await browseProjectFolder("");
    expect(api).toHaveBeenLastCalledWith("/local-folders?path=");
    expect(nodes["#pm-folder-picker"]!.texts()).toContain(copy("showHidden"));
    expect(toggle().checked).toBe(false);
    expect(toggle().focus).not.toHaveBeenCalled();
    vi.mocked(api).mockResolvedValueOnce(listing("/home/me", [
      { name: "Documents", path: "/home/me/Documents" }, { name: ".cache", path: "/home/me/.cache" },
    ]));
    toggle().checked = true;
    toggle().onchange!();
    await vi.waitFor(() => expect(nodes["#pm-folder-picker"]!.texts()).toContain(".cache/"));
    expect(api).toHaveBeenLastCalledWith("/local-folders?path=%2Fhome%2Fme&hidden=1");
    expect(toggle().checked).toBe(true);
    // The rebuilt listing keeps keyboard focus on the box that was ticked.
    expect(toggle().focus).toHaveBeenCalledOnce();
    vi.mocked(api).mockResolvedValueOnce(listing("/home/me/Documents", [], "/home/me"));
    nodes["#pm-folder-picker"]!.click("Documents/");
    await vi.waitFor(() => expect(nodes["#pm-folder-picker"]!.texts()).toContain("/home/me/Documents"));
    expect(api).toHaveBeenLastCalledWith("/local-folders?path=%2Fhome%2Fme%2FDocuments&hidden=1");
    // A reopened project editor starts with hidden folders hidden again.
    openProjectModal({ project_id: "p", name: "Research", folder_path: "" });
    vi.mocked(api).mockResolvedValueOnce(listing("/home/me"));
    await browseProjectFolder("");
    expect(api).toHaveBeenLastCalledWith("/local-folders?path=");
  });

  it("explains a refused folder in the reader's language", async () => {
    vi.mocked(api).mockRejectedValueOnce(refusal("project_folder_outside_roots", 403, "project folders must be inside your home directory"));
    await browseProjectFolder("/usr/share");
    const shown = nodes["#pm-folder-picker"]!.texts().join(" ");
    expect(shown).toContain(copy("error", copy("outsideRoots")));
    expect(shown).not.toContain("project folders must be inside");
  });
});

// ONB-6: typing an absolute path into the folder field left the open picker
// at the home directory.
describe("a typed project folder path moves the open picker", () => {
  const field = () => nodes["#pm-folder"]!;
  const picker = () => nodes["#pm-folder-picker"]!;
  const enter = (over: Record<string, unknown> = {}) => {
    const preventDefault = vi.fn();
    field().onkeydown!({ key: "Enter", isComposing: false, keyCode: 13, preventDefault, ...over });
    return preventDefault;
  };

  beforeEach(async () => {
    openProjectModal(null);
    vi.mocked(api).mockResolvedValueOnce(listing("/home/me", [{ name: "data", path: "/home/me/data" }]));
    browseTypedProjectFolder();
    await vi.waitFor(() => expect(picker().texts()).toContain("/home/me"));
    vi.mocked(api).mockClear();
  });

  it("goes to the typed folder on Enter, but not on an IME's confirming Enter", async () => {
    field().value = "/srv/lab";
    enter({ isComposing: true });
    enter({ keyCode: 229 });
    expect(api).not.toHaveBeenCalled();
    vi.mocked(api).mockResolvedValueOnce(listing("/srv/lab"));
    expect(enter()).toHaveBeenCalled();
    expect(api).toHaveBeenLastCalledWith("/local-folders?path=%2Fsrv%2Flab");
    await vi.waitFor(() => expect(picker().texts()).toContain("/srv/lab"));
  });

  it("goes there when the field is left after an edit, and stays put when it was not edited", async () => {
    // Clicked through to a subfolder; leaving the untouched field must not undo it.
    vi.mocked(api).mockResolvedValueOnce(listing("/home/me/data", [], "/home/me"));
    picker().click("data/");
    await vi.waitFor(() => expect(picker().texts()).toContain("/home/me/data"));
    vi.mocked(api).mockClear();
    field().onblur!();
    expect(api).not.toHaveBeenCalled();

    field().value = "/srv/lab";
    vi.mocked(api).mockResolvedValueOnce(listing("/srv/lab"));
    field().onblur!();
    expect(api).toHaveBeenLastCalledWith("/local-folders?path=%2Fsrv%2Flab");
    await vi.waitFor(() => expect(picker().texts()).toContain("/srv/lab"));
  });

  it("says inline when the typed folder does not exist", async () => {
    field().value = "/no/such/folder";
    vi.mocked(api).mockRejectedValueOnce(refusal("project_folder", 404, "folder not found"));
    enter();
    await vi.waitFor(() => expect(picker().texts().join(" ")).toContain(copy("error", copy("folderNotFound"))));
  });

  it("leaves a closed picker closed", () => {
    picker().click(copy("closePicker"));
    field().value = "/srv/lab";
    enter();
    field().onblur!();
    expect(api).not.toHaveBeenCalled();
    expect(picker().classList.contains("hidden")).toBe(true);
  });
});

describe("project folder refusals", () => {
  it.each([
    ["project_folder_outside_roots", 403, "outsideRoots"],
    ["project_folder_overlap", 400, "overlapsData"],
    ["project_folder_history", 400, "historyFolder"],
    ["local_project_folders_only", 403, "localOnly"],
    ["project_path_denied", 403, "accessDenied"],
    // validate_folder_path's catch-all code: not absolute / not a directory,
    // a credential directory, and a missing folder are told apart by status.
    ["project_folder", 400, "notAFolder"],
    ["project_folder", 403, "credentialFolder"],
    ["project_folder", 404, "folderNotFound"],
  ])("names %s (%i) in the reader's language", (code, status, key) => {
    expect(projectFolderErrorText(refusal(code, status))).toBe(copy(key));
  });

  it("keeps the server's text for a refusal it has no words for", () => {
    expect(projectFolderErrorText(refusal("project_folder", 409, "project folder changed; select it again"))).toContain("project folder changed");
    expect(projectFolderErrorText(refusal("not_found", 404, "project not found"))).toContain("project not found");
  });

  it("does not reword the project files browser's project-relative path errors", async () => {
    vi.mocked(api).mockRejectedValueOnce(refusal("project_folder", 400, "path must stay inside the project folder"));
    await openProjectFiles("p", "P");
    const shown = nodes["#modal-body"]!.texts().join(" ");
    expect(shown).toContain("path must stay inside the project folder");
    expect(shown).not.toContain(copy("notAFolder"));
  });

  it("names the allowed roots, /tmp as /private/tmp included, when Save is refused in Chinese", async () => {
    const previous = LANG;
    vi.unstubAllGlobals();
    await setLang("zh");
    stubDom();
    try {
      openProjectModal({ project_id: "p", name: "Research", folder_path: "" });
      nodes["#pm-folder"]!.value = "/usr/share";
      vi.mocked(api).mockRejectedValueOnce(refusal("project_folder_outside_roots", 403, "project folders must be inside your home directory"));
      await submitProjectModal();
      const box = nodes["#pm-error"]!;
      expect(box.textContent).toContain("主目录");
      expect(box.textContent).toContain("/private/tmp");
      expect(box.textContent).toContain("OPENAI4S_PROJECT_ROOTS");
      expect(box.textContent).not.toContain("project folders must be inside");
      // A short screen scrolls the form; the refusal is brought into view.
      expect(box.scrollIntoView).toHaveBeenCalledWith({ block: "nearest" });
    } finally {
      vi.unstubAllGlobals();
      await setLang(previous);
      stubDom();
    }
  });
});

describe("read-only project files", () => {
  it("opens subfolders, encodes file paths, and renders HTML source only as text", async () => {
    vi.mocked(api).mockResolvedValueOnce(listing("", [{ name: "data", path: "data", kind: "directory" }]));
    await openProjectFiles("project/one", "My research");
    vi.mocked(api).mockResolvedValueOnce(listing("data", [{ name: "<sample>.html", path: "data/<sample>.html", kind: "file" }], ""));
    nodes["#modal-body"]!.click("data/");
    await vi.waitFor(() => expect(nodes["#modal-body"]!.texts()).toContain("<sample>.html"));
    vi.mocked(api).mockResolvedValueOnce({ path: "data/<sample>.html", content: "<script>alert(1)</script>", size: 280000, truncated: true });
    nodes["#modal-body"]!.click("<sample>.html");
    await vi.waitFor(() => expect(nodes["#modal-body"]!.all().some((node) => node.tag === "pre")).toBe(true));
    expect(api).toHaveBeenLastCalledWith("/projects/project%2Fone/file?path=data%2F%3Csample%3E.html");
    expect(nodes["#modal-body"]!.all().find((node) => node.tag === "pre")!.textContent).toBe("<script>alert(1)</script>");
    expect(nodes["#modal-body"]!.texts()).toContain(copy("previewLimited"));
    expect(nodes["#modal-body"]!.all().some((node) => node.tag === "script")).toBe(false);
  });

  it("draws a project CSV as the viewer's table, without a cut last record (ART-3)", async () => {
    vi.mocked(api).mockResolvedValueOnce(listing("", [{ name: "demo.csv", path: "demo.csv", kind: "file" }]));
    await openProjectFiles("p", "P");
    vi.mocked(api).mockResolvedValueOnce({
      path: "demo.csv", name: "demo.csv", content: "well,24,0\nA1,0.12,1\nA2,0.31,2\nA3,0.4", size: 300000, truncated: true,
    });
    nodes["#modal-body"]!.click("demo.csv");
    await vi.waitFor(() => expect(nodes["#modal-body"]!.texts()).toContain("A2"));
    const texts = nodes["#modal-body"]!.texts();
    expect(texts).toEqual(expect.arrayContaining(["A1", "0.31"]));
    const heads = nodes["#modal-body"]!.all().filter((node) => node.tag === "th").map((node) => node.textContent);
    expect(heads).toEqual(["well", "24", "0"]);
    // The record the size cap cut in half is not shown as a row.
    expect(texts).not.toContain("A3");
    expect(nodes["#modal-body"]!.all().some((node) => node.tag === "pre")).toBe(false);
    expect(texts).toContain(copy("previewLimited"));
  });

  it("keeps the rows of a project CSV apart where a cell holds an inch mark or was cut", async () => {
    vi.mocked(api).mockResolvedValueOnce(listing("", [{ name: "parts.csv", path: "parts.csv", kind: "file" }]));
    await openProjectFiles("p", "P");
    vi.mocked(api).mockResolvedValueOnce({
      path: "parts.csv", name: "parts.csv", content: 'part,note\n12" pipe,"first\nsecond"\n5" tee,plain\ncap,"cut\nhere', size: 300000, truncated: true,
    });
    nodes["#modal-body"]!.click("parts.csv");
    await vi.waitFor(() => expect(nodes["#modal-body"]!.all().some((node) => node.tag === "table")).toBe(true));
    const cells = nodes["#modal-body"]!.all().filter((node) => node.tag === "td").map((node) => node.textContent);
    expect(cells).toEqual(['12" pipe', "first\nsecond", '5" tee', "plain"]);
  });

  it("does not navigate when Enter commits an IME composition", async () => {
    vi.mocked(api).mockResolvedValueOnce(listing(""));
    await openProjectFiles("p", "P");
    const input = nodes["#modal-body"]!.all().find((node) => node.tag === "input")!;
    input.value = "数据";
    const preventDefault = vi.fn();
    input.onkeydown!({ key: "Enter", isComposing: true, keyCode: 229, preventDefault });
    expect(preventDefault).not.toHaveBeenCalled();
    expect(api).toHaveBeenCalledTimes(1);
    vi.mocked(api).mockResolvedValueOnce(listing("数据", [], ""));
    input.onkeydown!({ key: "Enter", preventDefault });
    expect(preventDefault).toHaveBeenCalledTimes(1);
    expect(api).toHaveBeenLastCalledWith(`/projects/p/files?path=${encodeURIComponent("数据")}`);
  });

  it("does not let a late preview replace a newer directory read", async () => {
    vi.mocked(api).mockResolvedValueOnce(listing("", [{ name: "file.csv", path: "file.csv", kind: "file" }]));
    await openProjectFiles("p", "P");
    const old = deferred();
    vi.mocked(api).mockReturnValueOnce(old.promise);
    nodes["#modal-body"]!.click("file.csv");
    vi.mocked(api).mockResolvedValueOnce(listing("", [{ name: "new.csv", path: "new.csv", kind: "file" }]));
    nodes["#modal-body"]!.click(copy("refresh"));
    await vi.waitFor(() => expect(nodes["#modal-body"]!.texts()).toContain("new.csv"));
    old.resolve({ path: "file.csv", content: "old preview", size: 10, truncated: false });
    await Promise.resolve();
    expect(nodes["#modal-body"]!.texts()).not.toContain("old preview");
  });

  it("discards a response after the modal is reused", async () => {
    const old = deferred();
    vi.mocked(api).mockReturnValueOnce(old.promise);
    const opening = openProjectFiles("p", "P");
    _modalMode.value = "different-modal";
    nodes["#modal-body"]!.innerHTML = "";
    old.resolve(listing("", [{ name: "private.txt", path: "private.txt", kind: "file" }]));
    await opening;
    expect(nodes["#modal-body"]!.texts()).toEqual([]);
  });

  it("keeps binary-file failures recoverable through Back to folder", async () => {
    vi.mocked(api).mockResolvedValueOnce(listing("", [{ name: "data.h5", path: "data.h5", kind: "file" }]));
    await openProjectFiles("p", "P");
    vi.mocked(api).mockRejectedValueOnce(new Error("binary files have no text preview"));
    nodes["#modal-body"]!.click("data.h5");
    await vi.waitFor(() => expect(nodes["#modal-body"]!.texts().join(" ")).toContain("binary files have no text preview"));
    vi.mocked(api).mockResolvedValueOnce(listing(""));
    nodes["#modal-body"]!.click(copy("back"));
    await vi.waitFor(() => expect(nodes["#modal-body"]!.texts()).toContain(copy("empty")));
  });

  // ART-3: an xlsx showed a red "cannot read this path: binary files can be
  // imported for analysis but cannot be previewed" with Retry, and the list
  // had neither sizes nor dates.
  it("offers Import and view, not an error with Retry, for a type with no text preview", async () => {
    const modified = Date.UTC(2026, 10, 12, 8, 30);
    vi.mocked(api).mockResolvedValueOnce(listing("", [
      { name: "plate.xlsx", path: "plate.xlsx", kind: "file", size: 19735, modified_ms: modified },
    ] as never));
    await openProjectFiles("p", "P");
    const texts = nodes["#modal-body"]!.texts();
    expect(texts).toContain(entryMeta({ size: 19735, modified_ms: modified }));
    expect(entryMeta({ size: 19735 })).toBe("19.3 KB");
    vi.mocked(api).mockRejectedValueOnce(Object.assign(new Error("binary files cannot be previewed"), { code: "binary_preview" }));
    nodes["#modal-body"]!.click("plate.xlsx");
    await vi.waitFor(() => expect(nodes["#modal-body"]!.texts()).toContain(copy("noInlinePreview")));
    const shown = nodes["#modal-body"]!.texts();
    expect(shown).toContain(copy("importView"));
    expect(shown).not.toContain(copy("retry"));
    expect(shown.join(" ")).not.toContain("binary files cannot be previewed");
    expect(nodes["#modal-body"]!.all().some((node) => node.attrs.role === "alert")).toBe(false);

    // The import goes to the session open at the click (P0-1), and the viewer
    // opens the Artifact the upload named, from that session's own list.
    currentId.value = "f1";
    project.value = "p";
    const row = { id: "a1", filename: "plate.xlsx" };
    artifacts.value = [row];
    artifactsFrameId.value = "f1";
    artifactsFrameGeneration.value = _openGen.value;
    const fetched = vi.fn(async () => ({ ok: true, blob: async () => new Blob(["bytes"]) }));
    vi.stubGlobal("fetch", fetched);
    vi.mocked(uploadFiles).mockResolvedValueOnce([{ ok: true, frameId: "f1", filename: "plate.xlsx", artifactId: "a1" }]);
    try {
      nodes["#modal-body"]!.click(copy("importView"));
      await vi.waitFor(() => expect(presentViewer).toHaveBeenCalledWith(row));
      expect(fetched).toHaveBeenCalledWith(
        "/api/v1/projects/p/file?path=plate.xlsx&raw=1",
        expect.objectContaining({ signal: expect.any(AbortSignal) }),
      );
      expect(vi.mocked(uploadFiles).mock.calls[0]![0]![0]!.name).toBe("plate.xlsx");
      expect(loadArtifacts).toHaveBeenCalledWith("f1");
      await vi.waitFor(() => expect(nodes["#modal"]!.classList.contains("hidden")).toBe(true));
    } finally {
      vi.unstubAllGlobals();
    }
  });
});

// P0-1: Import and view read the file, then handed it to uploadFiles, which
// binds to whatever session is open at that moment. Leaving during a slow
// read sent project P's file into another session -- another project's
// included -- and the viewer could open another session's file of that name.
describe("import and view keeps its destination (P0-1)", () => {
  const RAW = "/api/v1/projects/p/file?path=plate.xlsx&raw=1";
  const rawFile = () => ({ ok: true, status: 200, blob: async () => new Blob(["bytes"]) });
  const json = (body: unknown, status = 200) => ({ ok: status < 400, status, text: async () => JSON.stringify(body) });
  /** Long enough for every pending continuation of an import to have run. */
  const flush = async () => {
    for (let i = 0; i < 10; i += 1) await new Promise((resolve) => setTimeout(resolve, 0));
  };
  const shown = () => nodes["#modal-body"]!.texts().join(" ");
  const importNode = () => nodes["#modal-body"]!.all().find((node) =>
    node.tag === "button" && [copy("importView"), copy("importing")].includes(node.textContent))!;
  /** The raw read, held until the test answers it, with the signal the import passed. */
  function holdRawRead() {
    const answer = deferred();
    const calls: Array<{ url: string; signal: AbortSignal | null | undefined }> = [];
    vi.stubGlobal("fetch", vi.fn((url: string, init?: RequestInit) => {
      calls.push({ url, signal: init?.signal });
      return answer.promise;
    }));
    return { answer, calls };
  }
  /** The daemon behind the real upload path: every request, and the bodies POSTed to /uploads. */
  function stubDaemon(respond: (url: string, body: Record<string, unknown>) => unknown = () => json({})) {
    const requests: string[] = [];
    const uploads: Array<Record<string, unknown>> = [];
    vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
      const body = init?.body ? JSON.parse(String(init.body)) as Record<string, unknown> : {};
      requests.push(`${init?.method || "GET"} ${url}`);
      if (url.endsWith("/uploads")) uploads.push(body);
      return respond(url, body);
    }));
    return { requests, uploads };
  }
  /** FileReader, which the real upload path reads the bytes with; Node has none. */
  function stubReader() {
    vi.stubGlobal("FileReader", class {
      result: string | null = null;
      onload: (() => void) | null = null;
      onerror: (() => void) | null = null;
      onabort: (() => void) | null = null;
      readAsDataURL() {
        void Promise.resolve().then(() => {
          this.result = "data:application/octet-stream;base64,Ynl0ZXM=";
          this.onload?.();
        });
      }
    });
  }
  /** These cases run the real uploadFiles, attachment tray and first-session flight. */
  async function realUploads() {
    const actual = await vi.importActual<typeof import("../chrome/upload")>("../chrome/upload");
    vi.mocked(uploadFiles).mockImplementation(actual.uploadFiles);
    stubReader();
  }
  /** Open the dialog on plate.xlsx, which has no text preview: Import and view is offered. */
  async function openImport() {
    vi.mocked(api).mockRejectedValueOnce(Object.assign(new Error("no preview"), { code: "binary_preview" }));
    await openProjectFiles("p", "P", "plate.xlsx", true);
    expect(shown()).toContain(copy("importView"));
  }
  /** What openConversation / showDashboard do to the view, without the rest of them. */
  function navigate(to: { frameId: string | null; projectId?: string | null }) {
    _openGen.value += 1;
    if (to.projectId !== undefined) project.value = to.projectId;
    currentId.value = to.frameId;
  }
  function listFor(frameId: string, rows: Array<{ id: string; filename: string }>) {
    artifacts.value = rows;
    artifactsFrameId.value = frameId;
    artifactsFrameGeneration.value = _openGen.value;
  }

  beforeEach(() => {
    nodes["#workspace"] = new Node();
    currentId.value = "S1";
    project.value = "p";
    vi.mocked(uploadFiles).mockReset();
    vi.mocked(presentViewer).mockClear();
    vi.mocked(loadArtifacts).mockReset().mockResolvedValue(undefined);
    UPLOAD_STATE.pending.clear();
    UPLOAD_STATE.failures.clear();
    UPLOAD_STATE.creations.clear();
    _resetAttachments();
  });

  it("leaving for another project during the read aborts it and sends nothing", async () => {
    await openImport();
    const { answer, calls } = holdRawRead();
    nodes["#modal-body"]!.click(copy("importView"));
    expect(calls.map((call) => call.url)).toEqual([RAW]);
    expect(calls[0]!.signal!.aborted).toBe(false);
    navigate({ frameId: "S3", projectId: "q" });
    // Navigation aborts the read at once; it does not wait for the bytes.
    expect(calls[0]!.signal!.aborted).toBe(true);
    answer.resolve(rawFile());
    await vi.waitFor(() => expect(shown()).toContain(copy("importTargetChanged")));
    expect(uploadFiles).not.toHaveBeenCalled();
    expect(loadArtifacts).not.toHaveBeenCalled();
    expect(presentViewer).not.toHaveBeenCalled();
  });

  it("switching to another session of the same project under the open dialog sends nothing and keeps the dialog", async () => {
    await openImport();
    const { answer } = holdRawRead();
    nodes["#modal-body"]!.click(copy("importView"));
    expect(importNode().disabled).toBe(true);
    // Back/Forward or a reminder link opens S2 without closing the dialog.
    navigate({ frameId: "S2" });
    answer.resolve(rawFile());
    await vi.waitFor(() => expect(shown()).toContain(copy("importTargetChanged")));
    expect(uploadFiles).not.toHaveBeenCalled();
    // A stop is not a success: the dialog stays open and the button works again.
    expect(nodes["#modal"]!.classList.contains("hidden")).toBe(false);
    expect(importNode().disabled).toBe(false);
    expect(importNode().textContent).toBe(copy("importView"));
  });

  it("a reopen of the same session during the read stops it too (pinned: try again)", async () => {
    await openImport();
    const { answer } = holdRawRead();
    nodes["#modal-body"]!.click(copy("importView"));
    navigate({ frameId: "S1" });
    answer.resolve(rawFile());
    await vi.waitFor(() => expect(shown()).toContain(copy("importTargetChanged")));
    expect(uploadFiles).not.toHaveBeenCalled();
  });

  it.each(["the read", "the file's bytes"])("closing the dialog during %s sends nothing and says nothing", async (phase) => {
    await openImport();
    const { answer, calls } = holdRawRead();
    const bytes = deferred();
    nodes["#modal-body"]!.click(copy("importView"));
    if (phase === "the file's bytes") {
      answer.resolve({ ok: true, status: 200, blob: () => bytes.promise });
      await flush();
    }
    nodes["#modal"]!.classList.add("hidden");
    if (phase === "the read") answer.resolve(rawFile());
    else bytes.resolve(new Blob(["bytes"]));
    await flush();
    expect(uploadFiles).not.toHaveBeenCalled();
    expect(calls[0]!.signal!.aborted).toBe(true);
    expect(nodes["#modal-body"]!.all().some((node) => node.attrs.role === "status")).toBe(false);
  });

  /**
   * What the dock viewer's Fullscreen (openArtifact), Ketcher and Context
   * usage do to the shared modal: clear its body, paint their own and show it,
   * leaving `_modalMode` as the import dialog set it.
   */
  function openAnotherView(): Node {
    const other = new Node("img");
    nodes["#modal-body"]!.innerHTML = "";
    nodes["#modal-body"]!.appendChild(other);
    nodes["#modal"]!.classList.remove("hidden");
    return other;
  }

  it("closing the dialog, then opening another view in the shared modal during the read, sends nothing and leaves that view alone", async () => {
    await openImport();
    const { answer, calls } = holdRawRead();
    nodes["#modal-body"]!.click(copy("importView"));
    // Escape or x hides the dialog; nothing resets _modalMode.
    nodes["#modal"]!.classList.add("hidden");
    const other = openAnotherView();
    answer.resolve(rawFile());
    await flush();
    expect(uploadFiles).not.toHaveBeenCalled();
    expect(calls[0]!.signal!.aborted).toBe(true);
    expect(nodes["#modal"]!.classList.contains("hidden")).toBe(false);
    expect(nodes["#modal-body"]!.children).toHaveLength(1);
    expect(nodes["#modal-body"]!.children[0]).toBe(other);
  });

  it("an import handed over before the dialog was left does not close the view that took the modal since", async () => {
    await openImport();
    vi.stubGlobal("fetch", vi.fn(async () => rawFile()));
    const upload = deferred();
    vi.mocked(uploadFiles).mockImplementationOnce(() => upload.promise as ReturnType<typeof uploadFiles>);
    const row = { id: "s1-plate", filename: "plate.xlsx" };
    vi.mocked(loadArtifacts).mockImplementationOnce(async (fid) => listFor(fid, [row]));
    nodes["#modal-body"]!.click(copy("importView"));
    await vi.waitFor(() => expect(uploadFiles).toHaveBeenCalledOnce());
    nodes["#modal"]!.classList.add("hidden");
    const other = openAnotherView();
    upload.resolve([{ ok: true, frameId: "S1", filename: "plate.xlsx", artifactId: "s1-plate" }]);
    // The bytes went to the session still on screen, so its viewer opens there;
    // closing the modal is the dialog's to do, and the modal is not the dialog.
    await vi.waitFor(() => expect(presentViewer).toHaveBeenCalledWith(row));
    await flush();
    expect(nodes["#modal"]!.classList.contains("hidden")).toBe(false);
    expect(nodes["#modal-body"]!.children).toHaveLength(1);
    expect(nodes["#modal-body"]!.children[0]).toBe(other);
  });

  it("leaving while the file's bytes are still arriving sends nothing", async () => {
    await openImport();
    const { answer, calls } = holdRawRead();
    const bytes = deferred();
    nodes["#modal-body"]!.click(copy("importView"));
    answer.resolve({ ok: true, status: 200, blob: () => bytes.promise });
    await flush();
    navigate({ frameId: "S2" });
    expect(calls[0]!.signal!.aborted).toBe(true);
    // A body read that finishes anyway: the check after it still holds the line.
    bytes.resolve(new Blob(["bytes"]));
    await vi.waitFor(() => expect(shown()).toContain(copy("importTargetChanged")));
    expect(uploadFiles).not.toHaveBeenCalled();
  });

  it("browsing inside the dialog does not stop an import (it is not leaving)", async () => {
    vi.mocked(api).mockResolvedValueOnce(listing("", [{ name: "plate.xlsx", path: "plate.xlsx", kind: "file" }]));
    await openProjectFiles("p", "P");
    vi.mocked(api).mockRejectedValueOnce(Object.assign(new Error("no preview"), { code: "binary_preview" }));
    nodes["#modal-body"]!.click("plate.xlsx");
    await vi.waitFor(() => expect(shown()).toContain(copy("importView")));
    const { answer } = holdRawRead();
    nodes["#modal-body"]!.click(copy("importView"));
    vi.mocked(api).mockResolvedValueOnce(listing(""));
    nodes["#modal-body"]!.click(copy("back"));
    await vi.waitFor(() => expect(shown()).toContain(copy("empty")));
    const row = { id: "a-1", filename: "plate.xlsx" };
    vi.mocked(uploadFiles).mockResolvedValueOnce([{ ok: true, frameId: "S1", filename: "plate.xlsx", artifactId: "a-1" }]);
    vi.mocked(loadArtifacts).mockImplementationOnce(async (fid) => listFor(fid, [row]));
    answer.resolve(rawFile());
    await vi.waitFor(() => expect(presentViewer).toHaveBeenCalledWith(row));
  });

  it.each([
    [413, "project_file_too_large", () => copy("importTooLarge")],
    [404, "not_found", () => copy("importFailed", "Error: HTTP 404")],
  ])("a refused read (%i) says why, re-enables the button and sends nothing", async (status, code, text) => {
    await openImport();
    vi.stubGlobal("fetch", vi.fn(async () => ({ ok: false, status, json: async () => ({ error: "server text", code }) })));
    nodes["#modal-body"]!.click(copy("importView"));
    await vi.waitFor(() => expect(shown()).toContain(text()));
    expect(uploadFiles).not.toHaveBeenCalled();
    expect(importNode().disabled).toBe(false);
  });

  it("an upload the busy session never took says why, and the button works again", async () => {
    const previous = LANG;
    vi.unstubAllGlobals();
    await setLang("zh");
    stubDom();
    try {
      await openImport();
      vi.stubGlobal("fetch", vi.fn(async () => rawFile()));
      const error = refusal("trusted_capture_busy", 409, "session workspace is busy with another execution");
      vi.mocked(uploadFiles).mockResolvedValueOnce([{ ok: false, frameId: "S1", filename: "plate.xlsx", error }]);
      nodes["#modal-body"]!.click(copy("importView"));
      await vi.waitFor(() => expect(importNode().disabled).toBe(false));
      expect(shown()).toContain("无法导入这个文件：会话正忙，请等当前任务或后台任务结束后再试");
    } finally {
      vi.unstubAllGlobals();
      await setLang(previous);
      stubDom();
    }
  });

  it("refuses at the click when another project is open, without reading anything", async () => {
    await openImport();
    // The dialog for p stayed open while q's session was opened behind it.
    navigate({ frameId: "S3", projectId: "q" });
    const { calls } = holdRawRead();
    nodes["#modal-body"]!.click(copy("importView"));
    await vi.waitFor(() => expect(shown()).toContain(copy("importOpenProject", "P")));
    expect(calls).toEqual([]);
    expect(uploadFiles).not.toHaveBeenCalled();
    expect(importNode().disabled).toBe(false);
  });

  it("a further refusal rewrites the button's one status line instead of stacking another", async () => {
    await openImport();
    navigate({ frameId: "S3", projectId: "q" });
    const { calls } = holdRawRead();
    const statusLines = () => nodes["#modal-body"]!.all().filter((node) => node.attrs.role === "status").map((node) => node.textContent);
    for (let click = 0; click < 3; click += 1) {
      nodes["#modal-body"]!.click(copy("importView"));
      await vi.waitFor(() => expect(importNode().disabled).toBe(false));
    }
    expect(statusLines()).toEqual([copy("importOpenProject", "P")]);
    expect(calls).toEqual([]);
    // Another reason takes over that same line.
    navigate({ frameId: "S1", projectId: "p" });
    vi.stubGlobal("fetch", vi.fn(async () => ({ ok: false, status: 413, json: async () => ({ error: "server text", code: "project_file_too_large" }) })));
    nodes["#modal-body"]!.click(copy("importView"));
    await vi.waitFor(() => expect(statusLines()).toEqual([copy("importTooLarge")]));
    expect(uploadFiles).not.toHaveBeenCalled();
  });

  it("refuses on Home: no read, no new session, no upload", async () => {
    await realUploads();
    await openImport();
    // showDashboard: a new generation and no session; the project stays selected.
    navigate({ frameId: null });
    nodes["#workspace"]!.classList.add("hidden");
    const { requests } = stubDaemon((url) => (url.includes("raw=1") ? rawFile() : json({ id: "stray-session" })));
    nodes["#modal-body"]!.click(copy("importView"));
    await vi.waitFor(() => expect(shown()).toContain(copy("importOpenProject", "P")));
    await flush();
    expect(requests).toEqual([]);
    expect(composerAttachments()).toEqual([]);
  });

  it("with the real upload path, leaving during the read posts nothing and attaches nothing anywhere", async () => {
    await realUploads();
    await openImport();
    const answer = deferred();
    const { requests, uploads } = stubDaemon((url) => (url.includes("raw=1") ? answer.promise : json({ artifact_id: "a-x", filename: "plate.xlsx" })));
    nodes["#modal-body"]!.click(copy("importView"));
    navigate({ frameId: "S2" });
    answer.resolve(rawFile());
    await vi.waitFor(() => expect(shown()).toContain(copy("importTargetChanged")));
    await flush();
    expect(requests).toEqual([`GET ${RAW}`]);
    expect(uploads).toEqual([]);
    expect(composerAttachments()).toEqual([]);
  });

  it("once handed over, the upload keeps its destination and the next view opens no viewer", async () => {
    await openImport();
    const { answer } = holdRawRead();
    const upload = deferred();
    let boundTo: unknown = null;
    vi.mocked(uploadFiles).mockImplementationOnce(() => {
      boundTo = uploadTarget();
      return upload.promise as ReturnType<typeof uploadFiles>;
    });
    nodes["#modal-body"]!.click(copy("importView"));
    answer.resolve(rawFile());
    await vi.waitFor(() => expect(uploadFiles).toHaveBeenCalledOnce());
    expect(boundTo).toEqual({ frameId: "S1", projectId: "p" });
    navigate({ frameId: "S2" });
    // S2 has its own file of that name; ART-3 opened it.
    listFor("S2", [{ id: "s2-plate", filename: "plate.xlsx" }]);
    upload.resolve([{ ok: true, frameId: "S1", filename: "plate.xlsx", artifactId: "s1-plate" }]);
    await flush();
    expect(loadArtifacts).not.toHaveBeenCalled();
    expect(presentViewer).not.toHaveBeenCalled();
  });

  it("leaving and coming back while the upload runs opens no viewer either (A→B→A)", async () => {
    await openImport();
    vi.stubGlobal("fetch", vi.fn(async () => rawFile()));
    const upload = deferred();
    vi.mocked(uploadFiles).mockImplementationOnce(() => upload.promise as ReturnType<typeof uploadFiles>);
    nodes["#modal-body"]!.click(copy("importView"));
    await vi.waitFor(() => expect(uploadFiles).toHaveBeenCalledOnce());
    navigate({ frameId: "S2" });
    navigate({ frameId: "S1" });
    listFor("S1", [{ id: "s1-plate", filename: "plate.xlsx" }]);
    upload.resolve([{ ok: true, frameId: "S1", filename: "plate.xlsx", artifactId: "s1-plate" }]);
    await flush();
    expect(presentViewer).not.toHaveBeenCalled();
  });

  it("a busy session holds the upload; leaving meanwhile still sends it to the original session and opens nothing", async () => {
    await realUploads();
    await openImport();
    const wake = deferred();
    const original = { ...UPLOAD_TIMING };
    UPLOAD_TIMING.sleep = () => wake.promise as Promise<void>;
    const { uploads } = stubDaemon((url) => {
      if (url.includes("raw=1")) return rawFile();
      if (url.endsWith("/frames/S1/status")) return json({ running: false });
      return uploads.length === 1
        ? json({ error: "session workspace is busy", code: "trusted_capture_busy", status: 409 }, 409)
        : json({ artifact_id: "s1-plate", id: "s1-plate", filename: "plate.xlsx" });
    });
    try {
      nodes["#modal-body"]!.click(copy("importView"));
      await vi.waitFor(() => expect(uploads).toHaveLength(1));
      navigate({ frameId: "S2" });
      listFor("S2", [{ id: "s2-plate", filename: "plate.xlsx" }]);
      wake.resolve(undefined);
      await vi.waitFor(() => expect(uploads).toHaveLength(2));
      await flush();
      expect(uploads.map((body) => body.frame_id)).toEqual(["S1", "S1"]);
      expect(loadArtifacts).not.toHaveBeenCalled();
      expect(presentViewer).not.toHaveBeenCalled();
    } finally {
      Object.assign(UPLOAD_TIMING, original);
    }
  });

  it("freezes the destination uploadFiles binds, a project known only from the session's row included", async () => {
    project.value = null;
    sessions.value = [{ id: "S1", project_id: "p" }];
    await openImport();
    vi.stubGlobal("fetch", vi.fn(async () => rawFile()));
    let boundTo: unknown = null;
    vi.mocked(uploadFiles).mockImplementationOnce(async () => {
      boundTo = uploadTarget();
      return [{ ok: true, frameId: "S1", filename: "plate.xlsx", artifactId: "a-1" }];
    });
    const row = { id: "a-1", filename: "plate.xlsx" };
    vi.mocked(loadArtifacts).mockImplementationOnce(async (fid) => listFor(fid, [row]));
    nodes["#modal-body"]!.click(copy("importView"));
    await vi.waitFor(() => expect(presentViewer).toHaveBeenCalledWith(row));
    expect(boundTo).toEqual({ frameId: "S1", projectId: "p" });
  });

  it("a renamed copy opens by the Artifact id the upload returned", async () => {
    await openImport();
    const existing = { id: "a-1", filename: "plate.xlsx" };
    const renamed = { id: "a-2", filename: "plate-2.xlsx" };
    vi.stubGlobal("fetch", vi.fn(async () => rawFile()));
    vi.mocked(uploadFiles).mockResolvedValueOnce([{ ok: true, frameId: "S1", filename: "plate-2.xlsx", artifactId: "a-2" }]);
    vi.mocked(loadArtifacts).mockImplementationOnce(async (fid) => listFor(fid, [existing, renamed]));
    nodes["#modal-body"]!.click(copy("importView"));
    await vi.waitFor(() => expect(presentViewer).toHaveBeenCalledOnce());
    expect(presentViewer).toHaveBeenCalledWith(renamed);
    expect(loadArtifacts).toHaveBeenCalledWith("S1");
  });

  it("opens the renamed copy, not the existing file, when the answer did not say the stored name", async () => {
    await openImport();
    const existing = { id: "a-1", filename: "plate.xlsx" };
    const renamed = { id: "a-2", filename: "plate (1).xlsx" };
    vi.stubGlobal("fetch", vi.fn(async () => rawFile()));
    // uploadFiles falls back to the name it asked for when /uploads names no filename.
    vi.mocked(uploadFiles).mockResolvedValueOnce([{ ok: true, frameId: "S1", filename: "plate.xlsx", artifactId: "a-2" }]);
    vi.mocked(loadArtifacts).mockImplementationOnce(async (fid) => listFor(fid, [existing, renamed]));
    nodes["#modal-body"]!.click(copy("importView"));
    await vi.waitFor(() => expect(presentViewer).toHaveBeenCalledOnce());
    expect(presentViewer).toHaveBeenCalledWith(renamed);
  });

  it("opens nothing from a list that is not this session's", async () => {
    await openImport();
    // Another session's list is on screen, with a file of the stored name and
    // (the files grid's rule: trust only a list stamped for this session and
    // view) even a row with the very id.
    listFor("S9", [{ id: "s9-plate", filename: "plate-2.xlsx" }, { id: "a-2", filename: "elsewhere.xlsx" }]);
    vi.stubGlobal("fetch", vi.fn(async () => rawFile()));
    vi.mocked(uploadFiles).mockResolvedValueOnce([{ ok: true, frameId: "S1", filename: "plate-2.xlsx", artifactId: "a-2" }]);
    nodes["#modal-body"]!.click(copy("importView"));
    await vi.waitFor(() => expect(loadArtifacts).toHaveBeenCalledWith("S1"));
    await flush();
    expect(presentViewer).not.toHaveBeenCalled();
  });

  it("an empty project's first session: one creation, and the viewer opens only after that session has opened", async () => {
    await realUploads();
    currentId.value = null;
    await openImport();
    const sidebar = deferred();
    // The adoption: publish the new frame, refresh the sidebar, then open it.
    vi.stubGlobal("window", {
      loadSessions: () => sidebar.promise,
      openConversation: (fid: string) => {
        _openGen.value += 1;
        openedFrameId.value = fid;
      },
    });
    const { requests, uploads } = stubDaemon((url) => {
      if (url.includes("raw=1")) return rawFile();
      if (url.endsWith("/frames")) return json({ id: "F" });
      return json({ artifact_id: "a-new", id: "a-new", filename: "plate.xlsx" });
    });
    const row = { id: "a-new", filename: "plate.xlsx" };
    vi.mocked(loadArtifacts).mockImplementationOnce(async (fid) => listFor(fid, [row]));
    nodes["#modal-body"]!.click(copy("importView"));
    await vi.waitFor(() => expect(uploads).toHaveLength(1));
    await flush();
    expect(currentId.value).toBe("F");
    expect(presentViewer).not.toHaveBeenCalled();
    sidebar.resolve(undefined);
    await vi.waitFor(() => expect(presentViewer).toHaveBeenCalledWith(row));
    expect(requests.filter((request) => request === "POST /api/v1/frames")).toHaveLength(1);
    expect(uploads[0]!.frame_id).toBe("F");
  });

  it.each([
    ["stays there", false],
    ["leaves for another session and comes back (A→B→A)", true],
  ])("an empty project's first session, opened while the upload still runs: a viewer only when the person %s", async (_how, away) => {
    await realUploads();
    currentId.value = null;
    await openImport();
    // The adoption opens F at once; the upload's answer is held.
    vi.stubGlobal("window", {
      loadSessions: async () => undefined,
      openConversation: (fid: string) => {
        _openGen.value += 1;
        openedFrameId.value = fid;
      },
    });
    const stored = deferred();
    const { uploads } = stubDaemon((url) => {
      if (url.includes("raw=1")) return rawFile();
      if (url.endsWith("/frames")) return json({ id: "F" });
      return stored.promise;
    });
    const row = { id: "a-new", filename: "plate.xlsx" };
    vi.mocked(loadArtifacts).mockImplementation(async (fid) => listFor(fid, [row]));
    nodes["#modal-body"]!.click(copy("importView"));
    await vi.waitFor(() => expect(uploads).toHaveLength(1));
    await flush();
    expect(currentId.value).toBe("F");
    expect(openedFrameId.value).toBe("F");
    if (away) {
      // openConversation's own steps: a new view generation, then the session it opened.
      navigate({ frameId: "S2" });
      openedFrameId.value = "S2";
      navigate({ frameId: "F" });
      openedFrameId.value = "F";
    }
    stored.resolve(json({ artifact_id: "a-new", id: "a-new", filename: "plate.xlsx" }));
    await flush();
    expect(uploads.map((body) => body.frame_id)).toEqual(["F"]);
    expect(vi.mocked(presentViewer).mock.calls).toEqual(away ? [] : [[row]]);
  });
});

describe("project folder persistence", () => {
  it("lists the seeded example project in the switch menu in the UI language (I18N-2)", async () => {
    const previous = LANG;
    vi.unstubAllGlobals();
    await setLang("zh");
    stubDom();
    try {
      project.value = "A";
      projects.value = [
        { project_id: "A", name: "Research", folder_path: "" },
        { project_id: "proj_example", name: "Example project", folder_path: "" },
      ];
      renderProjMenu();
      const labels = nodes["#proj-menu"]!.children.filter((node) => node.className === "proj-item").flatMap((node) => node.texts());
      expect(labels).toContain("示例项目");
      expect(labels).not.toContain("Example project");
    } finally {
      vi.unstubAllGlobals();
      await setLang(previous);
      stubDom();
    }
  });

  it("opens local history from the bound project's menu", async () => {
    project.value = "A";
    projects.value = [{ project_id: "A", name: "Research", folder_path: "/research" }];
    vi.mocked(api).mockResolvedValueOnce({ directory: "/research/.openai4s", status: "pending", last_saved_at: null, sessions: [] });
    renderProjMenu();
    const entry = nodes["#proj-menu"]!.children.find((node) => node.className === "proj-item" && node.texts().includes(projectHistoryCopy("menu")));
    expect(entry).toBeDefined();
    entry!.onclick!();
    await vi.waitFor(() => expect(nodes["#modal-body"]!.texts()).toContain("/research/.openai4s"));
    expect(api).toHaveBeenCalledWith("/projects/A/history", undefined);
  });

  it("keeps A's conversation and folder when opening empty B fails to POST its first frame", async () => {
    currentId.value = "session-A";
    project.value = "A";
    projects.value = [
      { project_id: "A", name: "Project A", folder_path: "/folder-A" },
      { project_id: "B", name: "Project B", folder_path: "/folder-B" },
    ];
    binds.newSession = newSession;
    const fetch = vi.fn(async () => ({ ok: false, status: 503, text: async () => JSON.stringify({ error: "creation unavailable" }) }));
    vi.stubGlobal("fetch", fetch);
    await openProject("B");
    expect(fetch).toHaveBeenCalledExactlyOnceWith("/api/v1/frames", expect.objectContaining({ method: "POST" }));
    expect(currentId.value).toBe("session-A");
    expect(project.value).toBe("A");
    expect(nodes["#proj-folder-path"]!.textContent).toBe("/folder-A");
    expect(nodes["#proj-current"]!.textContent).toBe("Project A");
    expect(recoverConversation).toHaveBeenCalled();
  });

  it("passes the original chat's project into empty-project creation for failure recovery", async () => {
    currentId.value = "session-A";
    project.value = "A";
    await openProject("B");
    expect(binds.newSession).toHaveBeenCalledExactlyOnceWith("B", {
      restoreOnFailure: { frameId: "session-A", projectId: "A" },
      reuseEmpty: true,
    });
  });

  it.each([false, true])("restores A's chat and folder after the chosen project fails, including a superseded intermediate choice: %s", async (superseded) => {
    currentId.value = "session-A";
    project.value = "A";
    projects.value = [
      { project_id: "A", name: "Project A", folder_path: "/folder-A" },
      { project_id: "B", name: "Project B", folder_path: "/folder-B" },
      { project_id: "C", name: "Project C", folder_path: "/folder-C" },
    ];
    const old = deferred();
    let pending: Promise<void> | undefined;
    if (superseded) {
      vi.mocked(loadSessionsForScope).mockReturnValueOnce(old.promise as never);
      pending = openProject("B");
      await vi.waitFor(() => expect(project.value).toBe("B"));
    }
    const target = superseded ? "C" : "B";
    vi.mocked(loadSessionsForScope).mockResolvedValueOnce({ status: "error", rows: [] });
    vi.mocked(loadSessions).mockImplementation(async () => {
      expect(project.value).toBe("A");
      sessions.value = [{ id: "session-A", project_id: "A" }];
      folders.value = [{ folder_id: "folder-A" }];
      return { status: "loaded", rows: [{ id: "session-A", project_id: "A" }] };
    });
    renderProjMenu();
    nodes["#proj-menu"]!.children.find((node) => node.className === "proj-item" && node.texts().includes(`Project ${target}`))!.onclick!();
    await vi.waitFor(() => expect(recoverConversation).toHaveBeenCalled());
    expect(currentId.value).toBe("session-A");
    expect(project.value).toBe("A");
    expect(nodes["#proj-folder-path"]!.textContent).toBe("/folder-A");
    expect(nodes["#proj-current"]!.textContent).toBe("Project A");
    expect(folders.value).toEqual([{ folder_id: "folder-A" }]);
    expect(sessions.value).toEqual([{ id: "session-A", project_id: "A" }]);
    await vi.waitFor(() => expect(hint).toHaveBeenCalledWith(copy("projectOpenFailed", `Project ${target}`), true));
    // Recovery repaints the composer status, so the failure must be reported
    // after it rather than be cleared by it.
    const failure = vi.mocked(hint).mock.calls.findIndex(([text]) => text === copy("projectOpenFailed", `Project ${target}`));
    expect(vi.mocked(hint).mock.invocationCallOrder[failure]).toBeGreaterThan(
      Math.max(...vi.mocked(recoverConversation).mock.invocationCallOrder),
    );
    expect(binds.openConversation).not.toHaveBeenCalled();
    expect(binds.newSession).not.toHaveBeenCalled();
    if (pending) {
      old.resolve({ status: "loaded", rows: [{ id: "session-B", project_id: "B" }] });
      await pending;
      expect(project.value).toBe("A");
      expect(currentId.value).toBe("session-A");
    }
  });

  it("switches the conversation as well as the folder when another project is chosen from the menu", async () => {
    currentId.value = "session-A";
    project.value = "A";
    projects.value = [
      { project_id: "A", name: "Project A", folder_path: "/folder-A" },
      { project_id: "B", name: "Project B", folder_path: "/folder-B" },
    ];
    vi.mocked(loadSessionsForScope).mockResolvedValueOnce({ status: "loaded", rows: [{ id: "session-B", project_id: "B" }] } as never);
    renderProjMenu();
    const menuItem = nodes["#proj-menu"]!.children.find((node) => node.className === "proj-item" && node.texts().includes("Project B"));
    expect(menuItem).toBeDefined();
    menuItem!.onclick!();
    await vi.waitFor(() => expect(currentId.value).toBe("session-B"));
    expect(project.value).toBe("B");
    expect(binds.openConversation).toHaveBeenCalledWith("session-B", "B");
    expect(nodes["#proj-folder-path"]!.textContent).toBe("/folder-B");
    expect(binds.newSession).not.toHaveBeenCalled();
  });

  it("preserves the three-argument creation contract and accepts an optional folder", async () => {
    vi.mocked(api).mockImplementation(async () => { _openGen.value += 1; return { project_id: "p" }; });
    await createProject("Research", "Desc", "Context");
    expect(JSON.parse(String(vi.mocked(api).mock.calls[0]![1]!.body))).toEqual({ name: "Research", description: "Desc", context: "Context" });
    await createProject("Research", "Desc", "Context", " /research ");
    expect(JSON.parse(String(vi.mocked(api).mock.calls[1]![1]!.body)).folder_path).toBe("/research");
  });

  it.each(["/research", ""])("saves a selected folder or explicit detach: %s", async (folderPath) => {
    openProjectModal({ project_id: "p", name: "Research", folder_path: "/previous" });
    expect(nodes["#pm-folder"]!.value).toBe("/previous");
    nodes["#pm-folder"]!.value = folderPath;
    vi.mocked(api).mockResolvedValueOnce({ project_id: "p" });
    await submitProjectModal();
    const [url, request] = vi.mocked(api).mock.calls[0]!;
    expect(url).toBe("/projects/p");
    expect(request!.method).toBe("PATCH");
    expect(JSON.parse(String(request!.body)).folder_path).toBe(folderPath);
  });

  it("submits on Enter in the name field, but not while an IME is composing (UI-1)", async () => {
    openProjectModal({ project_id: "p", name: "Research", folder_path: "" });
    const press = (event: { key: string; isComposing?: boolean; keyCode?: number }) => {
      const preventDefault = vi.fn();
      nodes["#pm-name"]!.onkeydown!({ ...event, preventDefault });
      return preventDefault;
    };
    vi.mocked(api).mockResolvedValue({ project_id: "p" });

    // Confirming an IME candidate is not a submit (Safari reports it as 229).
    expect(press({ key: "Enter", isComposing: true })).not.toHaveBeenCalled();
    expect(press({ key: "Enter", keyCode: 229 })).not.toHaveBeenCalled();
    expect(press({ key: "a" })).not.toHaveBeenCalled();
    expect(api).not.toHaveBeenCalled();

    expect(press({ key: "Enter" })).toHaveBeenCalledOnce();
    await vi.waitFor(() => expect(api).toHaveBeenCalled());
    expect(vi.mocked(api).mock.calls[0]![0]).toBe("/projects/p");
  });

  it("shows a refused save inside the dialog instead of the composer hint", async () => {
    // The dashboard has no laid-out composer: the hint there is a 0x0 box, so
    // a folder outside the allowed roots made Create look like it did nothing.
    openProjectModal(null);
    nodes["#pm-folder"]!.value = "/private/tmp/screen";
    vi.mocked(api).mockRejectedValueOnce("project folders must be inside your home directory");
    await submitProjectModal();
    const box = nodes["#pm-error"]!;
    expect(box.textContent).toContain("project folders must be inside your home directory");
    expect(box.classList.contains("hidden")).toBe(false);
    expect(hint).not.toHaveBeenCalled();
    expect(nodes["#pm-create"]!.disabled).toBe(false);

    openProjectModal(null);
    expect(box.textContent).toBe("");
    expect(box.classList.contains("hidden")).toBe(true);
  });

  it("does not resend an unchanged folder, so a rename never revalidates it", async () => {
    openProjectModal({ project_id: "p", name: "Research", folder_path: "/unmounted" });
    nodes["#pm-name"]!.value = "Renamed";
    vi.mocked(api).mockResolvedValueOnce({ project_id: "p" });
    await submitProjectModal();
    const body = JSON.parse(String(vi.mocked(api).mock.calls[0]![1]!.body));
    expect(body.name).toBe("Renamed");
    expect(body).not.toHaveProperty("folder_path");
  });
});

// The server saves a linked project's local history once more before it deletes
// the project, and keeps the project when that fails. The dialog stays open
// then, and the reason went to the composer status line that it covers: Delete
// looked like a button that did nothing.
describe("deleting a project from its settings", () => {
  const dialog = () => nodes["#proj-modal"]!;
  const isOpen = () => !dialog().classList.contains("hidden");
  const reason = () => nodes["#pm-error"]!;
  const button = () => nodes["#pm-delete"]!;
  const other = () => refusal("conflict", 409, "another project deletion is in progress");
  const otherText = () => t("toast.deleteFailed", "Error: another project deletion is in progress");
  const unsaved = () => refusal(
    "project_history_save_failed",
    409,
    "Project history could not be saved; the project was retained. project folder not found",
  );
  /** The deletion, held until the test answers it. */
  function holdDeletion() {
    const answer = deferred();
    vi.mocked(api).mockReturnValueOnce(answer.promise);
    return { answer, deleting: deleteProject("p") };
  }

  beforeEach(() => {
    vi.mocked(showDashboard).mockClear();
    vi.mocked(showNotice).mockClear();
    project.value = "p";
    projects.value = [{ project_id: "p", name: "Research", folder_path: "/research" }];
    openProjectModal({ project_id: "p", name: "Research", folder_path: "/research" });
  });

  it("says why it was refused inside the dialog, which stays open", async () => {
    vi.mocked(api).mockRejectedValueOnce(other());
    await deleteProject("p");
    expect(api).toHaveBeenCalledExactlyOnceWith("/projects/p", { method: "DELETE" });
    expect(reason().textContent).toBe(otherText());
    expect(reason().classList.contains("hidden")).toBe(false);
    expect(isOpen()).toBe(true);
    expect(hint).not.toHaveBeenCalled();
    expect(showDashboard).not.toHaveBeenCalled();
  });

  // The text takes several lines, and pushed Save, which it asks for, below the
  // edge of a form that scrolls.
  it("scrolls to the buttons under the reason, then makes sure of the reason itself", async () => {
    const form = { scrollTop: 0, scrollHeight: 900 };
    Object.assign(reason(), { parentElement: form });
    let seenAt = -1;
    reason().scrollIntoView.mockImplementation(() => { seenAt = form.scrollTop; });
    vi.mocked(api).mockRejectedValueOnce(other());
    await deleteProject("p");
    expect(reason().scrollIntoView).toHaveBeenCalledExactlyOnceWith({ block: "nearest" });
    expect(seenAt).toBe(900);
  });

  // The folder may be gone, unreadable, too slow or at its history limit, so
  // the way out is to unlink it. "Clear the folder" would read as deleting the
  // research data in it.
  it.each([
    ["zh", ["本地历史没能存进项目文件夹", "删掉「项目文件夹」一栏里的路径", "文件夹里的文件都会保留"]],
    ["en", ["the local history could not be saved to the project folder", "remove the path from the “Project folder” field", "The files in the folder are kept"]],
  ] as const)("says how to delete when the local history cannot be saved (%s)", async (lang, says) => {
    const previous = LANG;
    vi.unstubAllGlobals();
    await setLang(lang);
    stubDom();
    try {
      vi.mocked(api).mockRejectedValueOnce(unsaved());
      await deleteProject("p");
      for (const part of [...says, "project folder not found"]) expect(reason().textContent).toContain(part);
    } finally {
      vi.unstubAllGlobals();
      await setLang(previous);
      stubDom();
    }
  });

  // Every deletion waits for the saves under way, so another project's folder
  // that does not answer refuses this one too: it has no path to remove.
  it("does not ask for a path to be removed when the project has no folder", async () => {
    projects.value = [{ project_id: "p", name: "Research", folder_path: null }, { project_id: "q", name: "Other", folder_path: "/slow" }];
    vi.mocked(api).mockRejectedValueOnce(unsaved());
    await deleteProject("p");
    expect(reason().textContent).toBe(t("toast.deleteFailed", String(unsaved())));
  });

  it("takes the last reason away, and takes no second click, while it tries again", async () => {
    vi.mocked(api).mockRejectedValueOnce(unsaved());
    await deleteProject("p");
    expect(button().disabled).toBe(false);
    const { answer, deleting } = holdDeletion();
    expect(reason().textContent).toBe("");
    expect(reason().classList.contains("hidden")).toBe(true);
    // A second request would be told "already in progress" while the first one works.
    expect(button().disabled).toBe(true);
    answer.reject(other());
    await deleting;
    expect(reason().textContent).toBe(otherText());
    expect(button().disabled).toBe(false);
  });

  it.each([
    ["back to the button when disabling it dropped the focus", "body", 1],
    ["not taken from the field the person moved to", "field", 0],
  ])("keyboard focus is given %s", async (_what, at, calls) => {
    const places: Record<string, Node> = { body: new Node("body"), field: nodes["#pm-folder"]! };
    const { answer, deleting } = holdDeletion();
    Object.assign(document, { body: places.body, activeElement: places[at] });
    answer.reject(other());
    await deleting;
    expect(button().focus).toHaveBeenCalledTimes(calls);
  });

  it.each([
    ["Escape, which only hides it", () => dialog().classList.add("hidden")],
    ["Cancel", () => closeProjectModal()],
  ])("reports a refusal on the status line after the dialog was closed with %s", async (_how, close) => {
    const { answer, deleting } = holdDeletion();
    close();
    answer.reject(other());
    await deleting;
    expect(hint).toHaveBeenCalledExactlyOnceWith(otherText(), true);
    expect(reason().textContent).toBe("");
    expect(button().focus).not.toHaveBeenCalled();
  });

  // Saving the history can take ten seconds, which is time enough to go home.
  it("reports a refusal in a dialog of its own on the start page, which hides the status line", async () => {
    const { answer, deleting } = holdDeletion();
    closeProjectModal();
    nodes["#workspace"]!.classList.add("hidden");
    const { hintRefusal: real } = await vi.importActual<typeof import("./chrome")>("./chrome");
    vi.mocked(hintRefusal).mockImplementationOnce(real);
    answer.reject(other());
    await deleting;
    expect(showNotice).toHaveBeenCalledExactlyOnceWith(otherText());
    expect(hint).not.toHaveBeenCalled();
  });

  it.each([
    ["another project's settings", { project_id: "q", name: "Other", folder_path: "" }],
    ["New project", null],
  ])("leaves %s alone when that was opened meanwhile", async (_what, next) => {
    const refused = holdDeletion();
    openProjectModal(next);
    refused.answer.reject(other());
    await refused.deleting;
    expect(reason().textContent).toBe("");
    expect(hint).toHaveBeenCalledExactlyOnceWith(otherText(), true);
    expect(isOpen()).toBe(true);

    openProjectModal({ project_id: "p", name: "Research", folder_path: "/research" });
    const deleted = holdDeletion();
    openProjectModal(next);
    deleted.answer.resolve({ ok: true });
    await deleted.deleting;
    expect(isOpen()).toBe(true);
    expect(showDashboard).toHaveBeenCalledOnce();
  });

  // The page goes home when the list of projects has been read again. A session
  // that was opened meanwhile stayed hidden behind the start page.
  it("stays with a session that was opened while the list was read again", async () => {
    const read = deferred();
    vi.mocked(loadProjects).mockImplementationOnce(async () => { await read.promise; });
    vi.mocked(api).mockResolvedValueOnce({ ok: true });
    const deleting = deleteProject("p");
    await vi.waitFor(() => expect(loadProjects).toHaveBeenCalled());
    beginNavigation();
    read.resolve(undefined);
    await deleting;
    expect(showDashboard).not.toHaveBeenCalled();
  });

  it("closes the dialog and says nothing once the project is deleted", async () => {
    vi.mocked(api).mockResolvedValueOnce({ ok: true });
    await deleteProject("p");
    expect(isOpen()).toBe(false);
    expect(reason().textContent).toBe("");
    expect(hint).not.toHaveBeenCalled();
    expect(showDashboard).toHaveBeenCalledOnce();
    // Every project's settings use this one button.
    expect(button().disabled).toBe(false);
  });
});
