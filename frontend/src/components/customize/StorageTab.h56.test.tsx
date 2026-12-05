import { describe, expect, it, vi } from "vitest";

// H-56: the Storage tab showed "Artifacts 0 B · 0 files" while dozens of
// artifacts sat in the row below, "Artifact versions 22.1 MB · 138 files":
// the first row only counts uploads, imports and save_artifact copies.

vi.mock("preact/hooks", () => ({
  useState: (initial: unknown) => [initial, () => undefined],
  useEffect: () => undefined,
  useRef: (initial: unknown) => ({ current: initial }),
}));

import { LANG } from "../../i18n";
import { UsageRow } from "./StorageTab";

type VNode = { type?: unknown; props?: Record<string, unknown> & { children?: unknown } };

function textOf(node: unknown): string {
  if (node == null || typeof node === "boolean") return "";
  if (typeof node === "string" || typeof node === "number") return String(node);
  if (Array.isArray(node)) return node.map(textOf).join("");
  const vnode = node as VNode;
  if (typeof vnode.type === "function") return textOf((vnode.type as (p: unknown) => unknown)(vnode.props || {}));
  return textOf(vnode.props?.children);
}

const row = (id: string) =>
  textOf(UsageRow({ row: { id, bytes: 0, files: 0, clearable: false }, total: 1 }));

describe("H-56 storage rows say what they count", () => {
  it("names the uploads row for uploads and imports, not for artifacts", () => {
    const text = row("artifacts");
    if (LANG === "zh") {
      expect(text).toContain("上传与导入");
      expect(text).toContain("产物版本");
    } else {
      expect(text).toContain("Uploads and imports");
      expect(text).not.toMatch(/^Artifacts/);
      // Where the artifacts themselves are counted.
      expect(text).toContain("Artifact versions");
    }
  });

  it("says the versions row holds every version, the latest included", () => {
    const text = row("versions");
    if (LANG === "zh") {
      expect(text).toContain("最新版本也在内");
    } else {
      expect(text).toContain("Artifact versions");
      expect(text).toContain("the latest included");
      expect(text).not.toContain("Earlier");
    }
  });
});
