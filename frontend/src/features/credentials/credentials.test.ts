import { describe, expect, it, vi } from "vitest";

// G-94: keys were scattered over five Settings pages and some had none.
// Settings -> Credentials lists them all, says where each is managed, saves
// its own entries write-only, and never shows a saved value.

const sent = vi.hoisted(() => [] as Array<{ path: string; init?: RequestInit }>);
const role = vi.hoisted(() => ({ readOnly: false }));
vi.mock("preact/hooks", () => ({
  useState: (initial: unknown) => [initial, () => undefined],
  useEffect: () => undefined,
  useRef: (initial: unknown) => ({ current: initial }),
}));
vi.mock("../customize/api", () => ({
  api: vi.fn(async (path: string, init?: RequestInit) => {
    sent.push({ path, init });
    return { credentials: [], backend: "keychain" };
  }),
  apiErrorText: String,
}));
vi.mock("../customize/roles", async (original) => ({
  ...(await original<typeof import("../customize/roles")>()),
  settingsReadOnly: () => role.readOnly,
}));
const opened = vi.hoisted(() => [] as unknown[]);
vi.mock("../customize/actions", async (original) => ({
  ...(await original<typeof import("../customize/actions")>()),
  openCust: (tab?: string) => opened.push(tab),
}));

import { CredentialRows, CredentialsLink } from "../../components/customize/CredentialsTab";
import { CUST_TABS, OPERATOR_TABS } from "../customize/tabs";
import {
  addCustomCredential,
  groupCredentials,
  removeCredential,
  sanitizeCredentials,
  saveCredential,
} from "./credentials";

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

const RAW = {
  backend: "keychain",
  credentials: [
    { id: "github_token", group: "code", label: "GitHub token", configured: true, source: "saved", managed_on: "credentials", sent_to: "api.github.com" },
    { id: "llm_api_key", group: "models", label: "Model API key", configured: true, source: "environment", managed_on: "models" },
    { id: "tavily_api_key", group: "search", label: "Tavily API key", configured: false, source: "none", managed_on: "network" },
    { id: "custom_LAB", group: "custom", label: "LAB", configured: true, source: "saved", managed_on: "credentials", sent_to: "" },
    // A value the server would never send is not kept either.
    { id: "", label: "nameless" },
  ],
};

describe("Settings -> Credentials (G-94)", () => {
  const list = sanitizeCredentials(RAW);

  it("keeps the list in a fixed group order", () => {
    expect(list.credentials.map((row) => row.id)).toEqual(["github_token", "llm_api_key", "tavily_api_key", "custom_LAB"]);
    expect(groupCredentials(list.credentials).map((g) => g.group)).toEqual(["models", "search", "code", "custom"]);
  });

  it("is an operator's tab", () => {
    expect(CUST_TABS).toContain("credentials");
    expect(OPERATOR_TABS.has("credentials")).toBe(true);
  });

  it("points at the page that manages a credential, and saves its own write-only", () => {
    const tree = expand(CredentialRows({ list, onChange: () => undefined }));
    const manage = all(tree, (n) => n.type === "button" && !!n.props && "data-cred-manage" in n.props);
    expect(manage.map((n) => n.props?.["data-cred-manage"])).toEqual(["models", "network"]);
    (manage[0]!.props!.onClick as () => void)();
    expect(opened.at(-1)).toBe("models");
    expect(textOf(tree)).toContain("Set by the server's environment");
    const fields = all(tree, (n) => n.type === "input");
    expect(fields).toHaveLength(2);
    for (const field of fields) {
      expect(field.props?.type).toBe("password");
      expect(field.props?.value).toBe("");
      expect(field.props?.autocomplete).toBe("off");
    }
    expect(textOf(tree)).toContain("Sent only to api.github.com");
    expect(textOf(tree)).toContain("nothing reads it yet");
    // Remove only where something is saved.
    expect(all(tree, (n) => !!n.props && "data-cred-remove" in n.props)).toHaveLength(2);
  });

  it("sends a value once, by PUT, POST or DELETE, and reads back only the list", async () => {
    await saveCredential("github_token", "tok");
    await removeCredential("custom_LAB");
    await addCustomCredential("LAB", "v");
    expect(sent.map((s) => [s.init?.method, s.path])).toEqual([
      ["PUT", "/credentials/github_token"],
      ["DELETE", "/credentials/custom_LAB"],
      ["POST", "/credentials/custom"],
    ]);
    expect(JSON.parse(String(sent[0]!.init?.body))).toEqual({ value: "tok" });
  });

  it("other pages link to it, except for a team member", () => {
    expect(textOf(expand(CredentialsLink()))).toContain("Settings → Credentials");
    role.readOnly = true;
    expect(CredentialsLink()).toBeNull();
    role.readOnly = false;
  });
});
