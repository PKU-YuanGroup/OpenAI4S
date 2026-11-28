import { beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("./ui", () => ({ presentViewer: vi.fn(), applyArtifactDeepLink: vi.fn() }));

import { artifacts, dockArtifact } from "../../stores/artifacts";
import { setArtifactsFetch } from "./api";
import { jsonResponse } from "./http-stub";
import { answerVersionNote } from "./state";
import { resetStoreFields } from "../../stores/signal-field";
import {
  bindArtifactLinks,
  linkedArtifact,
  linkedArtifactVersion,
  openLinkedArtifact,
  resetArtifactLinkBinding,
  versionAtAnswer,
} from "./links";
import { applyArtifactDeepLink, presentViewer } from "./ui";

const REPORT = { id: "a-bc112472a980", filename: "report.md", content_type: "text/markdown" };

/** A click whose target sits inside `selector`-matching markup, or outside it. */
function click(href: string | null, extra: Record<string, unknown> = {}, text = "") {
  const anchor = href === null ? null : { getAttribute: (name: string) => (name === "href" ? href : null), textContent: text };
  return {
    altKey: false,
    button: 0,
    ctrlKey: false,
    defaultPrevented: false,
    metaKey: false,
    shiftKey: false,
    preventDefault: vi.fn(),
    target: { closest: (selector: string) => (selector === ".md a[href]" ? anchor : null) },
    ...extra,
  } as unknown as MouseEvent;
}

beforeEach(() => {
  resetStoreFields();
  resetArtifactLinkBinding();
  vi.mocked(presentViewer).mockClear();
  vi.mocked(applyArtifactDeepLink).mockClear();
  artifacts.value = [REPORT];
});

describe("artifact links in rendered markdown", () => {
  it("opens the session's Artifact in the Viewer instead of leaving for its raw bytes", () => {
    const event = click("/api/v1/artifacts/a-bc112472a980");
    expect(openLinkedArtifact(event)).toBe(true);
    expect(event.preventDefault).toHaveBeenCalledTimes(1);
    expect(presentViewer).toHaveBeenCalledWith(REPORT);
  });

  it.each([
    ["a modified click", "/api/v1/artifacts/a-bc112472a980", { metaKey: true }],
    ["a ctrl click", "/api/v1/artifacts/a-bc112472a980", { ctrlKey: true }],
    ["a middle click", "/api/v1/artifacts/a-bc112472a980", { button: 1 }],
    ["an Artifact of another session", "/api/v1/artifacts/a-elsewhere", {}],
    ["an exact version no session row names", "/api/v1/artifacts/versions/v-1", {}],
    ["a cache-busted read", "/api/v1/artifacts/a-bc112472a980?_=3", {}],
    ["an external link", "https://doi.org/10.1056/NEJMoa2105281", {}],
    ["a link outside rendered markdown", null, {}],
  ])("leaves %s to the browser", (_name, href, extra) => {
    const event = click(href, extra);
    expect(openLinkedArtifact(event)).toBe(false);
    expect(event.preventDefault).not.toHaveBeenCalled();
    expect(presentViewer).not.toHaveBeenCalled();
    expect(applyArtifactDeepLink).not.toHaveBeenCalled();
  });

  // P1-2: a completion links the exact version its turn produced.
  describe("exact completion links", () => {
    const HEAD = { ...REPORT, version_id: "version/报告 1?#", latest_version_id: "version/报告 1?#" };
    const exactHref = (vid: string) => `/api/v1/artifacts/versions/${encodeURIComponent(vid)}`;

    it("opens the head version pinned, so the tab stays on it after the file moves on", () => {
      artifacts.value = [HEAD];
      const event = click(exactHref(HEAD.version_id), {}, "anything");
      expect(openLinkedArtifact(event)).toBe(true);
      expect(event.preventDefault).toHaveBeenCalledTimes(1);
      expect(presentViewer).toHaveBeenCalledWith({ ...HEAD, version_id: HEAD.version_id, _exactVersion: true });
      expect(applyArtifactDeepLink).not.toHaveBeenCalled();
    });

    it("finds an older version's Artifact by the link's filename and asks for that exact version", () => {
      artifacts.value = [{ ...HEAD, version_id: "v-2", latest_version_id: "v-2" }];
      const event = click(exactHref("v-1"), {}, " report.md ");
      expect(openLinkedArtifact(event)).toBe(true);
      expect(applyArtifactDeepLink).toHaveBeenCalledWith(
        { artifactId: REPORT.id, versionId: "v-1" },
        expect.objectContaining({ id: REPORT.id }),
      );
      expect(presentViewer).not.toHaveBeenCalled();
    });

    it.each([
      ["a modified click", { metaKey: true }, "report.md"],
      ["a middle click", { button: 1 }, "report.md"],
      ["a name two rows share", {}, "twin.csv"],
      ["a name no row has", {}, "gone.csv"],
      ["no name at all", {}, ""],
    ])("leaves %s to the browser", (_name, extra, text) => {
      artifacts.value = [
        { ...REPORT, version_id: "v-2" },
        { id: "a-twin-1", filename: "twin.csv", version_id: "v-t1" },
        { id: "a-twin-2", filename: "twin.csv", version_id: "v-t2" },
      ];
      const event = click(exactHref("v-1"), extra, text);
      expect(openLinkedArtifact(event)).toBe(false);
      expect(event.preventDefault).not.toHaveBeenCalled();
      expect(presentViewer).not.toHaveBeenCalled();
      expect(applyArtifactDeepLink).not.toHaveBeenCalled();
    });

    it("never resolves an exact link through a pinned tab's row or a malformed escape", () => {
      artifacts.value = [{ ...REPORT, version_id: "v-1", _exactVersion: true }];
      expect(linkedArtifactVersion(exactHref("v-1"), "")).toBeNull();
      expect(linkedArtifactVersion("/api/v1/artifacts/versions/%E0%A4%A", "report.md")).toBeNull();
      // The head route is still the head route.
      expect(linkedArtifactVersion("/api/v1/artifacts/a-bc112472a980", "report.md")).toBeNull();
    });

    it("adds no 'newer versions' note: the link already names its version", async () => {
      artifacts.value = [{ ...HEAD, version_id: "v-2" }];
      const reads: string[] = [];
      setArtifactsFetch(async (url) => {
        reads.push(url);
        return jsonResponse({ versions: [] });
      });
      try {
        const anchor = {
          getAttribute: (name: string) => (name === "href" ? exactHref("v-1") : null),
          textContent: "report.md",
          closest: (selector: string) => (selector === "[data-ts]" ? { dataset: { ts: "1700000000000" } } : null),
        };
        const event = { ...click(null), target: { closest: (selector: string) => (selector === ".md a[href]" ? anchor : null) } } as unknown as MouseEvent;
        expect(openLinkedArtifact(event)).toBe(true);
        await Promise.resolve();
        expect(reads).toEqual([]);
        expect(answerVersionNote.value).toBeNull();
      } finally {
        setArtifactsFetch(null);
      }
    });
  });

  it("matches the row by artifact_id too, and survives a malformed escape", () => {
    artifacts.value = [{ id: "row-1", artifact_id: "a-1", filename: "fig.png" }];
    expect(linkedArtifact("/api/v1/artifacts/a-1")).toEqual(artifacts.value[0]);
    expect(linkedArtifact("/api/v1/artifacts/%E0%A4%A")).toBeNull();
  });

  // ART-5: a link in an older answer opened the redrawn figure, which no
  // longer matched what the answer said about it.
  it("finds the version an answer described when the file has moved on since", async () => {
    const at = (minute: number) => new Date(Date.UTC(2026, 10, 12, 9, minute)).toISOString();
    const versions = [
      { version_id: "v3", created_at: at(40) },
      { version_id: "v2", created_at: at(20) },
      { version_id: "v1", created_at: at(5) },
    ];
    const answered = Date.parse(at(25));
    expect(versionAtAnswer(versions, answered)).toEqual({ versionId: "v2", newer: 1 });
    // Nothing newer than the answer, or nothing known from before it: no claim.
    expect(versionAtAnswer(versions, Date.parse(at(50)))).toBeNull();
    expect(versionAtAnswer(versions, Date.parse(at(1)))).toBeNull();
    expect(versionAtAnswer([{ version_id: "v9", created_at: "not a date" }], answered)).toBeNull();

    setArtifactsFetch(async () => jsonResponse({ versions }));
    try {
      const anchor = {
        getAttribute: (name: string) => (name === "href" ? "/api/v1/artifacts/a-bc112472a980" : null),
        closest: (selector: string) => (selector === "[data-ts]" ? { dataset: { ts: String(answered) } } : null),
      };
      const event = { ...click(null), target: { closest: (selector: string) => (selector === ".md a[href]" ? anchor : null) } } as unknown as MouseEvent;
      // The Viewer mock does not open anything; say what it would be showing.
      dockArtifact.value = REPORT;
      expect(openLinkedArtifact(event)).toBe(true);
      await vi.waitFor(() =>
        expect(answerVersionNote.value).toEqual({ artifactId: REPORT.id, versionId: "v2", newer: 1 }),
      );
      // A live answer has no timestamp yet: the head opens and nothing is claimed.
      answerVersionNote.value = null;
      expect(openLinkedArtifact(click("/api/v1/artifacts/a-bc112472a980"))).toBe(true);
      await Promise.resolve();
      expect(answerVersionNote.value).toBeNull();
    } finally {
      setArtifactsFetch(null);
    }
  });

  it("binds one delegated listener", () => {
    const addEventListener = vi.fn();
    bindArtifactLinks({ addEventListener });
    bindArtifactLinks({ addEventListener });
    expect(addEventListener).toHaveBeenCalledTimes(1);
    const listener = addEventListener.mock.calls[0]![1] as (event: unknown) => void;
    listener(click("/api/v1/artifacts/a-bc112472a980"));
    expect(presentViewer).toHaveBeenCalledWith(REPORT);
  });
});
