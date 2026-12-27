/**
 * Session-menu actions keep the sidebar directory truthful: a folder made by
 * "New folder and move" is listed, and deleting the open session never
 * reopens it, even when the list refresh after the delete fails, and leaves
 * whatever was opened meanwhile.
 */

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("./api", () => ({ api: vi.fn(), apiErrorText: String, API: "/api/v1", ApiError: Error }));
vi.mock("./chrome", () => ({ hint: vi.fn(), dropHint: vi.fn(), openMenu: vi.fn(), ensureActivateKeys: vi.fn() }));
vi.mock("./conversation", () => ({ openConversation: vi.fn(), resumeWatch: vi.fn() }));
vi.mock("../chrome/dialog", () => ({ askConfirm: vi.fn(), askText: vi.fn(), showNotice: vi.fn() }));

import { t } from "../../i18n";
import { _foldersFor, _sessionScope, _titleName, currentId, folders, project, sessions } from "../../stores/session";
import { resetStoreFields } from "../../stores/signal-field";
import { deleteSession, moveToFolderAt } from "./actions";
import { api } from "./api";
import { askText } from "../chrome/dialog";
import { openMenu, type MenuItem } from "./chrome";
import { openConversation } from "./conversation";

beforeEach(() => {
  resetStoreFields();
  vi.mocked(api).mockReset();
  vi.mocked(openMenu).mockReset();
  vi.mocked(openConversation).mockReset();
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("New folder and move", () => {
  it("lists the new folder instead of answering the refresh from the cached folders", async () => {
    // The sidebar has already read project P: its sessions and its folders.
    project.value = "P";
    _sessionScope.value = "P";
    sessions.value = [{ id: "f", project_id: "P" }];
    folders.value = [{ folder_id: "old", name: "Old" }];
    _foldersFor.value = "P";
    let serverFolders = [{ folder_id: "old", name: "Old" }];
    vi.mocked(api).mockImplementation(async (path: string, init?: RequestInit) => {
      if (path === "/projects/P/folders" && init?.method === "POST") {
        serverFolders = [...serverFolders, { folder_id: "new", name: "Lab" }];
        return { folder_id: "new" };
      }
      if (path === "/projects/P/folders") return { folders: serverFolders };
      if (path === "/frames/f/folder") return { ok: true };
      if (path.startsWith("/frames?")) return { frames: [{ id: "f", project_id: "P", folder_id: "new" }], has_more: false };
      throw new Error(`unexpected request: ${path}`);
    });
    vi.mocked(askText).mockResolvedValue("Lab");

    moveToFolderAt({} as Element, "f");
    const items = vi.mocked(openMenu).mock.calls[0]![1] as MenuItem[];
    const create = items.find((item) => item.label === t("moveFolder.newFolderAndMove"));
    await create!.onClick!();

    expect((folders.value as Array<{ folder_id: string }>).map((row) => row.folder_id)).toEqual(["old", "new"]);
  });
});

describe("deleting the open session while the list refresh fails", () => {
  function deleteWithFailedRefresh(rows: Array<{ id: string; project_id: string }>) {
    project.value = "P";
    _sessionScope.value = "P";
    currentId.value = "f";
    sessions.value = rows;
    vi.mocked(api).mockImplementation(async (path: string, init?: RequestInit) => {
      if (path === "/frames/f" && init?.method === "DELETE") return { ok: true };
      throw new Error("daemon restarting");
    });
    return deleteSession("f");
  }

  it("opens another session, never the one it just deleted", async () => {
    await deleteWithFailedRefresh([{ id: "f", project_id: "P" }, { id: "q", project_id: "Q" }, { id: "g", project_id: "P" }]);
    expect(openConversation).toHaveBeenCalledExactlyOnceWith("g", "P"); // of the project that is open
    expect((sessions.value as Array<{ id: string }>).map((row) => row.id)).toEqual(["q", "g"]);
  });

  it("clears the conversation when the deleted session was the only one", async () => {
    _titleName.value = "Assay";
    await deleteWithFailedRefresh([{ id: "f", project_id: "P" }]);
    expect(openConversation).not.toHaveBeenCalled();
    expect(currentId.value).toBeNull();
    expect(_titleName.value).toBe(t("conv.title.default")); // what the title goes back to when it is edited
  });
});

describe("deleting the open session", () => {
  // The page moved on when the list had been read again: until then the deleted
  // session stood there with a message box that could be used, and whoever had
  // opened a session, or gone to the start page, was taken away from it.
  it.each([
    ["another session", "h"],
    ["the start page", null],
  ])("leaves it at once, and stays with %s that was opened while the list was read again", async (_what, opened) => {
    project.value = "P";
    _sessionScope.value = "P";
    currentId.value = "f";
    sessions.value = ["f", "g", "h"].map((id) => ({ id, project_id: "P" }));
    let answer!: () => void;
    const listed = new Promise<void>((resolve) => { answer = resolve; });
    vi.mocked(api).mockImplementation(async (path: string, init?: RequestInit) => {
      if (path.startsWith("/frames/f") && init?.method === "DELETE") return { ok: true };
      if (path === "/projects/P/folders") return { folders: [] };
      if (!path.startsWith("/frames?")) throw new Error(`unexpected request: ${path}`);
      await listed;
      return { frames: [{ id: "g", project_id: "P" }, { id: "h", project_id: "P" }], has_more: false };
    });
    const deleting = deleteSession("f");
    await vi.waitFor(() => expect(vi.mocked(api).mock.calls.some(([path]) => path.startsWith("/frames?"))).toBe(true));
    expect(openConversation).toHaveBeenCalledExactlyOnceWith("g", "P");
    currentId.value = opened;
    answer();
    await deleting;
    expect((sessions.value as Array<{ id: string }>).map((row) => row.id)).toEqual(["g", "h"]);
    expect(openConversation).toHaveBeenCalledTimes(1);
    expect(currentId.value).toBe(opened);
  });
});
