import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

// Settings -> Network values that change while the daemon runs
// (`GET`/`PUT /network/settings`), rendered without a DOM: hooks are a
// cursor over an array, as in switches.test.tsx.

const hookState: unknown[] = [];
let hookCursor = 0;

vi.mock("preact/hooks", () => ({
  useState: (initial: unknown) => {
    const index = hookCursor++;
    if (hookState.length === index) {
      hookState.push(typeof initial === "function" ? (initial as () => unknown)() : initial);
    }
    return [
      hookState[index],
      (value: unknown) => {
        hookState[index] =
          typeof value === "function" ? (value as (prev: unknown) => unknown)(hookState[index]) : value;
      },
    ];
  },
}));

const mocks = vi.hoisted(() => ({ fetch: vi.fn(), hint: vi.fn() }));
vi.mock("../../i18n", () => ({
  LANG: "en",
  t: (key: string) => ({ "common.save": "Save", "common.saving": "Saving…" })[key] || key,
  tOptional: () => null,
  onLanguageChange: () => () => undefined,
}));
vi.mock("../../features/customize/host", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../features/customize/host")>()),
  hint: mocks.hint,
}));

import {
  CategoryToggle,
  ContactEmailSetting,
  EgressModeSetting,
  InstallSourcesSetting,
  readNetworkSettings,
  type NetworkSettings,
} from "./NetworkSettings";

type Node = { type?: unknown; props?: Record<string, unknown> & { children?: unknown } };

function walk(node: unknown, out: Node[] = []): Node[] {
  if (Array.isArray(node)) {
    node.forEach((child) => walk(child, out));
    return out;
  }
  if (!node || typeof node !== "object") return out;
  const current = node as Node;
  if (typeof current.type === "function") {
    walk((current.type as (p: unknown) => unknown)(current.props), out);
    return out;
  }
  out.push(current);
  walk(current.props?.children, out);
  return out;
}

function text(node: unknown): string {
  if (Array.isArray(node)) return node.map(text).join("");
  if (node == null || typeof node === "boolean") return "";
  if (typeof node !== "object") return String(node);
  const current = node as Node;
  if (typeof current.type === "function") return text((current.type as (p: unknown) => unknown)(current.props));
  return text(current.props?.children);
}

const response = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status });

async function settle(): Promise<void> {
  for (let i = 0; i < 10; i += 1) await Promise.resolve();
  await new Promise((resolve) => setTimeout(resolve, 0));
}

const body = (install: Record<string, unknown>) => ({
  egress: { mode: "off", source: "default", env_value: null, modes: ["off", "allowlist"] },
  install: { proxy_url: "", conda_channel_alias: "", pypi_index_url: "", env_overrides: {}, ...install },
});

let saved: NetworkSettings | null = null;

function render(state: NetworkSettings, readOnly = false): Node[] {
  hookCursor = 0;
  return walk(
    InstallSourcesSetting({ state: state.install, readOnly, onSaved: (next) => (saved = next) }),
  );
}

const inputs = (tree: Node[]) => tree.filter((node) => node.type === "input");
const saveButton = (tree: Node[]) =>
  tree.find((node) => node.type === "button" && node.props?.["data-action"] === "network-install-save");

beforeEach(() => {
  hookState.length = 0;
  hookCursor = 0;
  saved = null;
  mocks.fetch.mockReset();
  mocks.hint.mockReset();
  vi.stubGlobal("fetch", mocks.fetch);
});
afterEach(() => {
  vi.unstubAllGlobals();
});

describe("G-26: proxy and package mirrors", () => {
  const state = readNetworkSettings(
    body({ pypi_index_url: "https://pypi.mirror.example/simple", env_overrides: { proxy_url: "HTTPS_PROXY" } }),
  )!;

  it("shows the three fields, their stored values and a server variable that wins", () => {
    const tree = render(state);
    const fields = inputs(tree);
    expect(fields.map((field) => field.props!.id)).toEqual([
      "network-proxy-url",
      "network-conda-channel-alias",
      "network-pypi-index-url",
    ]);
    expect(fields.map((field) => field.props!.value)).toEqual(["", "", "https://pypi.mirror.example/simple"]);
    const page = tree.map((node) => text(node.props?.children)).join("\n");
    expect(page).toContain("Proxy address");
    expect(page).toContain("Conda mirror (channel alias)");
    expect(page).toContain("HTTPS_PROXY is set on this server and is used instead.");
    expect(page).toContain("package installs and environment builds");
    // Every field has a label pointing at it.
    const labels = tree.filter((node) => node.type === "label").map((node) => node.props!.for);
    expect(labels).toEqual(fields.map((field) => field.props!.id));
  });

  it("saves the three values together and takes the answer", async () => {
    mocks.fetch.mockImplementation(() =>
      Promise.resolve(response(body({ conda_channel_alias: "https://conda.mirror.example/anaconda" }))),
    );
    let tree = render(state);
    const conda = inputs(tree)[1]!;
    (conda.props!.onInput as (e: unknown) => void)({ target: { value: " https://conda.mirror.example/anaconda " } });
    tree = render(state);
    (saveButton(tree)!.props!.onClick as () => void)();
    await settle();
    const [url, init] = mocks.fetch.mock.calls[0]!;
    expect(url).toBe("/api/v1/network/settings");
    expect((init as RequestInit).method).toBe("PUT");
    expect(JSON.parse(String((init as RequestInit).body))).toEqual({
      proxy_url: "",
      conda_channel_alias: "https://conda.mirror.example/anaconda",
      pypi_index_url: "https://pypi.mirror.example/simple",
    });
    expect(saved!.install.values.conda_channel_alias).toBe("https://conda.mirror.example/anaconda");
    const page = render(saved!)
      .map((node) => text(node.props?.children))
      .join("\n");
    expect(page).toContain("Proxy and mirrors saved");
  });

  it("says where credentials go when a URL carries them", async () => {
    mocks.fetch.mockImplementation(() =>
      Promise.resolve(
        response({ error: "proxy_url: a URL with a user name or password is not saved here", code: "credentials_in_url" }, 400),
      ),
    );
    const tree = render(state);
    (saveButton(tree)!.props!.onClick as () => void)();
    await settle();
    const page = render(state)
      .map((node) => text(node.props?.children))
      .join("\n");
    expect(page).toContain("keep credentials in the secret store");
    expect(saved).toBeNull();
  });

  it("is read-only for a team member", () => {
    const tree = render(state, true);
    expect(inputs(tree).every((field) => field.props!.disabled === true)).toBe(true);
    expect(saveButton(tree)).toBeUndefined();
  });

  it("reads a body without the install object as empty, and one without egress as nothing", () => {
    const parsed = readNetworkSettings({ egress: { mode: "allowlist", source: "setting" } })!;
    expect(parsed.install.values).toEqual({ proxy_url: "", conda_channel_alias: "", pypi_index_url: "" });
    expect(parsed.install.envOverrides).toEqual({});
    expect(readNetworkSettings({})).toBeNull();
  });
});

describe("G-96: contact email", () => {
  const withContact = (email: string) =>
    readNetworkSettings({ ...body({}), contact: { email, recipients: ["eutils.ncbi.nlm.nih.gov"] } })!;

  function renderContact(state: NetworkSettings, readOnly = false): Node[] {
    hookCursor = 0;
    return walk(ContactEmailSetting({ state: state.contact, readOnly, onSaved: (next) => (saved = next) }));
  }

  it("says exactly where the address goes, next to the field", () => {
    const tree = renderContact(withContact(""));
    const page = tree.map((node) => text(node.props?.children)).join("\n");
    expect(page).toContain(
      "Sent only with the agent's requests to NCBI E-utilities (email and tool parameters), Crossref and OpenAlex (mailto parameter) and Europe PMC (email parameter)",
    );
    expect(page).toContain("Never sent anywhere else");
    const input = tree.find((node) => node.type === "input")!;
    expect(input.props!.type).toBe("email");
    expect(tree.find((node) => node.type === "label")!.props!.for).toBe(input.props!.id);
  });

  it("saves the trimmed address", async () => {
    mocks.fetch.mockImplementation(() =>
      Promise.resolve(response({ ...body({}), contact: { email: "pi@example.org", recipients: [] } })),
    );
    let tree = renderContact(withContact(""));
    (tree.find((node) => node.type === "input")!.props!.onInput as (e: unknown) => void)({
      target: { value: " pi@example.org " },
    });
    tree = renderContact(withContact(""));
    (tree.find((node) => node.props?.["data-action"] === "network-contact-save")!.props!.onClick as () => void)();
    await settle();
    expect(JSON.parse(String((mocks.fetch.mock.calls[0]![1] as RequestInit).body))).toEqual({
      contact_email: "pi@example.org",
    });
    expect(saved!.contact.email).toBe("pi@example.org");
  });

  it("is read-only for a team member", () => {
    const tree = renderContact(withContact("pi@example.org"), true);
    expect(tree.find((node) => node.type === "input")!.props!.disabled).toBe(true);
    expect(tree.find((node) => node.props?.["data-action"] === "network-contact-save")).toBeUndefined();
  });
});

describe("G-87: allowlist categories and the ask mode", () => {
  const withCategories = (enabled: boolean) =>
    readNetworkSettings({
      egress: { mode: "ask", source: "default", env_value: null, modes: ["off", "ask", "allowlist"] },
      categories: [
        { id: "ncbi", name: "NCBI / NIH", enabled, domains: ["ncbi.nlm.nih.gov"] },
        { name: "no id" },
      ],
    })!;

  function renderToggle(state: NetworkSettings, readOnly = false): Node {
    hookCursor = 0;
    return CategoryToggle({
      category: state.categories[0]!,
      label: "NCBI / NIH",
      readOnly,
      onSaved: (next) => (saved = next),
    }) as Node;
  }

  it("reads the categories with their hosts, dropping one without an id", () => {
    const parsed = withCategories(true);
    expect(parsed.categories).toEqual([
      { id: "ncbi", name: "NCBI / NIH", enabled: true, domains: ["ncbi.nlm.nih.gov"] },
    ]);
  });

  it("a switch writes only its own category", async () => {
    mocks.fetch.mockImplementation(() =>
      Promise.resolve(
        response({
          egress: { mode: "ask", source: "default", modes: ["off", "ask", "allowlist"] },
          categories: [{ id: "ncbi", name: "NCBI / NIH", enabled: false, domains: [] }],
        }),
      ),
    );
    const toggle = renderToggle(withCategories(true));
    expect(toggle.props!.on).toBe(true);
    expect(toggle.props!.label).toBe("NCBI / NIH");
    (toggle.props!.onClick as () => void)();
    await settle();
    expect(JSON.parse(String((mocks.fetch.mock.calls[0]![1] as RequestInit).body))).toEqual({
      categories: { ncbi: false },
    });
    expect(saved!.categories[0]!.enabled).toBe(false);
    expect(mocks.hint).toHaveBeenCalledWith("NCBI / NIH: off");
  });

  it("is locked for a team member and writes nothing", async () => {
    const toggle = renderToggle(withCategories(true), true);
    expect(toggle.props!.disabled).toBe(true);
    (toggle.props!.onClick as () => void)();
    await settle();
    expect(mocks.fetch).not.toHaveBeenCalled();
  });

  it("names the ask mode and says what it does", () => {
    hookCursor = 0;
    const tree = walk(
      EgressModeSetting({ state: withCategories(true).egress, readOnly: false, onSaved: () => undefined }),
    );
    const page = tree.map((node) => text(node.props?.children)).join("\n");
    expect(page).toContain("Ask outside the lists (default)");
    expect(page).toContain("An unattended run is refused");
    const labels = tree.filter((node) => node.type === "button").map((node) => text(node.props?.children));
    expect(labels).toEqual(["Off", "Ask outside the lists", "Allowlist only"]);
  });
});

describe("G-86: one sentence per section, the rest behind a disclosure", () => {
  it("the mode row says one sentence and keeps the rest in a closed Learn more", () => {
    for (const mode of ["off", "ask", "allowlist"]) {
      hookCursor = 0;
      const state = readNetworkSettings({
        egress: { mode, source: "setting", modes: ["off", "ask", "allowlist"] },
      })!;
      const tree = walk(EgressModeSetting({ state: state.egress, readOnly: false, onSaved: () => undefined }));
      const info = tree.find((node) => node.props?.class === "info")!;
      const sentence = text(
        (info.props!.children as unknown[]).find((child) => (child as Node)?.props?.class === "ds"),
      );
      // One sentence: a single full stop (or 。) at the end.
      expect(sentence.replace(/[.。]$/, "")).not.toMatch(/[.。] /);
      const more = tree.find((node) => node.type === "details")!;
      expect(more.props!.class).toBe("net-more");
      expect(more.props!.open).toBeUndefined();
      expect(text(more.props!.children)).toContain("Learn more");
    }
  });
});
