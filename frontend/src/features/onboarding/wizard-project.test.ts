import { beforeEach, describe, expect, it, vi } from "vitest";

// G-31: the dashboard's New Project dialog has a description and instructions
// for the agent, but the wizard's project step had only a name. It now offers
// both, folded, and creates the project with them.

const hooks = vi.hoisted(() => {
  const slots: unknown[] = [];
  let cursor = 0;
  return {
    slots,
    reset() {
      slots.length = 0;
      cursor = 0;
    },
    begin() {
      cursor = 0;
    },
    useState(initial: unknown) {
      const index = cursor++;
      if (!(index in slots)) slots[index] = initial;
      return [
        slots[index],
        (value: unknown) => {
          slots[index] = typeof value === "function" ? (value as (v: unknown) => unknown)(slots[index]) : value;
        },
      ];
    },
    useRef(initial: unknown) {
      const index = cursor++;
      if (!(index in slots)) slots[index] = { current: initial };
      return slots[index];
    },
  };
});

vi.mock("preact/hooks", () => ({
  useEffect: vi.fn(),
  useReducer: vi.fn(),
  useRef: hooks.useRef,
  useState: hooks.useState,
}));

import { ProjectStep } from "../../components/onboarding/Wizard";
import { projects } from "../../stores/session";

type VNode = { type?: unknown; props?: Record<string, unknown> & { children?: unknown } };

function all(node: unknown, match: (node: VNode) => boolean, out: VNode[] = []): VNode[] {
  if (Array.isArray(node)) {
    for (const child of node) all(child, match, out);
    return out;
  }
  if (!node || typeof node !== "object") return out;
  const vnode = node as VNode;
  if (match(vnode)) out.push(vnode);
  return all(vnode.props?.children, match, out);
}

function textOf(node: unknown): string {
  if (node == null || typeof node === "boolean") return "";
  if (typeof node === "string" || typeof node === "number") return String(node);
  if (Array.isArray(node)) return node.map(textOf).join("");
  return textOf((node as VNode).props?.children);
}

function render(onCreate: (name: string, description: string, instructions: string) => void) {
  hooks.begin();
  return ProjectStep({ busy: false, onOpen: () => undefined, onCreate });
}

function input(node: VNode, value: string) {
  (node.props!.onInput as (e: unknown) => void)({ currentTarget: { value } });
}

beforeEach(() => {
  hooks.reset();
  projects.value = [];
});

describe("wizard project step (G-31)", () => {
  it("offers a folded description and instructions field", () => {
    const tree = render(() => undefined);
    const folded = all(tree, (n) => n.type === "details");
    expect(folded).toHaveLength(1);
    // Folded: nothing asks it to open.
    expect(folded[0]!.props?.open).toBeFalsy();
    expect(textOf(all(folded[0], (n) => n.type === "summary"))).toBe("Description and instructions (optional)");
    const ids = all(folded[0], (n) => n.type === "textarea").map((n) => n.props?.id);
    expect(ids).toEqual(["onb-project-desc", "onb-project-instructions"]);
    expect(textOf(folded[0])).toMatch(/not part of the instructions/);
  });

  it("creates the project with what was typed in them", () => {
    const onCreate = vi.fn();
    let tree = render(onCreate);
    const field = (id: string) => all(tree, (n) => n.props?.id === id)[0]!;
    input(all(tree, (n) => "data-onboarding-project-name" in (n.props || {}))[0]!, "Titrations");
    input(field("onb-project-desc"), "  Lab course data  ");
    input(field("onb-project-instructions"), "Report pKa with two decimals.");
    tree = render(onCreate);
    const create = all(tree, (n) => n.type === "button" && n.props?.class === "solid-btn").pop()!;
    (create.props!.onClick as () => void)();
    expect(onCreate).toHaveBeenCalledWith("Titrations", "Lab course data", "Report pKa with two decimals.");
  });

  it("still creates with the name alone", () => {
    const onCreate = vi.fn();
    let tree = render(onCreate);
    input(all(tree, (n) => "data-onboarding-project-name" in (n.props || {}))[0]!, "Plain");
    tree = render(onCreate);
    const create = all(tree, (n) => n.type === "button" && n.props?.class === "solid-btn").pop()!;
    (create.props!.onClick as () => void)();
    expect(onCreate).toHaveBeenCalledWith("Plain", "", "");
  });
});
