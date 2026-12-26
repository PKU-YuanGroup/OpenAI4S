import { describe, expect, it } from "vitest";

import { ApiError } from "../features/artifacts/api";
import {
  ArtifactEditorStore,
  EDITOR_MAX_BYTES,
  type ArtifactEditor,
  type EditorIO,
} from "../features/artifacts/editor";
import { fc } from "./fc";

/**
 * Properties of the artifact text editor (`features/artifacts/editor.ts`):
 * its drafts, its reads and what a save writes, against a fake server.
 */

const BOM = "﻿";
const utf8 = (text: string) => new TextEncoder().encode(text).byteLength;

/** A small text file, perhaps with a UTF-8 byte-order mark. */
const smallFile = fc
  .tuple(fc.boolean(), fc.string({ maxLength: 8 }))
  .map(([bom, body]) => (bom ? BOM : "") + body);

/** `busy`: the session gate refused the write because a run holds the workspace. */
type Outcome = "ok" | "conflict" | "lost" | "busy";
type Op =
  | { op: "open"; file: number }
  | { op: "change"; editor: number; text: string }
  | { op: "save"; editor: number; outcome: Outcome }
  | { op: "check"; editor: number }
  | { op: "discard"; editor: number }
  | { op: "bump"; file: number; text: string };
const FILES = 3; // file 2 is declared too large to edit
const op: fc.Arbitrary<Op> = fc.oneof(
  fc.nat({ max: FILES - 1 }).map((file): Op => ({ op: "open", file })),
  fc
    .tuple(fc.nat({ max: 3 }), fc.string({ maxLength: 6 }))
    .map(([editor, text]): Op => ({ op: "change", editor, text })),
  fc
    .tuple(
      fc.nat({ max: 3 }),
      fc.constantFrom<Outcome>("ok", "conflict", "lost", "busy"),
    )
    .map(([editor, outcome]): Op => ({ op: "save", editor, outcome })),
  fc.nat({ max: 3 }).map((editor): Op => ({ op: "check", editor })),
  fc.nat({ max: 3 }).map((editor): Op => ({ op: "discard", editor })),
  fc
    .tuple(fc.nat({ max: 1 }), smallFile)
    .map(([file, text]): Op => ({ op: "bump", file, text })),
);

/** Let the loads `open` started run to the end (the fake server answers at once). */
async function settle(): Promise<void> {
  for (let i = 0; i < 20; i++) await Promise.resolve();
}

describe("the artifact editor", () => {
  /**
   * Rule: over any sequence of opens, edits, saves (applied, conflicting,
   * lost in transit or refused by a busy session), checks and discards,
   * (a) the editor never shows a file's byte-order mark and every save
   * writes it back first, before exactly the text shown; (b) no load reads
   * more than half the room the committed drafts leave, and no check reads
   * more than the version declares; (c) a draft that holds nothing read is
   * not kept registered, so a load refused for size does not take a slot;
   * (d) a save refused by a busy session reads nothing and leaves the draft
   * as it was, still open for editing and for another save.
   * Generalises: 14a8a4f86, 24cea5cce, 0b3360399, e1d4310f0
   */
  it("keeps a file's BOM out of the draft, bounds every read and keeps no dead draft", async () => {
    await fc.assert(
      fc.asyncProperty(
        fc.array(smallFile, { minLength: 2, maxLength: 2 }),
        fc.array(op, { maxLength: 16 }),
        async (initial, ops) => {
          // The server: each file's versions, newest last.
          const versions: { id: string; text: string; size: number }[][] = [
            ...initial.map((text, f) => [
              { id: `f${f}v0`, text, size: utf8(text) },
            ]),
            [{ id: "f2v0", text: "", size: EDITOR_MAX_BYTES / 2 + 1 }],
          ];
          const byId = new Map(versions.flat().map((v) => [v.id, v]));
          const history = (f: number) => versions[f] ?? [];
          const latest = (f: number) => history(f)[history(f).length - 1]!;
          const fileOf = (artifactId: string) => Number(artifactId.slice(1));
          const write = (f: number, text: string) => {
            const v = {
              id: `f${f}v${history(f).length}`,
              text,
              size: utf8(text),
            };
            history(f).push(v);
            byId.set(v.id, v);
            return v;
          };
          let store!: ArtifactEditorStore;
          let checking = false;
          const overReads: string[] = [];
          const saves: string[] = [];
          let lastWrite = "";
          let pending: Outcome | null = null;
          let reads = 0;
          const io: EditorIO = {
            head: async (id, versionId) => {
              reads++;
              const f = fileOf(id);
              const v = versionId ? byId.get(versionId)! : latest(f);
              return {
                versionId: v.id,
                sizeBytes: v.size,
                checksum: "a".repeat(64),
              };
            },
            text: async (versionId, limit) => {
              const v = byId.get(versionId)!;
              // (b) recorded, not thrown: the editor catches what its reads throw.
              if (
                checking
                  ? limit > v.size
                  : 2 * limit + store.bytes > EDITOR_MAX_BYTES
              )
                overReads.push(
                  `${checking ? "check" : "load"} of ${v.size} B with limit ${limit}`,
                );
              if (v.size > limit) throw new Error("over the read limit");
              return v.text;
            },
            save: async (id, versionId, content) => {
              const f = fileOf(id);
              saves.push(content);
              if (pending === "busy")
                throw new ApiError({ code: "trusted_capture_busy" }, 409);
              if (pending === "conflict" || latest(f).id !== versionId) {
                throw new ApiError({ code: "artifact_version_conflict" }, 409);
              }
              const v = write(f, content);
              lastWrite = v.id;
              if (pending === "lost") throw new Error("connection reset");
              return {
                ok: true,
                artifact_id: id,
                version_id: v.id,
                size_bytes: v.size,
                unchanged: false,
              };
            },
          };
          store = new ArtifactEditorStore(io);
          const editors: ArtifactEditor[] = [];
          /** Whether each editor's baseline began with a BOM, as read. */
          const hadBom = new Map<ArtifactEditor, boolean>();
          const pick = (i: number) =>
            editors.length ? editors[i % editors.length] : null;

          for (const step of ops) {
            if (step.op === "open") {
              const ed = store.open("s", {
                id: `f${step.file}`,
                filename: `f${step.file}.csv`,
              });
              if (!editors.includes(ed)) editors.push(ed);
              await settle();
            } else if (step.op === "bump") {
              write(step.file, step.text);
            } else {
              const ed = pick(step.editor);
              if (!ed) continue;
              if (step.op === "change") ed.change(step.text);
              else if (step.op === "discard") store.discard(ed);
              else if (step.op === "check") {
                checking = true;
                await ed.check();
                checking = false;
              } else {
                if (!ed.canSave) continue;
                const shown = ed.text;
                const bom = hadBom.get(ed)!;
                pending = step.outcome;
                checking = true; // a failed save reconciles through check()
                const before = saves.length;
                const readsBefore = reads;
                await ed.save();
                checking = false;
                pending = null;
                expect(saves.length).toBe(before + 1);
                expect(saves[before]).toBe((bom ? BOM : "") + shown);
                if (step.outcome === "busy") {
                  // (d) nothing was written, so there is nothing to go and read
                  expect([ed.problem, ed.canSave, ed.text]).toEqual([
                    "busy",
                    true,
                    shown,
                  ]);
                  expect(reads).toBe(readsBefore);
                }
                if (step.outcome === "lost" && ed.problem === "unknown") {
                  // The write landed; reading it back finds the draft, as saved.
                  expect(ed.observed).toEqual({
                    versionId: lastWrite,
                    matchesDraft: true,
                  });
                }
              }
            }
            for (const ed of editors) {
              if (ed.baseline && !hadBom.has(ed)) {
                const read = byId.get(ed.baseline.versionId)!.text;
                hadBom.set(ed, read.startsWith(BOM));
                // (a) the draft is the file without its mark
                expect(ed.baseline.original).toBe(
                  read.startsWith(BOM) ? read.slice(1) : read,
                );
              }
            }
            // (c) a draft refused for size, with nothing read, holds no slot
            for (const ed of store.drafts.values()) {
              if (!ed.baseline) expect(ed.problem).not.toBe("capacity");
            }
            expect(overReads).toEqual([]);
            expect(store.bytes).toBeLessThanOrEqual(EDITOR_MAX_BYTES);
          }
        },
      ),
    );
  });
});
