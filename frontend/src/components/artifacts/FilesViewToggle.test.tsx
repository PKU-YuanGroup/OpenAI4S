import { afterEach, describe, expect, it, vi } from "vitest";

vi.mock("preact/hooks", () => ({
  useState: (initial: unknown) => [initial, () => undefined],
  useEffect: () => undefined,
}));

import { filesView, setFilesView } from "../../features/artifacts/state";
import { resetStoreFields } from "../../stores/signal-field";
import { FilesPanel } from "./FilesPanel";

type VNode = { type?: unknown; props?: Record<string, unknown> & { children?: unknown } };

function findAll(tree: unknown, match: (node: VNode) => boolean, out: VNode[] = []): VNode[] {
  if (Array.isArray(tree)) {
    for (const child of tree) findAll(child, match, out);
    return out;
  }
  if (!tree || typeof tree !== "object") return out;
  const node = tree as VNode;
  if (match(node)) out.push(node);
  findAll(node.props?.children, match, out);
  return out;
}

function toggleButtons(): VNode[] {
  const [group] = findAll(FilesPanel(), (node) => node.props?.class === "files-view-toggle");
  expect(group?.props?.role).toBe("group");
  return findAll(group?.props?.children, (node) => node.type === "button");
}

describe("G-112 the Files grid/list switch", () => {
  afterEach(() => {
    setFilesView("grid");
    resetStoreFields();
  });

  it("offers Grid and List, says which is on, and switches the layout", () => {
    setFilesView("grid");
    let [grid, list] = toggleButtons();
    expect(grid?.props?.["data-view"]).toBe("grid");
    expect(grid?.props?.["aria-pressed"]).toBe(true);
    expect(list?.props?.["aria-pressed"]).toBe(false);
    expect(list?.props?.type).toBe("button");
    (list?.props?.onClick as () => void)();
    expect(filesView.value).toBe("list");
    [grid, list] = toggleButtons();
    expect(list?.props?.class).toBe("seg-btn active");
    expect(grid?.props?.["aria-pressed"]).toBe(false);
  });
});
