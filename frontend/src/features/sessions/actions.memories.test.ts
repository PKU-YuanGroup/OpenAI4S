/**
 * Item 2: a session package leaves out the text of memories from outside the
 * session's project, as a share does. The session menu keeps that default
 * under its usual item and offers every memory's text under a second one,
 * which says what it adds.
 */
import { beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("./chrome", () => ({ hint: vi.fn(), openMenu: vi.fn(), ensureActivateKeys: vi.fn() }));
vi.mock("./conversation", () => ({ openConversation: vi.fn(), resumeWatch: vi.fn() }));
vi.mock("./compute", () => ({ openRunLocationDialog: vi.fn() }));
vi.mock("./messages", () => ({ fetchRecentMessages: vi.fn(), fetchAllMessages: vi.fn() }));
vi.mock("../automode", () => ({ autoModeMenuItem: () => ({ node: {} }), beginAutoModeStatusRead: vi.fn() }));
vi.mock("./package", async (importOriginal) => ({
  ...(await importOriginal<typeof import("./package")>()),
  exportSessionPackage: vi.fn(async () => undefined),
}));

import { setLang, t } from "../../i18n";
import { currentId, sessions } from "../../stores/session";
import { resetStoreFields } from "../../stores/signal-field";
import { sessionMenu } from "./actions";
import { openMenu, type MenuItem } from "./chrome";
import { exportSessionPackage, packageT } from "./package";

function items(fid: string): MenuItem[] {
  vi.mocked(openMenu).mockClear();
  sessionMenu({} as Element, fid);
  return vi.mocked(openMenu).mock.calls[0]![1] as MenuItem[];
}

beforeEach(async () => {
  await setLang("en");
  resetStoreFields();
  vi.mocked(openMenu).mockReset();
  vi.mocked(exportSessionPackage).mockClear();
});

describe("exporting a session package (item 2)", () => {
  it("keeps the default export and offers every memory's text as its own item", () => {
    currentId.value = "f-root";
    sessions.value = [{ id: "f-root", name: "Power study" }];
    const menu = items("f-root");
    const labels = menu.map((item) => String(item.label || ""));
    const plain = labels.indexOf(t("sessionPackage.export"));
    const all = labels.indexOf(packageT("exportAllMemories"));

    expect(plain).toBeGreaterThanOrEqual(0);
    expect(all).toBe(plain + 1);
    expect(menu[all]!.desc).toBe(packageT("exportAllMemoriesDesc"));

    menu[plain]!.onClick!();
    menu[all]!.onClick!();
    expect(vi.mocked(exportSessionPackage).mock.calls).toEqual([
      ["f-root", "Power study", false],
      ["f-root", "Power study", true],
    ]);
  });

  it("names the item in both languages", async () => {
    await setLang("zh");
    expect(packageT("exportAllMemories")).toBe("导出会话包（含全部记忆）");
    await setLang("en");
    expect(packageT("exportAllMemories")).toBe("Export session package with all memories");
  });
});
