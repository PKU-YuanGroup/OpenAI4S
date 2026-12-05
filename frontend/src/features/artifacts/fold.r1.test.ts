import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

// Thumbnails read bytes; what the strip builds is under test.
vi.mock("./thumbs", () => ({
  tileThumb: () => document.createElement("div"),
  tileThumbBig: () => document.createElement("div"),
  pruneThumbReads: () => undefined,
}));

import { setLang } from "../../i18n/runtime";
import { artifacts as artifactsSignal } from "../../stores/artifacts";
import { resetStoreFields } from "../../stores/signal-field";
import { FakeDoc } from "../messages/fakeDom.testkit";
import { filesT } from "./copy";
import { FOLD_FIRST, citedArtifactIds, foldItems } from "./fold";
import type { ArtifactRow } from "./types";
import { renderConversationArtifacts } from "./ui";

/**
 * R1-UIB-13: a Cell that wrote 1000 CSVs built 1000 tiles in the session's
 * file area (18.7k DOM nodes, 33,000 px). The area shows its first results,
 * never folding a starred or cited one, and "+N more" adds tiles in place.
 */
describe("foldItems keeps the first files and every kept one, in order (R1-UIB-13)", () => {
  const range = (n: number) => Array.from({ length: n }, (_v, i) => i);
  it.each([
    { n: 0, first: 12, shown: 0, hidden: 0 },
    { n: 12, first: 12, shown: 12, hidden: 0 },
    // One left over is shown, not folded behind "+1 more".
    { n: 13, first: 12, shown: 13, hidden: 0 },
    { n: 14, first: 12, shown: 12, hidden: 2 },
    { n: 1000, first: 12, shown: 12, hidden: 988 },
  ])("$n items, first $first: $shown shown, $hidden folded", ({ n, first, shown, hidden }) => {
    const out = foldItems(range(n), first);
    expect([out.shown.length, out.hidden]).toEqual([shown, hidden]);
  });

  it("never folds a kept item, and keeps the list's order", () => {
    const out = foldItems(range(1000), 3, (i) => i === 500 || i === 999);
    expect(out.shown).toEqual([0, 1, 2, 500, 999]);
    expect(out.hidden).toBe(995);
  });

  it("reads the cited ids from the session listing", () => {
    resetStoreFields();
    artifactsSignal.value = [
      { id: "a", cited: true },
      { id: "b" },
      { id: "c", artifact_id: "c2", cited: true },
    ] as ArtifactRow[];
    expect([...citedArtifactIds()].sort()).toEqual(["a", "c", "c2"]);
    resetStoreFields();
  });
});

describe("the session's file area folds past its first results (R1-UIB-13)", () => {
  const at = (i: number) => new Date(Date.UTC(2026, 11, 2, 0, 0, 0, i)).toISOString();
  const csv = (i: number, extra: Partial<ArtifactRow> = {}): ArtifactRow => ({
    id: "a" + i,
    filename: `many/f${String(i).padStart(4, "0")}.csv`,
    created_at: at(i),
    ...extra,
  });

  beforeEach(async () => {
    await setLang("en");
    resetStoreFields();
    const doc = new FakeDoc();
    vi.stubGlobal("document", doc);
    const host = doc.createElement("div");
    host.id = "messages";
    doc.body.appendChild(host);
  });
  afterEach(() => {
    vi.unstubAllGlobals();
    resetStoreFields();
  });

  function openStrip(): HTMLElement {
    renderConversationArtifacts();
    const strip = document.querySelector("details.generated") as HTMLDetailsElement & { ontoggle: () => void };
    strip.open = true;
    strip.ontoggle();
    return strip;
  }
  const names = (strip: HTMLElement) =>
    Array.from(strip.querySelectorAll(".tile .tfn")).map((n) => String(n.textContent).replace(/^⭐ /, ""));
  const moreTiles = (strip: HTMLElement) => Array.from(strip.querySelectorAll(".tile-more")) as HTMLElement[];
  const click = (node: HTMLElement) => (node.onclick as unknown as () => void)();

  it("shows the first results and the cited ones, and adds the rest a page at a time", () => {
    artifactsSignal.value = [
      ...Array.from({ length: 1000 }, (_v, i) => csv(i)),
      // Old files an answer cited and one the reader starred: never folded.
      csv(5000, { created_at: at(-2), cited: true }),
      csv(5001, { created_at: at(-1), priority: 1 }),
      ...Array.from({ length: 3 }, (_v, i) => csv(6000 + i, { filename: `step${i}.py`, role: "process" })),
    ];
    const strip = openStrip();
    expect(strip.querySelector("summary")?.textContent).toBe(filesT("art.session.files") + " · 1005");
    const first = names(strip);
    expect(first).toHaveLength(FOLD_FIRST);
    expect(first.slice(0, 2)).toEqual(["many/f5001.csv", "many/f5000.csv"]);
    expect(first[2]).toBe("many/f0999.csv");
    const [results, working] = moreTiles(strip);
    expect(results!.textContent).toBe("+990 more");
    expect(working!.textContent).toBe(filesT("art.session.working", "3"));

    click(results!);
    expect(names(strip)).toHaveLength(FOLD_FIRST + 48);
    expect(results!.textContent).toBe("+942 more");
    // The new tiles go before their own "+N more", the working files after it.
    const tiles = Array.from(strip.querySelectorAll(".tile")) as HTMLElement[];
    expect(tiles.indexOf(results!)).toBe(FOLD_FIRST + 48);
    expect(tiles.indexOf(working!)).toBe(FOLD_FIRST + 49);

    click(working!);
    expect(names(strip).slice(-3)).toEqual(["step2.py", "step1.py", "step0.py"]);
    expect(moreTiles(strip)).toEqual([results]);
    for (let i = 0; i < 30 && moreTiles(strip).length; i++) click(results!);
    expect(names(strip)).toHaveLength(1005);
    expect(moreTiles(strip)).toEqual([]);
  });

  it("shows every starred and cited result even past the first page", () => {
    artifactsSignal.value = [
      ...Array.from({ length: 40 }, (_v, i) => csv(i)),
      ...Array.from({ length: 20 }, (_v, i) => csv(100 + i, { cited: true })),
    ];
    const strip = openStrip();
    expect(names(strip)).toHaveLength(20);
    expect(names(strip).every((name) => /f01\d\d/.test(name))).toBe(true);
    expect(moreTiles(strip)[0]!.textContent).toBe("+40 more");
  });

  it("keeps a session of a few files whole", () => {
    artifactsSignal.value = Array.from({ length: FOLD_FIRST + 1 }, (_v, i) => csv(i));
    const strip = openStrip();
    expect(names(strip)).toHaveLength(FOLD_FIRST + 1);
    expect(moreTiles(strip)).toEqual([]);
  });
});
