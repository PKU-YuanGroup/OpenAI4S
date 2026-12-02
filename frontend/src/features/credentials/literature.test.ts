import { describe, expect, it, vi } from "vitest";

// G-95: no place for a library proxy prefix or a publisher text-mining key.
// Credentials -> Literature access holds both: the keys write-only like every
// secret, the proxy prefix as an address the user can read back.

vi.mock("preact/hooks", () => ({
  useState: (initial: unknown) => [initial, () => undefined],
  useEffect: () => undefined,
  useRef: (initial: unknown) => ({ current: initial }),
}));
vi.mock("../customize/api", () => ({ api: vi.fn(), apiErrorText: String }));

import { CredentialRows } from "../../components/customize/CredentialsTab";
import { sanitizeCredentials } from "./credentials";

type VNode = { type?: unknown; props?: Record<string, unknown> & { children?: unknown } };

function expand(node: unknown): unknown {
  if (Array.isArray(node)) return node.map(expand);
  if (!node || typeof node !== "object") return node;
  const vnode = node as VNode;
  if (typeof vnode.type === "function") return expand((vnode.type as (p: unknown) => unknown)(vnode.props));
  return { ...vnode, props: { ...vnode.props, children: expand(vnode.props?.children) } };
}

function all(node: unknown, match: (n: VNode) => boolean, out: VNode[] = []): VNode[] {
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

const LIST = sanitizeCredentials({
  credentials: [
    { id: "elsevier_api_key", group: "literature", label: "Elsevier API key", configured: true, source: "saved", managed_on: "credentials", sent_to: "api.elsevier.com", display: "must-not-show" },
    { id: "wiley_tdm_token", group: "literature", label: "Wiley TDM client token", configured: false, source: "none", managed_on: "credentials", sent_to: "api.wiley.com" },
    { id: "literature_proxy", group: "literature", label: "Library proxy prefix (EZproxy)", configured: true, source: "saved", managed_on: "credentials", sent_to: "", display: "https://login.ezproxy.example.edu/login?url=" },
  ],
});

describe("literature access on the Credentials page (G-95)", () => {
  const tree = expand(CredentialRows({ list: LIST, onChange: () => undefined }));

  it("groups the presets under Literature access", () => {
    const heads = all(tree, (n) => n.type === "h3").map(textOf);
    expect(heads).toEqual(["Literature access"]);
  });

  it("keeps the keys write-only and never carries a value for them", () => {
    expect(LIST.credentials[0]!.display).toBe("");
    const key = all(tree, (n) => n.type === "input" && n.props?.id === "cred-elsevier_api_key")[0]!;
    expect(key.props?.type).toBe("password");
    expect(key.props?.value).toBe("");
    expect(textOf(tree)).toContain("Sent only to api.elsevier.com");
    expect(textOf(tree)).not.toContain("must-not-show");
  });

  it("shows the proxy prefix and takes a URL for it", () => {
    const proxy = all(tree, (n) => n.type === "input" && n.props?.id === "cred-literature_proxy")[0]!;
    expect(proxy.props?.type).toBe("url");
    const row = all(tree, (n) => n.props?.["data-credential"] === "literature_proxy")[0]!;
    expect(textOf(row)).toContain("https://login.ezproxy.example.edu/login?url=");
    expect(textOf(row)).toContain("cannot sign in to the library for you");
  });
});
