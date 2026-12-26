import { afterEach, describe, expect, it, vi } from "vitest";

import { setBasePathForTests, withBase } from "../base-path";
import { auditWhen, loginUrl } from "../features/chrome/team";
import { fc } from "./fc";

/** Properties of the team workspace's chrome (`features/chrome/team.ts`). */

afterEach(() => {
  vi.unstubAllGlobals();
  setBasePathForTests(null);
});

describe("the team workspace", () => {
  /**
   * Rule: a signed-out page sends the person to the login page carrying the
   * app path and query they were on, so they come back to it; the home page
   * carries nothing. Under any base path the login page is the base's own.
   * Generalises: a6cf20e16
   */
  it("sends a signed-out page to the login page and back", async () => {
    const segment = fc.stringMatching(/^[a-z0-9_-]{1,8}$/);
    const appPath = fc
      .array(segment, { maxLength: 4 })
      .map((parts) => "/" + parts.join("/"));
    const search = fc.option(
      fc
        .array(fc.tuple(segment, segment), { minLength: 1, maxLength: 3 })
        .map((pairs) => "?" + pairs.map(([k, v]) => `${k}=${v}`).join("&")),
      { nil: "" },
    );
    await fc.assert(
      fc.property(
        fc.constantFrom("", "/bio", "/lab/a"),
        appPath,
        search,
        (base, path, query) => {
          setBasePathForTests(base);
          vi.stubGlobal("location", {
            pathname: withBase(path, base),
            search: query,
            replace: () => undefined,
          });
          const url = new URL(loginUrl(), "http://host");
          expect(url.pathname).toBe(base + "/login");
          const here = path + query;
          expect(url.searchParams.get("next")).toBe(here === "/" ? null : here);
        },
      ),
    );
  });

  /**
   * Rule: an audit row's time, epoch milliseconds sent as a number or as a
   * string of digits, reads as that instant -- the same either way, and never
   * "Invalid Date".
   * Generalises: 24b6924fa
   */
  it("reads an audit time in milliseconds as that instant", async () => {
    await fc.assert(
      fc.property(fc.integer({ min: 0, max: 4_102_444_800_000 }), (ms) => {
        const shown = auditWhen(ms);
        expect(shown).not.toBe("Invalid Date");
        expect(auditWhen(String(ms))).toBe(shown);
        expect(auditWhen(` ${ms} `)).toBe(shown);
        expect(shown).toBe(new Date(ms).toLocaleString());
      }),
    );
  });
});
