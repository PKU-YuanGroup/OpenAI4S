import { afterEach, describe, expect, it } from "vitest";
import { LANG, setLang } from "../../i18n/runtime";
import { ApiError } from "./api";
import { queueRefusalText } from "./queue-refusal";

/** What `_session_execution` in `server/gateway.py` answers a request that never got its turn. */
const cancelled = {
  error: "this was cancelled before it began, for example because the kernel was stopped",
  code: "execution_cancelled",
  status: 409,
  request_id: "r1",
};
const switched = {
  error: "the session switched to another branch while this waited; try again",
  code: "branch_changed",
  status: 409,
  request_id: "r2",
};

describe("a request that was refused before it got its turn", () => {
  const before = LANG;
  afterEach(() => setLang(before));

  it("says that nothing was done, why, and what to do, in the page's language", async () => {
    await setLang("zh");
    expect(queueRefusalText(new ApiError(cancelled, 409))).toBe(
      "还没轮到这次操作，它就被取消了（例如因为内核被停止），所以没有执行。需要的话请再试一次。",
    );
    expect(queueRefusalText(new ApiError(switched, 409))).toBe(
      "还没轮到这次操作，会话就切换到了另一个分支，所以没有执行。请先确认当前分支，需要的话再试一次。",
    );
    await setLang("en");
    expect(queueRefusalText(new ApiError(cancelled, 409))).toBe(
      "this was cancelled before it got its turn, for example because the kernel was stopped, so nothing was done. Try again if you still want it.",
    );
    expect(queueRefusalText(new ApiError(switched, 409))).toBe(
      "the session switched to another branch before this got its turn, so nothing was done. Check which branch is open, then try again if you still want it.",
    );
  });

  it("is told by the code, whichever lane's error carries it", () => {
    // The Notebook throws a plain Error; the receipt of a manual Cell has only the code.
    expect(queueRefusalText(Object.assign(new Error("x"), { status: 409, code: "branch_changed" }))).not.toBe("");
    expect(queueRefusalText({ code: "execution_cancelled" })).not.toBe("");
  });

  it("says nothing about any other failure, which its own lane words", () => {
    for (const other of [
      new ApiError({ error: "session is busy", code: "session_busy" }, 409),
      new ApiError({ error: "Internal server error", code: "internal_error" }, 500),
      new ApiError(null, 502),
      new TypeError("Failed to fetch"),
      "branch_changed",
      null,
      undefined,
    ]) {
      expect(queueRefusalText(other)).toBe("");
    }
  });
});
