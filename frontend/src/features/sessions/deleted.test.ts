import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const hint = vi.fn();
vi.mock("./chrome", () => ({ hintThroughReread: (...args: unknown[]) => hint(...args) }));

import { currentId, project, sessions } from "../../stores/session";
import { resetStoreFields } from "../../stores/signal-field";
import { teamUser } from "../chrome/team-identity";
import { onEvent, resetWsHandlers } from "../ws/registry";
import { clearWsDebouncers, registerBuiltinHandlers, setLoadSessionsImpl } from "../ws/handlers";
import { expectOwnDeletion, forgetOwnDeletion, leaveDeletedSession, sessionDeletedElsewhereText } from "./deleted";

/** Let the handler's async leave run to its notice. */
async function settle(): Promise<void> {
  for (let i = 0; i < 5; i += 1) await Promise.resolve();
}

describe("SYNC-17: a session deleted in another tab", () => {
  let open: ReturnType<typeof vi.fn>;

  beforeEach(() => {
    resetStoreFields();
    resetWsHandlers();
    registerBuiltinHandlers();
    setLoadSessionsImpl(vi.fn());
    hint.mockReset();
    // As the real one does with a session that is gone: none is open then.
    open = vi.fn(async () => { currentId.value = null; });
    vi.stubGlobal("openConversation", open);
    project.value = "p";
    currentId.value = "f-open";
    sessions.value = [{ id: "f-open", project_id: "p" }, { id: "f-other", project_id: "p" }];
  });

  afterEach(() => {
    clearWsDebouncers();
    setLoadSessionsImpl(null);
    resetWsHandlers();
    vi.unstubAllGlobals();
    forgetOwnDeletion("f-open");
    forgetOwnDeletion("p");
  });

  it("leaves the session on screen and says why", async () => {
    onEvent({ type: "session_status", frame_id: "f-open", project_id: "p", status: "deleted" });
    await settle();
    // Re-opened as one that is gone, so it lands on the not-found view, and
    // out of the list, which that open draws (messages/open.ts).
    expect(open).toHaveBeenCalledWith("f-open", "p", { gone: true });
    expect((sessions.value as Array<{ id: string }>).map((row) => row.id)).toEqual(["f-other"]);
    expect(hint).toHaveBeenCalledWith(sessionDeletedElsewhereText, true, null);
  });

  it("does not say so to a member of a team when the session is only not found any more", async () => {
    // Its owner may keep it private now. The view that it lands on names both.
    teamUser.value = { username: "bob", role: "member" };
    try {
      await leaveDeletedSession("f-open", "p", false);
      expect(open).toHaveBeenCalledTimes(1);
      expect(hint).not.toHaveBeenCalled();
    } finally {
      teamUser.value = null;
    }
    currentId.value = "f-open";
    await leaveDeletedSession("f-open", "p", false);
    expect(hint).toHaveBeenCalledTimes(1);
  });

  it("leaves a session this tab is not showing alone", async () => {
    onEvent({ type: "session_status", frame_id: "f-other", project_id: "p", status: "deleted" });
    await settle();
    expect(open).not.toHaveBeenCalled();
    expect(hint).not.toHaveBeenCalled();
  });

  it("does not call this tab's own deletion one made elsewhere", async () => {
    expectOwnDeletion("f-open");
    onEvent({ type: "session_status", frame_id: "f-open", project_id: "p", status: "deleted" });
    await settle();
    expect(open).not.toHaveBeenCalled();
    expect(hint).not.toHaveBeenCalled();
  });

  it("keeps the notice off once the user has moved on", async () => {
    open.mockImplementation(async () => {
      currentId.value = "f-other";
    });
    onEvent({ type: "session_status", frame_id: "f-open", project_id: "p", status: "deleted" });
    await settle();
    expect(hint).not.toHaveBeenCalled();
  });

  // Deleting a project says so for each of its sessions.
  it("does not call this tab's own deletion of the project one made elsewhere, however many sessions it had", async () => {
    expectOwnDeletion("p");
    for (const frame_id of ["f-other", "f-open", "f-open"]) {
      onEvent({ type: "session_status", frame_id, project_id: "p", status: "deleted" });
    }
    await settle();
    expect(open).not.toHaveBeenCalled();
    expect(hint).not.toHaveBeenCalled();
    // A deletion that was refused is over: another tab may still delete it.
    forgetOwnDeletion("p");
    onEvent({ type: "session_status", frame_id: "f-open", project_id: "p", status: "deleted" });
    await settle();
    expect(open).toHaveBeenCalledTimes(1);
  });
});
