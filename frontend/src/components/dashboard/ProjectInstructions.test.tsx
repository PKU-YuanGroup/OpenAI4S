/**
 * G-32: the project dialog's field for what the agent reads in every session.
 * It was labelled "Agent Context" and its placeholder said where the text goes
 * ("Included in every agent's prompt for this project"), not what to write.
 * It is now named for what it is, offers an example to adapt, and says that
 * the description is not part of the instructions.
 */
import { describe, expect, it, vi } from "vitest";

vi.mock("preact/hooks", () => ({ useEffect: () => undefined }));
vi.mock("../../features/sessions/boot", () => ({ bindWorkbench: () => Promise.resolve() }));
vi.mock("../../features/artifacts/boot", () => ({ finishArtifactsBoot: () => undefined }));
vi.mock("../../features/messages/components", () => ({ HistoryLoadStatus: () => null }));
vi.mock("./ModelSelect", () => ({ ModelKeyNotice: () => null, ModelSelect: () => null }));

import { Shell } from "./Shell";

type VNode = { type?: unknown; props?: Record<string, unknown> & { children?: unknown } };

function find(tree: unknown, match: (node: VNode) => boolean): VNode | null {
  if (Array.isArray(tree)) {
    for (const child of tree) {
      const hit = find(child, match);
      if (hit) return hit;
    }
    return null;
  }
  if (!tree || typeof tree !== "object") return null;
  const node = tree as VNode;
  if (match(node)) return node;
  return find(node.props?.children, match);
}

function text(node: VNode | null): string {
  const kids = node?.props?.children;
  return (Array.isArray(kids) ? kids : [kids]).filter((k) => typeof k === "string").join("");
}

describe("project instructions field (G-32)", () => {
  const tree = Shell();
  const field = find(tree, (n) => n.props?.id === "pm-ctx");
  const label = find(tree, (n) => n.type === "label" && n.props?.for === "pm-ctx");
  const note = find(tree, (n) => n.props?.id === "pm-ctx-help");

  it("is named instructions for the agent, not agent context", () => {
    expect(text(label)).toBe("Project instructions for the agent");
    expect(text(label)).not.toMatch(/context/i);
    // The generated dictionary would rename it back to "Agent Context".
    expect(label?.props?.["data-i18n"]).toBeUndefined();
  });

  it("offers an example to adapt as its placeholder", () => {
    const placeholder = String(field?.props?.placeholder || "");
    expect(placeholder).toMatch(/^For example:/);
    expect(placeholder).not.toMatch(/prompt/i);
    expect(field?.props?.["data-i18n-ph"]).toBeUndefined();
  });

  it("says the description is not part of the instructions", () => {
    expect(field?.props?.["aria-describedby"]).toBe("pm-ctx-help");
    expect(text(note)).toMatch(/description .*not part of the instructions/i);
  });
});
