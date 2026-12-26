import { afterEach, beforeEach, describe, expect, it } from "vitest";

import { setArtifactsFetch } from "../features/artifacts/api";
import {
  browseFiles,
  filesGridArtifacts,
  filesGridPending,
  filesPanelCounted,
  filesReadFailed,
  sessionStripFiles,
} from "../features/artifacts/files-index";
import { jsonResponse } from "../features/artifacts/http-stub";
import { loadArtifacts } from "../features/artifacts/load";
import { filesKind, resetFilesIndexState } from "../features/artifacts/state";
import { pdfSiblingImage } from "../features/artifacts/thumbs";
import type { ArtifactRow } from "../features/artifacts/types";
import {
  artifacts as artifactsSignal,
  artifactsFrameGeneration,
  artifactsFrameId,
  filesScope,
} from "../stores/artifacts";
import { _openGen, currentId, project } from "../stores/session";
import { resetStoreFields } from "../stores/signal-field";
import { fc } from "./fc";

/**
 * Properties of the Files panel's listing and count
 * (`features/artifacts/files-index.ts`), driven through `browseFiles` and
 * `loadArtifacts` against a stubbed server.
 */

/** Each generated file is one of three kinds, decided by its name and type. */
type Kind = "table" | "image" | "code";
const KIND_FILE: Record<Kind, [string, string]> = {
  table: [".csv", "text/csv"],
  image: [".png", "image/png"],
  code: [".py", "text/x-python"],
};
type Spec = {
  kind: Kind;
  role: "process" | "internal" | undefined;
  priority: number;
  deleted: boolean;
  upload: boolean;
};
const spec: fc.Arbitrary<Spec> = fc.record({
  kind: fc.constantFrom<Kind>("table", "image", "code"),
  role: fc.constantFrom<Spec["role"]>(
    undefined,
    undefined,
    "process",
    "internal",
  ),
  priority: fc.constantFrom(0, 0, 0, 1, -1),
  deleted: fc.boolean(),
  upload: fc.boolean(),
});

function rowOf(s: Spec, i: number, frame: string): ArtifactRow & { tag: Spec } {
  const [ext, type] = KIND_FILE[s.kind];
  return {
    id: `${frame}-a${i}`,
    filename: `out/f${i}${ext}`,
    content_type: type,
    version_id: `v${i}`,
    size_bytes: 10,
    root_frame_id: frame,
    created_at: new Date(Date.UTC(2026, 10, 1, 0, 0, i)).toISOString(),
    ...(s.role ? { role: s.role } : {}),
    ...(s.priority ? { priority: s.priority } : {}),
    ...(s.deleted ? { exists: false } : {}),
    ...(s.upload ? { is_user_upload: true } : {}),
    tag: s,
  };
}

/** A file the panel lists with Show hidden off: listed, not hidden, not deleted. */
const listed = (s: Spec) =>
  s.role !== "internal" && s.priority >= 0 && !s.deleted;
const matches = (s: Spec, kind: "" | Kind) =>
  listed(s) && (!kind || s.kind === kind);
const tagOf = (a: ArtifactRow) => (a as ArtifactRow & { tag: Spec }).tag;

/** Every whole number in a tooltip such as "7 files: 4 results, 2 working, 1 input". */
const numbersIn = (title: string) =>
  (title.match(/\d[\d,]*/g) ?? []).map((n) => Number(n.replace(/,/g, "")));

beforeEach(() => {
  resetStoreFields();
  resetFilesIndexState();
});
afterEach(() => {
  setArtifactsFetch(null);
  resetFilesIndexState();
  resetStoreFields();
});

describe("the Files panel", () => {
  /**
   * Rule: in a session, the Files count is every file the filter matches,
   * whatever number of cards is on screen; working files and the person's
   * inputs are counted; the tooltip's parts add up to it; and with no filter
   * it agrees with the session's file area (results + working files) plus
   * the person's inputs.
   * Generalises: f1f86b304, 82c078b00, fe0fe83c3
   */
  it("counts a session's matching files, not the cards shown, and agrees with the file area", async () => {
    await fc.assert(
      fc.asyncProperty(
        fc.array(spec, { maxLength: 14 }),
        fc.constantFrom<"" | Kind>("", "", "table", "code"),
        fc.integer({ min: 1, max: 4 }),
        fc.nat({ max: 3 }),
        async (specs, kind, limit, more) => {
          resetStoreFields();
          resetFilesIndexState();
          const rows = specs.map((s, i) => rowOf(s, i, "f1"));
          currentId.value = "f1";
          artifactsFrameId.value = "f1";
          artifactsFrameGeneration.value = _openGen.value;
          artifactsSignal.value = rows;
          filesScope.value = "frame";
          filesKind.value = kind;
          const expected = specs.filter((s) => matches(s, kind)).length;
          await browseFiles({ reset: true, limit });
          for (let i = 0; i <= more; i++) {
            // A page with no card on it is the open bug pinned below.
            if (filesGridArtifacts().length) {
              const counted = filesPanelCounted();
              expect(counted.total).toBe(expected);
              const [whole, ...parts] = numbersIn(counted.title);
              expect(whole).toBe(expected);
              expect(parts.reduce((a, b) => a + b, 0)).toBe(expected);
            }
            if (!kind) {
              const strip = sessionStripFiles();
              const inputs = specs.filter((s) => listed(s) && s.upload).length;
              expect(strip.shown.length + strip.working.length + inputs).toBe(
                expected,
              );
            }
            await browseFiles({ loadMore: true, limit });
          }
        },
      ),
    );
  });

  // A session page is cut after internal and deleted files are dropped: cut
  // before, a first page of only those showed no card and counted 0.
  it(
    "counts a session's files when its first page holds only files the grid drops",
    async () => {
      const visible = {
        kind: "table",
        role: undefined,
        priority: 0,
        deleted: false,
        upload: false,
      } as const;
      currentId.value = "f1";
      artifactsFrameId.value = "f1";
      artifactsFrameGeneration.value = _openGen.value;
      artifactsSignal.value = [
        rowOf(visible, 0, "f1"),
        rowOf({ ...visible, role: "internal" }, 1, "f1"),
      ];
      filesScope.value = "frame";
      await browseFiles({ reset: true, limit: 1 });
      expect(filesPanelCounted().total).toBe(1);
    },
  );

  /**
   * Rule: in a project, the server pages the listing and counts it on the
   * first page only; the panel's count stays that total through any
   * sequence of Load more and refresh, and never exceeds or falls short of it.
   * Generalises: adecde444, a98d34d7d
   */
  it("counts a project's matching files across Load more and refresh", async () => {
    await fc.assert(
      fc.asyncProperty(
        fc.nat({ max: 20 }),
        fc.integer({ min: 1, max: 5 }),
        fc.array(fc.constantFrom("reset", "more", "refresh"), {
          minLength: 1,
          maxLength: 6,
        }),
        async (n, limit, ops) => {
          resetStoreFields();
          resetFilesIndexState();
          const server = Array.from({ length: n }, (_v, i) =>
            rowOf(
              {
                kind: "table",
                role: undefined,
                priority: 0,
                deleted: false,
                upload: false,
              },
              i,
              "p",
            ),
          );
          setArtifactsFetch(async (input) => {
            const url = new URL(String(input), "http://x");
            const cursor = url.searchParams.get("cursor");
            const offset = cursor ? Number(cursor) : 0;
            const size = Number(url.searchParams.get("limit"));
            const page = server.slice(offset, offset + size);
            const end = offset + page.length;
            return jsonResponse({
              artifacts: page,
              next_cursor: end < n ? String(end) : null,
              has_more: end < n,
              // The count is an unpaged read: only the first page carries it.
              ...(cursor ? {} : { total: n }),
            });
          });
          project.value = "p1";
          filesScope.value = "project";
          await browseFiles({ reset: true, limit });
          for (const op of ops) {
            if (op === "reset") await browseFiles({ reset: true, limit });
            else if (op === "more")
              await browseFiles({ loadMore: true, limit });
            else await browseFiles({ refresh: true, limit });
            expect(filesPanelCounted().total).toBe(n);
            expect(filesGridArtifacts().length).toBeLessThanOrEqual(n);
          }
        },
      ),
    );
  });

  /**
   * Rule: over any sequence of session switches, artifact reads (answered
   * or failed), filter changes and browses, every card shown belongs to the
   * open session and matches the current filter; and an empty grid that is
   * not "Loading" either means nothing matches or reports the failed read --
   * never "no files" while the answer is unknown or lost.
   * Generalises: d0d614fb8, bc48bd187, 7759c4736
   */
  it("shows only the open session's matching files and never calls unknown empty", async () => {
    type Op =
      | { op: "open"; frame: "f1" | "f2" }
      | { op: "load"; ok: boolean }
      | { op: "kind"; kind: "" | Kind }
      | { op: "browse" };
    const op: fc.Arbitrary<Op> = fc.oneof(
      fc
        .constantFrom<"f1" | "f2">("f1", "f2")
        .map((frame): Op => ({ op: "open", frame })),
      fc.boolean().map((ok): Op => ({ op: "load", ok })),
      fc
        .constantFrom<"" | Kind>("", "table", "image", "code")
        .map((kind): Op => ({ op: "kind", kind })),
      fc.constant<Op>({ op: "browse" }),
    );
    await fc.assert(
      fc.asyncProperty(
        fc.array(spec, { maxLength: 8 }),
        fc.array(spec, { maxLength: 8 }),
        fc.array(op, { maxLength: 14 }),
        async (s1, s2, ops) => {
          resetStoreFields();
          resetFilesIndexState();
          const sessions = {
            f1: s1.map((s, i) => rowOf(s, i, "f1")),
            f2: s2.map((s, i) => rowOf(s, i, "f2")),
          };
          let nextOk = true;
          setArtifactsFetch(async (input) => {
            if (!nextOk) return jsonResponse({ error: "unavailable" }, 503);
            const frame = String(input).includes("/frames/f2/") ? "f2" : "f1";
            return jsonResponse(sessions[frame]);
          });
          filesScope.value = "frame";
          for (const step of ops) {
            if (step.op === "open") {
              currentId.value = step.frame;
              _openGen.value = _openGen.value + 1;
            } else if (step.op === "load") {
              if (!currentId.value) continue;
              nextOk = step.ok;
              await loadArtifacts(currentId.value);
            } else if (step.op === "kind") filesKind.value = step.kind;
            else await browseFiles({ reset: true });

            const open = currentId.value as "f1" | "f2" | "";
            const kind = filesKind.value as "" | Kind;
            const cards = filesGridArtifacts();
            for (const card of cards) {
              expect(card.root_frame_id).toBe(open);
              expect(matches(tagOf(card), kind)).toBe(true);
            }
            const matching = open
              ? sessions[open].filter((r) => matches(tagOf(r), kind)).length
              : 0;
            if (!cards.length && !filesGridPending() && matching > 0) {
              expect(filesReadFailed()).toBe(true);
            }
          }
        },
      ),
    );
  });
});

describe("a PDF card's picture", () => {
  /**
   * Rule: a PDF card shows a same-named raster image only if it is another
   * file of the same session that no listing says was deleted (the session
   * listing knows, the project index does not), and shows one whenever such
   * an image is listed.
   * Generalises: f8dfbb16c
   */
  it("is a same-named image of its session that no listing calls deleted", async () => {
    const listing = fc.record({
      id: fc.constantFrom("a1", "a2", "a3", "a4"),
      stem: fc.constantFrom("fig", "fig2", "Fig"),
      ext: fc.constantFrom(".png", ".jpg", ".svg", ".pdf", ".csv"),
      session: fc.constantFrom("f1", "f2"),
      deleted: fc.option(fc.boolean(), { nil: undefined }),
    });
    await fc.assert(
      fc.property(fc.array(listing, { maxLength: 8 }), (raw) => {
        const pdf = {
          id: "pdf",
          filename: "out/fig.pdf",
          root_frame_id: "f1",
        } as ArtifactRow;
        // One file id may be listed twice: by the session listing and the project index.
        const rows = raw.map(
          (r) =>
            ({
              id: r.id,
              filename: "out/" + r.stem + r.ext,
              root_frame_id: r.session,
              ...(r.deleted === undefined ? {} : { exists: !r.deleted }),
            }) as ArtifactRow,
        );
        const deletedIds = new Set(
          rows.filter((r) => r.exists === false).map((r) => r.id),
        );
        const fits = (r: ArtifactRow) =>
          r.root_frame_id === "f1" &&
          !deletedIds.has(r.id) &&
          /^out\/fig\.(png|jpg|svg)$/.test(String(r.filename));
        const picked = pdfSiblingImage(pdf, [pdf, ...rows, null]);
        if (picked) expect(fits(picked)).toBe(true);
        expect(picked !== null).toBe(rows.some(fits));
      }),
    );
  });
});
