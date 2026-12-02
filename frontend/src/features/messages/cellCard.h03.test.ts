/**
 * H-3: a Cell that ran in a restarted kernel says so on its card.
 *
 * Live, the server's start event carries `kernel_restarted: true`; on reopen
 * the card derives the same from the execution log: a Cell whose
 * `generation_id` differs from the previous recorded Cell in its language.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { setLang } from "../../i18n/runtime";
import { chatCells, markKernelRestarted } from "./cellCard";

type Fake = {
  className: string;
  textContent: string;
  title: string;
  dataset: Record<string, string>;
  children: Fake[];
  nextSibling: Fake | null;
  appendChild(child: Fake): Fake;
  insertBefore(child: Fake, before: Fake | null): Fake;
  querySelector(selector: string): Fake | null;
};

function fake(className = ""): Fake {
  const node: Fake = {
    className,
    textContent: "",
    title: "",
    dataset: {},
    children: [],
    get nextSibling() {
      return null;
    },
    appendChild(child) {
      node.children.push(child);
      return child;
    },
    insertBefore(child, before) {
      const at = before ? node.children.indexOf(before) : -1;
      if (at < 0) node.children.push(child);
      else node.children.splice(at, 0, child);
      return child;
    },
    querySelector(selector) {
      const name = selector.replace(/^\./, "");
      for (const child of node.children) {
        if (child.className.split(" ").includes(name)) return child;
        const deep = child.querySelector(selector);
        if (deep) return deep;
      }
      return null;
    },
  };
  return node;
}

beforeEach(() => {
  vi.stubGlobal("document", { createElement: () => fake(), querySelectorAll: () => [] });
});
afterEach(async () => {
  vi.unstubAllGlobals();
  await setLang("zh");
});

const cell = (id: string, generation: string, extra: Record<string, unknown> = {}) => ({
  producing_cell_id: id,
  origin: "agent",
  language: "python",
  started_at: 1,
  generation_id: generation,
  ...extra,
});

describe("H-3 restarted-kernel card", () => {
  it("marks the first Cell of each new generation, per language, on reopen", () => {
    const cells = chatCells([
      cell("c1", "g1"),
      cell("c2", "g1"),
      cell("r1", "r-g1", { language: "r" }),
      cell("u1", "g2", { origin: "user" }),
      cell("c3", "g2"),
      cell("c4", "g3"),
      cell("r2", "r-g1", { language: "r" }),
    ]);
    const marked = Object.fromEntries(cells.map((c) => [c.producing_cell_id, !!c.kernel_restarted]));
    // A user Notebook cell has no card and does not hide the restart: the
    // agent's c2 state is what c3 lost.
    expect(marked).toEqual({ c1: false, c2: false, r1: false, c3: true, c4: true, r2: false });
    expect(cells.map((c) => c.producing_cell_id)).not.toContain("u1");
  });

  it("puts one badge on the card head, in the UI language", async () => {
    await setLang("en");
    const card = fake("activity");
    const head = card.appendChild(fake("a-head"));
    head.appendChild(fake("meta"));
    markKernelRestarted(card as unknown as HTMLElement);
    markKernelRestarted(card as unknown as HTMLElement);
    const badges = head.children.filter((child) => child.className.includes("a-restart"));
    expect(badges).toHaveLength(1);
    expect(badges[0]?.textContent).toBe("kernel restarted");
    expect(badges[0]?.title).toContain("variables and imports");
    expect(card.dataset.kernelRestarted).toBe("1");
    await setLang("zh");
    const zhCard = fake("activity");
    zhCard.appendChild(fake("a-head"));
    markKernelRestarted(zhCard as unknown as HTMLElement);
    expect(zhCard.querySelector(".a-restart")?.textContent).toBe("内核已重启");
  });
});
