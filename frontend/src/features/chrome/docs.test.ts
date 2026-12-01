/**
 * G-43: one documentation entry, in the sidebar footer and the command
 * palette.
 */
import { afterEach, describe, expect, it, vi } from "vitest";

vi.mock("preact/hooks", () => ({ useEffect: () => undefined, useState: (v: unknown) => [v, () => undefined] }));
vi.mock("../sessions/boot", () => ({ bindWorkbench: () => Promise.resolve() }));
vi.mock("../artifacts/boot", () => ({ finishArtifactsBoot: () => undefined }));
vi.mock("../messages/components", () => ({ HistoryLoadStatus: () => null }));
vi.mock("../../components/dashboard/ModelSelect", () => ({ ModelKeyNotice: () => null, ModelSelect: () => null }));

import { Shell } from "../../components/dashboard/Shell";
import { cmdT } from "./commands-copy";
import { DOCS_URL, openDocs } from "./docs";
import { palActions } from "./palette";

type VNode = { type?: unknown; props?: Record<string, unknown> & { children?: unknown } };

function byId(tree: unknown, id: string): VNode | null {
  if (Array.isArray(tree)) {
    for (const child of tree) {
      const hit = byId(child, id);
      if (hit) return hit;
    }
    return null;
  }
  if (!tree || typeof tree !== "object") return null;
  const node = tree as VNode;
  if (node.props?.id === id) return node;
  return byId(node.props?.children, id);
}

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("the documentation entry", () => {
  it("opens the documentation in a new tab without an opener or referrer", () => {
    const open = vi.fn();
    expect(openDocs(open)).toBe(true);
    expect(open).toHaveBeenCalledWith(DOCS_URL, "_blank", "noopener,noreferrer");
    expect(DOCS_URL).toMatch(/^https:\/\//);
  });

  it("is a command in the palette", () => {
    const open = vi.fn();
    vi.stubGlobal("window", { open });
    const docs = palActions().find((item) => item.label === cmdT("cmd.docs"));
    expect(docs).toBeTruthy();
    docs!.run();
    expect(open).toHaveBeenCalledWith(DOCS_URL, "_blank", "noopener,noreferrer");
  });

  it("sits in the sidebar footer as a link to the documentation", () => {
    vi.stubGlobal("location", { pathname: "/" });
    const link = byId(Shell(), "ws-docs");
    expect(link?.type).toBe("a");
    expect(link?.props?.href).toBe(DOCS_URL);
    expect(link?.props?.target).toBe("_blank");
    expect(String(link?.props?.rel)).toContain("noopener");
    expect(link?.props?.["aria-label"]).toBe(cmdT("cmd.docs"));
  });
});
