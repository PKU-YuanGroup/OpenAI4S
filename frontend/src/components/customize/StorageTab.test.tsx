import { describe, expect, it, vi } from "vitest";

vi.mock("preact/hooks", () => ({
  useState: (initial: unknown) => [initial, () => undefined],
  useEffect: () => undefined,
  useRef: (initial: unknown) => ({ current: initial }),
}));

import { UsageRow, parseUsage, storageT } from "./StorageTab";

type VNode = { type?: unknown; props?: Record<string, unknown> & { children?: unknown } };

function textOf(node: unknown): string {
  if (node == null || typeof node === "boolean") return "";
  if (typeof node === "string" || typeof node === "number") return String(node);
  if (Array.isArray(node)) return node.map(textOf).join("");
  const vnode = node as VNode;
  if (typeof vnode.type === "function") return textOf((vnode.type as (p: unknown) => unknown)(vnode.props || {}));
  return textOf(vnode.props?.children);
}

function find(node: unknown, test: (n: VNode) => boolean): VNode | null {
  if (Array.isArray(node)) {
    for (const child of node) {
      const hit = find(child, test);
      if (hit) return hit;
    }
    return null;
  }
  if (!node || typeof node !== "object") return null;
  const vnode = node as VNode;
  if (typeof vnode.type === "function") return find((vnode.type as (p: unknown) => unknown)(vnode.props || {}), test);
  if (test(vnode)) return vnode;
  return find(vnode.props?.children, test);
}

const MIB = 1024 * 1024;

describe("G-85 Settings → Storage", () => {
  it("reads the usage defensively", () => {
    const usage = parseUsage({
      data_dir: "/data",
      total_bytes: 3 * MIB,
      truncated: false,
      scanned_at: 1,
      categories: [{ id: "artifacts", bytes: 2 * MIB, files: 4 }, { id: 7 }, { id: "cache", bytes: MIB, files: 1, clearable: true }],
    })!;
    expect(usage.categories.map((c) => [c.id, c.clearable])).toEqual([
      ["artifacts", false],
      ["cache", true],
    ]);
    expect(parseUsage({ error: "admin_only" })).toBeNull();
  });

  it("names each category with its size, share and file count", () => {
    const tree = UsageRow({ row: { id: "artifacts", bytes: 2 * MIB, files: 4, clearable: false }, total: 4 * MIB });
    const text = textOf(tree);
    expect(text).toContain(storageT("storage.cat.artifacts"));
    expect(text).toContain("2.0 MB");
    expect(text).toContain(storageT("storage.files", 4));
    const fill = find(tree, (n) => String(n.props?.class || "") === "storage-bar-fill")!;
    expect((fill.props!.style as { width: string }).width).toBe("50%");
    expect(find(tree, (n) => n.props?.["data-action"] === "clear-cache")).toBeNull();
  });

  it("offers Clear only on the cache, and only when it holds something", () => {
    const onClear = vi.fn();
    const full = UsageRow({ row: { id: "cache", bytes: MIB, files: 1, clearable: true }, total: 4 * MIB, onClear });
    const button = find(full, (n) => n.props?.["data-action"] === "clear-cache")!;
    (button.props!.onClick as () => void)();
    expect(onClear).toHaveBeenCalled();
    const empty = UsageRow({ row: { id: "cache", bytes: 0, files: 0, clearable: true }, total: 4 * MIB, onClear });
    expect(find(empty, (n) => n.props?.["data-action"] === "clear-cache")).toBeNull();
  });

  it("has every category's name and description in both languages", () => {
    for (const id of ["artifacts", "versions", "workspaces", "environments", "cache", "logs", "history", "database", "other"]) {
      expect(storageT("storage.cat." + id)).not.toBe("storage.cat." + id);
      expect(storageT("storage.cat." + id + ".ds")).not.toBe("storage.cat." + id + ".ds");
    }
  });
});
