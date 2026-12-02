/**
 * R1-UIB-13: a Cell that wrote 1000 files listed 1000 chips under its output.
 * The first chips show, and every file an answer cited; "+N more" shows the
 * rest. Components are called as plain functions (no DOM in the suite), with
 * `useState` returning what the test sets.
 */
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";

const hooks = vi.hoisted(() => ({ unfolded: false, writes: [] as unknown[] }));

vi.mock("preact/hooks", () => ({
  useRef: (initial: unknown) => ({ current: initial }),
  useLayoutEffect: () => undefined,
  useEffect: () => undefined,
  useState: (initial: unknown) => [
    typeof initial === "boolean" ? hooks.unfolded : initial,
    (next: unknown) => hooks.writes.push(next),
  ],
}));

import { i18nReady, setLang } from "../../i18n/runtime";
import { artifacts as artifactsSignal } from "../../stores/artifacts";
import { resetStoreFields } from "../../stores/signal-field";
import { filesT } from "../artifacts/copy";
import { FOLD_FIRST } from "../artifacts/fold";
import { CellIo } from "./Notebook";
import type { NotebookCell } from "./types";

type VNode = { type?: unknown; props?: Record<string, unknown> & { children?: unknown } };

/** Host elements in document order. */
function hosts(node: unknown, out: VNode[] = []): VNode[] {
  if (Array.isArray(node)) node.forEach((child) => hosts(child, out));
  else if (node && typeof node === "object") {
    out.push(node as VNode);
    hosts((node as VNode).props?.children, out);
  }
  return out;
}
function textOf(node: unknown): string {
  if (node == null || typeof node === "boolean") return "";
  if (typeof node === "string" || typeof node === "number") return String(node);
  if (Array.isArray(node)) return node.map(textOf).join("");
  return textOf((node as VNode).props?.children);
}
const chips = (tree: unknown) =>
  hosts(tree).filter((n) => n.props?.class === "io-w" || n.props?.class === "io-r").map(textOf);
const more = (tree: unknown) => hosts(tree).find((n) => n.props?.class === "nbc-io-more");

const names = Array.from({ length: 1000 }, (_v, i) => `many/f${String(i).padStart(4, "0")}.csv`);
// Every other file saved as an artifact; the rest keep their unbound wording.
const cell = {
  producing_cell_id: "c-1",
  files_written: names,
  files_read: ["input.csv"],
  output_artifacts: names
    .filter((_n, i) => i % 2 === 0)
    .map((filename, i) => ({ filename, artifact_id: "a-" + i * 2, version_id: "v-" + i * 2, url: "/x/" + filename })),
} as unknown as NotebookCell;

beforeAll(async () => {
  await i18nReady();
  await setLang("en");
});
beforeEach(() => {
  resetStoreFields();
  hooks.unfolded = false;
  hooks.writes.length = 0;
});
afterEach(() => resetStoreFields());

describe("the Notebook's file chips fold past the first files (R1-UIB-13)", () => {
  it("shows the first chips and the cited file, then all of them on request", () => {
    artifactsSignal.value = [{ id: "a-900", cited: true }];
    const folded = CellIo({ cell });
    const shown = chips(folded);
    expect(shown).toHaveLength(FOLD_FIRST + 1);
    expect(shown.slice(0, 2)).toEqual(["many/f0000.csv", "many/f0001.csv · " + filesT("nb.artifact.unconfirmed")]);
    expect(shown[FOLD_FIRST]).toBe("many/f0900.csv");
    expect(textOf(more(folded))).toBe("+988 more");
    (more(folded)!.props!.onClick as () => void)();
    expect(hooks.writes).toEqual([true]);

    hooks.unfolded = true;
    const unfolded = CellIo({ cell });
    expect(chips(unfolded)).toHaveLength(1001);
    expect(chips(unfolded)[1000]).toBe("input.csv");
    expect(more(unfolded)).toBeUndefined();
  });

  it("keeps a short list whole", () => {
    const few = { ...cell, files_written: names.slice(0, FOLD_FIRST), files_read: [] } as NotebookCell;
    const tree = CellIo({ cell: few });
    expect(chips(tree)).toHaveLength(FOLD_FIRST);
    expect(more(tree)).toBeUndefined();
  });
});
