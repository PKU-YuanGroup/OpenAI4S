import { afterEach, describe, expect, it } from "vitest";
import { setLang } from "../../i18n/runtime";
import { cellNoteTarget, cellNoteWords } from "./cellNote";
import { PROGRESS_COPY, finishedCellNote } from "./progress";

type Node = { classList: { contains(name: string): boolean }; textContent: string };

function node(classes: string, text = ""): Node {
  const set = new Set(classes.split(" "));
  return { classList: { contains: (name) => set.has(name) }, textContent: text };
}

function wrap(...kids: Node[]): Element {
  return { children: kids } as unknown as Element;
}

afterEach(async () => {
  await setLang("en");
});

describe("finishedCellNote (G-57)", () => {
  it("reads every form of the note, in either language", () => {
    expect(finishedCellNote(PROGRESS_COPY.en["finished.output"] + "\n```text\na\nb\n```")).toEqual({
      lines: 2,
      chars: null,
      stderr: 0,
    });
    expect(
      finishedCellNote(
        [PROGRESS_COPY.zh["finished.head"], "```text\n1\n2\n```", "（共 68 行，完整输出在 Notebook。）"].join("\n"),
      ),
    ).toEqual({ lines: 68, chars: null, stderr: 0 });
    expect(
      finishedCellNote(
        [
          PROGRESS_COPY.en["finished.head"],
          "```text\nx\n```",
          "(The output is long: 12,345 characters in total; the full output is in the Notebook.)",
          "It also wrote 3 stderr line(s), which may contain warnings or errors; see the Notebook.",
        ].join("\n"),
      ),
    ).toEqual({ lines: null, chars: "12,345", stderr: 3 });
    expect(finishedCellNote(PROGRESS_COPY.zh["finished.none"])).toEqual({ lines: 0, chars: null, stderr: 0 });
    expect(
      finishedCellNote(PROGRESS_COPY.en["finished.plain"] + "\nIt also wrote 1 stderr line(s), which may contain warnings or errors; see the Notebook."),
    ).toEqual({ lines: null, chars: null, stderr: 1 });
  });

  it("is null for anything else: the model's prose, another template, a note with words around it", () => {
    expect(finishedCellNote("The cell finished, and the slope is 2.1.")).toBeNull();
    expect(finishedCellNote(PROGRESS_COPY.en["cell.python"])).toBeNull();
    expect(finishedCellNote(PROGRESS_COPY.en["finished.output"] + "\n```text\na\n```\nSo the slope is 2.")).toBeNull();
    expect(finishedCellNote("")).toBeNull();
  });
});

describe("cellNoteTarget (G-57)", () => {
  it("is the turn's last cell card when only empty prose and step cards follow it", () => {
    const cell = node("activity ok");
    expect(cellNoteTarget(wrap(node("md", "Counting."), cell, node("md")))).toBe(cell);
    expect(cellNoteTarget(wrap(cell, node("md"), node("step step-artifact"), node("md")))).toBe(cell);
  });

  it("is nothing after prose, for a sub-agent's card, or with no card", () => {
    expect(cellNoteTarget(wrap(node("activity ok"), node("md", "The model said this.")))).toBeNull();
    expect(cellNoteTarget(wrap(node("activity subagent"), node("md")))).toBeNull();
    expect(cellNoteTarget(wrap(node("md", "Only prose.")))).toBeNull();
    expect(cellNoteTarget(null)).toBeNull();
  });
});

describe("cellNoteWords (G-57)", () => {
  it("adds only the stderr count, in the UI language", async () => {
    expect(cellNoteWords({ lines: 9, chars: null, stderr: 0 })).toBe("");
    expect(cellNoteWords({ lines: 9, chars: null, stderr: 1 })).toBe("1 stderr line");
    expect(cellNoteWords({ lines: 9, chars: null, stderr: 4 })).toBe("4 stderr lines");
    await setLang("zh");
    expect(cellNoteWords({ lines: 9, chars: null, stderr: 4 })).toBe("stderr 4 行");
  });
});
