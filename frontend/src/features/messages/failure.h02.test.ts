/**
 * H-2: a turn the kernel's repeated deaths ended offers Continue.
 *
 * The bubble used to carry only a Support ID: Continue was given to five
 * model-stream codes and the kernel death fell through to `internal_error`.
 * The server now ends that turn with `kernel_execution_failed` and a recovery
 * note that recorded results stand; the bubble offers the same Continue.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { setLang } from "../../i18n/runtime";

const openCustomize = vi.hoisted(() => vi.fn(() => Promise.resolve()));
vi.mock("../customize", () => ({ openCustomize }));

import { canContinueFailure, failureCodeHint, failureMeta } from "./failure";

type FakeNode = {
  tag: string;
  className: string;
  textContent: string;
  dataset: Record<string, string>;
  children: FakeNode[];
  type?: string;
  appendChild(child: FakeNode): FakeNode;
};

function fakeNode(tag: string): FakeNode {
  const node: FakeNode = {
    tag,
    className: "",
    textContent: "",
    dataset: {},
    children: [],
    appendChild(child) {
      node.children.push(child);
      return child;
    },
  };
  return node;
}

beforeEach(() => {
  vi.stubGlobal("document", { createElement: fakeNode, querySelectorAll: () => [] });
});
afterEach(async () => {
  vi.unstubAllGlobals();
  await setLang("zh");
});

describe("H-2 kernel_execution_failed", () => {
  it("is a failure the user can continue from", () => {
    expect(canContinueFailure("kernel_execution_failed")).toBe(true);
    expect(canContinueFailure("internal_error")).toBe(false);
  });

  it("offers Continue in both languages and does not repeat the cause", async () => {
    for (const [lang, label] of [
      ["en", "Continue"],
      ["zh", "继续"],
    ] as const) {
      await setLang(lang);
      const box = failureMeta({ code: "kernel_execution_failed", request_id: "web-9" }) as unknown as FakeNode;
      const buttons = box.children.filter((child) => child.className.includes("turn-continue"));
      expect(buttons).toHaveLength(1);
      expect(buttons[0]?.textContent).toBe(label);
      expect(buttons[0]?.type).toBe("button");
      // The gateway's own sentence is the bubble; this row adds only the id.
      expect(box.textContent).toContain("web-9");
      expect(box.textContent).not.toContain("kernel process");
    }
  });

  it("has its own short sentence in each language", async () => {
    await setLang("en");
    const english = failureCodeHint("kernel_execution_failed");
    await setLang("zh");
    const chinese = failureCodeHint("kernel_execution_failed");
    expect(english).toContain("kernel");
    expect(chinese).toContain("内核");
    expect(english).not.toBe(chinese);
  });
});
