import { describe, expect, it, vi } from "vitest";

vi.mock("preact/hooks", () => ({
  useState: (initial: unknown) => [initial, () => undefined],
  useEffect: () => undefined,
  useRef: (initial: unknown) => ({ current: initial }),
}));
vi.mock("./use-timer-lease", () => ({ useAlive: () => () => true }));

import { SecretField, credT, parseCredentials, testOutcome } from "./ProviderCredentials";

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
  if (test(vnode)) return vnode;
  return find(vnode.props?.children, test);
}

describe("G-82 a provider's key saved from Settings → Compute", () => {
  it("reads which secrets are set, never a value", () => {
    const view = parseCredentials({
      provider: "nvidia",
      test_available: true,
      secrets: [
        { name: "NVIDIA_API_KEY", configured: true, source: "saved", value: "leak" },
        { name: "NGC_API_KEY", configured: false, source: null },
        { bogus: 1 },
      ],
    })!;
    expect(view.secrets).toEqual([
      { name: "NVIDIA_API_KEY", configured: true, source: "saved" },
      { name: "NGC_API_KEY", configured: false, source: null },
    ]);
    expect(JSON.stringify(view)).not.toContain("leak");
  });

  it("is a password field with Save, and Clear only for a saved key", () => {
    const onSave = vi.fn();
    const saved = SecretField({ row: { name: "NVIDIA_API_KEY", configured: true, source: "saved" }, busy: false, onSave });
    const input = find(saved, (n) => n.type === "input")!;
    expect(input.props!.type).toBe("password");
    expect(input.props!.autocomplete).toBe("off");
    expect(textOf(saved)).toContain(credT("cred.NVIDIA_API_KEY"));
    expect(textOf(saved)).toContain(credT("cred.saved"));
    const clear = find(saved, (n) => n.props?.["data-action"] === "clear-secret")!;
    (clear.props!.onClick as () => void)();
    expect(onSave).toHaveBeenCalledWith("NVIDIA_API_KEY", "");
    // An environment key cannot be cleared here: the environment owns it.
    const env = SecretField({ row: { name: "NVIDIA_API_KEY", configured: true, source: "environment" }, busy: false, onSave });
    expect(find(env, (n) => n.props?.["data-action"] === "clear-secret")).toBeNull();
    expect(textOf(env)).toContain(credT("cred.env"));
  });

  it("says what the connection test found", () => {
    expect(testOutcome({ ok: true, code: "ok", status: 200 })).toEqual({ text: credT("cred.test.ok", "200"), err: false });
    expect(testOutcome({ ok: false, code: "key_refused", status: 401 })!.text).toBe(credT("cred.test.key_refused", "401"));
    expect(testOutcome({ ok: false, code: "not_configured", secret: "NVIDIA_API_KEY" })!.text).toBe(
      credT("cred.test.not_configured", "NVIDIA_API_KEY"),
    );
    expect(testOutcome({ ok: false, code: "weird" })!.err).toBe(true);
  });
});
