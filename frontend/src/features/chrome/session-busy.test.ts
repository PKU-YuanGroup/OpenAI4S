import { describe, expect, it } from "vitest";
import { LANG, setLang } from "../../i18n/runtime";
import { ApiError } from "./api";
import { sessionBusy, sessionBusyText } from "./session-busy";

/** The gate's own answer: `_external_artifact_mutation` in `server/gateway.py`. */
const refusal = {
  error: "session workspace is busy with another execution",
  code: "trusted_capture_busy",
  status: 409,
  request_id: "r1",
};

describe("a change refused because the session is running", () => {
  it("is told by its status and code, whichever lane's error carries them", () => {
    expect(sessionBusy(new ApiError(refusal, 409))).toBe(true);
    // Every lane has an ApiError of its own; the Notebook throws a plain Error.
    expect(sessionBusy(Object.assign(new Error("busy"), { status: 409, code: "trusted_capture_busy" }))).toBe(true);
    for (const other of [
      new ApiError({ ...refusal, code: "session_busy" }, 409),
      new ApiError({ ...refusal, code: "trusted_capture_unavailable", status: 503 }, 503),
      new ApiError({ ...refusal, status: 500 }, 500),
      new TypeError("Failed to fetch"),
      "trusted_capture_busy",
      null,
      undefined,
    ]) {
      expect(sessionBusy(other)).toBe(false);
    }
  });

  it.each([
    ["zh", "会话正忙，请等当前任务或后台任务结束后再试"],
    ["en", "the session is busy; try again when the current run or background job finishes"],
  ] as const)("is explained in the page's language (%s)", async (lang, says) => {
    const before = LANG;
    try {
      await setLang(lang);
      expect(sessionBusyText(new ApiError(refusal, 409))).toBe(says);
    } finally {
      await setLang(before);
    }
  });

  it("says nothing about any other failure, which its own lane words", () => {
    expect(sessionBusyText(new ApiError({ error: "too large", request_id: "r2" }, 413))).toBeNull();
    expect(sessionBusyText(new TypeError("Failed to fetch"))).toBeNull();
  });
});
