import { afterAll, afterEach, describe, expect, it } from "vitest";

import { setLang } from "../i18n/runtime";
import { ApiError, setExecutionFetch } from "../features/execution/api";
import { recoveryActionWords, restoreBranchKernel } from "../features/execution/branch";
import { forkErrorDisplay, presentForkError } from "../features/execution/conflict";
import { reviewRefusalText } from "../features/send/review-copy";
import { ApiError as SessionApiError } from "../features/sessions/api";
import { projectFolderErrorText } from "../features/sessions/project-files";
import { fc } from "./fc";

const LANGS = ["en", "zh"] as const;

afterAll(async () => {
  await setLang("en");
});

afterEach(() => {
  setExecutionFetch(null);
});

/** The codes a branch, fork or recovery route answers with that the app words itself. */
const WORDED_CODES = ["branch_not_found", "session_busy", "not_a_session_root", "not_found"];
const codeArb = fc.oneof(
  fc.constantFrom(...WORDED_CODES, "conflict", "bad_request", "forbidden", ""),
  fc.stringMatching(/^[a-z]{1,8}(?:_[a-z]{1,8}){0,2}$/),
);
const statusArb = fc.constantFrom(400, 403, 404, 409, 410, 422, 500, 502, 503);
/**
 * The server's English sentence, carrying a token no localized text can hold,
 * so "the reader saw the server's words" is a substring test.
 */
const serverSentenceArb = fc
  .tuple(
    fc.constantFrom(
      "checkpoint not found",
      "Internal server error",
      "session is busy",
      "frame not found",
      "branch is not active",
      "bad request",
    ),
    fc.stringMatching(/^[a-z0-9]{8}$/),
  )
  .map(([sentence, token]) => ({ text: `${sentence} srv${token}`, token: `srv${token}` }));

/** Whether the app has its own words for this refusal: a known code, a 404 or a 5xx. */
function worded(code: string, status: number): boolean {
  return WORDED_CODES.includes(code) || status === 404 || status >= 500;
}

describe("a refused branch, fork, recovery or folder action", () => {
  // Rule: a branch, fork or recovery action refused with a code or status the
  // app knows (a known code, a 404, a 5xx) is said in the UI language and
  // never quotes the server's English; a fork's 409 conflict or 400 keeps the
  // server's sentence, as does a refusal the app has no words for.
  // Generalises: 74345a83a, 1863a7baa
  it("is said by its code in the UI language, keeping only what it cannot word", async () => {
    for (const lang of LANGS) {
      await setLang(lang);
      await fc.assert(
        fc.asyncProperty(codeArb, statusArb, serverSentenceArb, async (code, status, server) => {
          const body = { code, error: server.text };
          // A fork from a cell or a message.
          const fork = forkErrorDisplay(presentForkError(new ApiError(body, status)));
          const keepsServer = status === 409 || status === 400 || code === "conflict" || !worded(code, status);
          if (keepsServer) expect(fork).toContain(server.token);
          else {
            expect(fork).not.toContain(server.token);
            if (lang === "zh") expect(fork).not.toMatch(/[A-Za-z]/);
          }
          // "Restart kernel and restore", refused before it produced a report.
          setExecutionFetch(async () => new Response(JSON.stringify(body), { status }));
          const outcome = await restoreBranchKernel("f-1", "b-1");
          expect(outcome.status).toBe("failed");
          const said = String((outcome as { message?: unknown }).message);
          if (worded(code, status)) {
            expect(said).not.toContain(server.token);
            if (lang === "zh") expect(said).not.toMatch(/[A-Za-z]/);
          } else expect(said).toContain(server.token);
        }),
      );
    }
  });

  // Rule: a recovery action that cannot run says why in the UI language,
  // grouped by what the reader can do; the server's reason is never printed.
  // Generalises: 62da510a5
  it("names why a recovery action cannot run without printing the server's reason", async () => {
    const reasonArb = fc
      .tuple(
        fc.constantFrom(
          "restore already running",
          "kernel already active",
          "last restore is not partial or failed",
          "a workspace revert must finish first",
          "no checkpoint exists for this branch",
          "checkpoint has an invalid python bootstrap manifest",
          "something else entirely",
          "",
        ),
        fc.stringMatching(/^[a-z0-9]{8}$/),
      )
      .map(([reason, token]) => ({ text: `${reason} srv${token}`, token: `srv${token}` }));
    for (const lang of LANGS) {
      await setLang(lang);
      await fc.assert(
        fc.property(fc.constantFrom("restore", "retry", "restart_fresh"), fc.boolean(), reasonArb, (id, enabled, reason) => {
          const words = recoveryActionWords({ id, enabled, reason: reason.text });
          expect(words).not.toBe("");
          expect(words).not.toContain(reason.token);
          if (!enabled && lang === "zh") expect(words).not.toMatch(/[A-Za-z]/);
        }),
      );
    }
  });

  // Rule: a review refusal and a refused project folder whose code the app
  // knows are said in the reader's language, the same words whatever the
  // server wrote; one it does not know keeps the server's sentence.
  // Generalises: dd3f3d89e, fbc6fef90
  it("says a known review or folder refusal in the reader's language", async () => {
    const reviewCodeArb = fc.constantFrom("review_nothing_to_review", "review_busy", "conflict", "");
    const folderArb = fc.oneof(
      fc.record({
        code: fc.constantFrom(
          "project_folder_outside_roots",
          "project_folder_overlap",
          "project_folder_history",
          "local_project_folders_only",
          "project_path_denied",
        ),
        status: fc.constantFrom(400, 403, 409),
      }),
      fc.record({ code: fc.constant("project_folder"), status: fc.constantFrom(400, 403, 404, 409, 500) }),
      fc.record({ code: fc.constantFrom("bad_request", "", "project_missing"), status: fc.constantFrom(400, 404, 500) }),
    );
    const said: Record<string, Record<string, string>> = { en: {}, zh: {} };
    for (const lang of LANGS) {
      await setLang(lang);
      await fc.assert(
        fc.property(reviewCodeArb, folderArb, serverSentenceArb, (reviewCode, folder, server) => {
          const review = reviewRefusalText(new SessionApiError({ code: reviewCode, error: server.text }, 409));
          const reviewKnown = reviewCode === "review_nothing_to_review";
          expect(review.includes(server.token)).toBe(!reviewKnown);
          const refusal = new SessionApiError({ code: folder.code, error: server.text }, folder.status);
          const text = projectFolderErrorText(refusal);
          const folderKnown =
            folder.code === "project_folder"
              ? [400, 403, 404].includes(folder.status)
              : folder.code.startsWith("project_folder_") || ["local_project_folders_only", "project_path_denied"].includes(folder.code);
          expect(text.includes(server.token)).toBe(!folderKnown);
          if (reviewKnown) said[lang]![reviewCode] = review;
          if (folderKnown) said[lang]![`${folder.code}:${folder.status}`] = text;
        }),
      );
    }
    // The same refusal reads differently in the two languages: it was localized.
    for (const key of Object.keys(said.en!)) {
      if (said.zh![key] !== undefined) expect(said.zh![key]).not.toBe(said.en![key]);
    }
  });
});
