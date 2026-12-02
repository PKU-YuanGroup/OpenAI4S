/**
 * R1-UIC-1: on a sub-agent's read-only page (H-74) the header's session menu
 * offered Rename, Pin, Request review, Run location, Duplicate, Move to
 * folder and Delete -- every one of them acting on the child. It now offers
 * the two exports only; any other session keeps its full menu.
 */
import { beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("./chrome", () => ({ hint: vi.fn(), openMenu: vi.fn(), ensureActivateKeys: vi.fn() }));
vi.mock("./conversation", () => ({ openConversation: vi.fn(), resumeWatch: vi.fn() }));
vi.mock("./compute", () => ({ openRunLocationDialog: vi.fn() }));
vi.mock("./messages", () => ({ fetchRecentMessages: vi.fn(), fetchAllMessages: vi.fn() }));
vi.mock("../automode", () => ({ autoModeMenuItem: () => ({ node: {} }), beginAutoModeStatusRead: vi.fn() }));
const page = vi.hoisted(() => ({ child: "f-child" }));
vi.mock("./subagent", () => ({ subagentPageShown: (fid: string) => fid === page.child }));

import { setLang, t } from "../../i18n";
import { currentId, sessions } from "../../stores/session";
import { resetStoreFields } from "../../stores/signal-field";
import { sessionMenu } from "./actions";
import { openMenu, type MenuItem } from "./chrome";

function labels(fid: string): string[] {
  vi.mocked(openMenu).mockClear();
  sessionMenu({} as Element, fid);
  return (vi.mocked(openMenu).mock.calls[0]![1] as MenuItem[]).map((item) => String(item.label || ""));
}

beforeEach(async () => {
  await setLang("en");
  resetStoreFields();
  vi.mocked(openMenu).mockReset();
});

describe("the session menu on a sub-agent's page (R1-UIC-1)", () => {
  it("offers the exports and nothing that writes to the child", () => {
    currentId.value = "f-child";
    sessions.value = [];
    expect(labels("f-child")).toEqual([t("sessionMenu.exportMarkdown"), t("sessionMenu.downloadArtifacts")]);
  });

  it("keeps the whole menu for an ordinary session", () => {
    currentId.value = "f-root";
    sessions.value = [{ id: "f-root", name: "Power study" }];
    const all = labels("f-root");
    for (const key of ["folder.menu.rename", "sessionMenu.duplicate", "common.delete", "compute.menu.runLocation"]) {
      expect(all).toContain(t(key));
    }
  });
});
