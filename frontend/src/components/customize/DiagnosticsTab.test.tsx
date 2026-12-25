import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const hookState: unknown[] = [];
let hookCursor = 0;
const effects: Array<() => void> = [];
const cleanups: Array<() => void> = [];

vi.mock("preact/hooks", () => ({
  useState: (initial: unknown) => {
    const index = hookCursor++;
    if (hookState.length === index) hookState.push(initial);
    return [hookState[index], (value: unknown) => {
      hookState[index] = typeof value === "function" ? (value as (prev: unknown) => unknown)(hookState[index]) : value;
    }];
  },
  useRef: (initial: unknown) => {
    const index = hookCursor++;
    if (hookState.length === index) hookState.push({ current: initial });
    return hookState[index];
  },
  useEffect: (fn: () => void | (() => void), deps: unknown[]) => {
    const index = hookCursor++;
    const old = hookState[index] as unknown[] | undefined;
    if (old && deps.every((value, i) => value === old[i])) return;
    hookState[index] = deps;
    effects.push(() => { const cleanup = fn(); if (cleanup) cleanups.push(cleanup); });
  },
}));

const mocks = vi.hoisted(() => ({
  checks: vi.fn(), passive: vi.fn(), settings: vi.fn(), fetch: vi.fn(), custTab: vi.fn(),
  alive: (): boolean => true, lang: "en",
}));
vi.mock("../../features/customize/actions", () => ({ custTab: (...args: unknown[]) => mocks.custTab(...args) }));
vi.mock("../../i18n", () => ({ get LANG() { return mocks.lang; }, t: (key: string) => key }));
vi.mock("./use-timer-lease", () => ({ useAlive: () => mocks.alive }));

import { DiagnosticsTab } from "./DiagnosticsTab";
import { EgressModeSetting } from "./NetworkSettings";
import { copyFailedText } from "../../features/chrome/clipboard";
import { api, runDiagnosticsChecks } from "../../features/customize/api";
import { CUST_LOAD_TIMEOUT_MS } from "../../features/customize/load";
import {
  customizeGeneration, diagnosticsAttempt, diagnosticsConfigRevision,
  diagnosticsFailure, diagnosticsRequest, diagnosticsResult,
} from "../../features/customize/state";

type Node = { type?: unknown; props?: Record<string, unknown> & { children?: unknown; onClick?: () => void; disabled?: boolean } };
const response = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status });
const valid = (name = "model", status = "fail", detail = "missing key") => ({
  status, request_id: "req-checks", checks: [{ name, status, detail, remedy: "Configure a model credential", facts: { provider: "example" } }],
});
function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason: unknown) => void;
  const promise = new Promise<T>((yes, no) => { resolve = yes; reject = no; });
  return { promise, resolve, reject };
}
function render(): Node { hookCursor = 0; return DiagnosticsTab() as Node; }
function flushEffects() { effects.splice(0).forEach((effect) => effect()); }
function walk(node: unknown, visit: (current: Node) => void): void {
  if (Array.isArray(node)) { node.forEach((child) => walk(child, visit)); return; }
  if (!node || typeof node !== "object") return;
  const current = node as Node;
  visit(current);
  walk(current.props?.children, visit);
}
function nodes(tree: unknown, predicate: (node: Node) => boolean): Node[] {
  const found: Node[] = [];
  walk(tree, (node) => { if (predicate(node)) found.push(node); });
  return found;
}
function tagged(tree: unknown, key: string, value?: string): Node[] {
  return nodes(tree, (node) => value === undefined ? key in (node.props || {}) : node.props?.[key] === value);
}
function click(tree: unknown, key: string, value?: string) {
  const node = tagged(tree, key, value)[0];
  expect(node).toBeTruthy();
  node?.props?.onClick?.();
}
function content(node: unknown): string {
  if (Array.isArray(node)) return node.map(content).join("");
  if (typeof node === "string" || typeof node === "number") return String(node);
  return node && typeof node === "object" ? content((node as Node).props?.children) : "";
}
async function settled() { await vi.waitFor(() => expect(diagnosticsRequest.value).toBeNull()); }
async function check() { const tree = render(); click(tree, "data-diagnostics-run"); await settled(); return render(); }
function remount() {
  cleanups.splice(0).forEach((cleanup) => cleanup());
  hookState.length = 0;
  effects.length = 0;
  customizeGeneration.value += 1;
  mocks.alive = () => true;
}

beforeEach(() => {
  hookState.length = 0; hookCursor = 0; effects.length = 0; cleanups.length = 0;
  mocks.checks.mockReset().mockResolvedValue(response(valid()));
  mocks.passive.mockReset().mockImplementation(() => Promise.resolve(response({
    security: { kernel_sandbox: "auto", egress: "off" }, environment: {}, request_id: "req-passive",
  })));
  mocks.settings.mockReset().mockImplementation(() => Promise.resolve(response({
    egress: { mode: "allowlist", source: "setting", env_value: null, modes: ["off", "ask", "allowlist"] },
  })));
  mocks.custTab.mockReset(); mocks.lang = "en"; mocks.alive = () => true;
  customizeGeneration.value = 0; diagnosticsAttempt.value = 0; diagnosticsConfigRevision.value = 0;
  diagnosticsResult.value = null; diagnosticsFailure.value = null; diagnosticsRequest.value = null;
  mocks.fetch.mockReset().mockImplementation((url: string) => {
    if (url.endsWith("/diagnostics/status")) return mocks.passive();
    if (url.endsWith("/diagnostics/checks")) return mocks.checks();
    if (url.endsWith("/network/settings")) return mocks.settings();
    return Promise.resolve(response({}));
  });
  vi.stubGlobal("fetch", mocks.fetch);
});
afterEach(() => { cleanups.splice(0).forEach((cleanup) => cleanup()); vi.unstubAllGlobals(); vi.restoreAllMocks(); vi.useRealTimers(); });

describe("DiagnosticsTab request id copy", () => {
  /** A plain-http page: no async clipboard, only the selection copy. */
  function plainHttp(execCopy: boolean) {
    const hint = vi.fn();
    const area = { value: "", style: {}, setAttribute() {}, select() {}, remove() {} };
    vi.stubGlobal("window", { hint });
    vi.stubGlobal("navigator", {});
    vi.stubGlobal("document", {
      body: { appendChild() {} }, activeElement: null, createElement: () => area, execCommand: () => execCopy,
    });
    return { hint, area };
  }
  const copyButton = () => nodes(render(), (node) => node.type === "button" && ["Copy", "Copied"].includes(content(node)))[0]!;
  async function opened() {
    render(); flushEffects();
    // Copy is enabled once the passive status has brought a request id.
    await vi.waitFor(() => expect(copyButton().props!.disabled).toBe(false));
  }

  it("copies over plain http through the selection copy", async () => {
    await opened();
    const { area, hint } = plainHttp(true);
    await (copyButton().props!.onClick as () => Promise<void>)();
    expect(area.value).toBe("req-passive");
    expect(content(copyButton())).toBe("Copied");
    expect(hint).not.toHaveBeenCalled();
  });

  it("says so when no copy happened, and does not claim one", async () => {
    await opened();
    const { hint } = plainHttp(false);
    await (copyButton().props!.onClick as () => Promise<void>)();
    expect(content(copyButton())).toBe("Copy");
    expect(hint).toHaveBeenCalledWith(copyFailedText(), true, undefined);
  });
});

// SET-3: the posture row read "kernel_sandbox=(default) · egress=(default) ·
// secret_store_mode=(default) · compute_confinement=(default)" -- the
// environment echoed. It now says what is in force; the knobs stay below.
describe("DiagnosticsTab resolved posture", () => {
  const RESOLVED = {
    kernel_sandbox: { mode: "auto", backend: "seatbelt", self_test: "not_run" },
    egress: { mode: "off" },
    kernel_network: { state: "none", reason: "egress_off" },
    secret_store: { mode: "auto", backend: "macos-keychain", secure: true },
  };
  // The two network rows. The second one names what it is: an expectation for
  // the next kernel, not a measurement of a running one.
  const APP = { en: "Network egress (app requests)", zh: "网络出口（应用请求）" };
  const KERNEL = {
    en: "Networking for new local kernels (expected, not measured)",
    zh: "新启动的本地内核联网（预计，不是实测）",
  };
  const UNREPORTED = {
    en: "Not enough information: the server did not report this, or reported a value this page does not recognise.",
    zh: "信息不足：服务没有返回这一项，或返回了本页不认识的值。",
  };
  const LANGS = ["en", "zh"] as const;
  async function opened(security: Record<string, unknown>, lang = "en") {
    hookState.length = 0; effects.length = 0;
    mocks.lang = lang;
    mocks.passive.mockImplementation(() => Promise.resolve(response({ security, environment: {}, request_id: "r" })));
    render(); flushEffects();
    await vi.waitFor(() => expect(tagged(render(), "data-diagnostics-posture")).not.toHaveLength(0));
    return render();
  }
  const rows = (tree: unknown) => tagged(tree, "data-diagnostics-posture").map((node) => content(node));

  it("says what the sandbox, egress and credential store resolve to, with the raw knobs secondary", async () => {
    const tree = await opened({
      kernel_sandbox: "(default)", egress: "(default)", secret_store_mode: "(default)", compute_confinement: "(default)",
      resolved: RESOLVED,
    });
    const text = rows(tree);
    expect(text[0]).toBe("Kernel sandboxAutomatic · macOS Seatbelt · its self-test runs with Run checks");
    expect(text[1]).toBe(APP.en + "Not restricted while App networking is on.");
    expect(text[2]).toBe("Networking for new local kernels (expected, not measured)Expected to have no network access. "
      + "The kernel sandbox blocks direct connections, and OpenAI4S provides no proxy while the outbound allowlist is Off.");
    expect(text[3]).toBe("Credential storemacOS Keychain (secure)");
    expect(text).toHaveLength(4);
    // The environment knobs are still there, as a secondary detail line.
    const raw = content(tagged(tree, "data-diagnostics-knobs")[0]);
    expect(raw).toBe("Environment variableskernel_sandbox=(default) · egress=(default) · secret_store_mode=(default) · compute_confinement=(default)");
  });

  it("names a missing sandbox tool, a failed self-test, an allowlist and an unused store, in Chinese too", async () => {
    const tree = await opened({
      resolved: {
        kernel_sandbox: { mode: "enforce", backend: "none", self_test: "not_run" },
        egress: { mode: "allowlist" },
        secret_store: { mode: "auto", backend: "not_resolved" },
      },
    }, "zh");
    expect(rows(tree)).toEqual([
      "内核沙箱必须启用 · 没有找到沙箱工具",
      "网络出口（应用请求）「应用联网」开启时，只允许白名单里的域名。",
      KERNEL.zh + UNREPORTED.zh,
      "凭证存储尚未使用（自动选择）",
    ]);
    const failed = await opened({ resolved: { ...RESOLVED, kernel_sandbox: { mode: "auto", backend: "bubblewrap", self_test: "failed" } } });
    expect(rows(failed)[0]).toBe("Kernel sandboxAutomatic · bubblewrap · its self-test failed on this machine");
  });

  /** Both network rows as the page shows them for `security.resolved`. */
  async function network(resolved: Record<string, unknown>, lang: "en" | "zh") {
    const tree = await opened({ resolved }, lang);
    const row = (key: string) => tagged(tree, "data-diagnostics-posture", key).map(content);
    return { app: row("egress"), kernel: row("kernel_network"), page: content(tree) };
  }
  const STATE = {
    open: { en: "Expected to connect to the internet directly.", zh: "预计可直接联网。" },
    proxy: {
      en: "Expected to reach the allowed hosts through OpenAI4S's own proxy on this machine.",
      zh: "预计经 OpenAI4S 的本机代理访问放行范围。",
    },
    none: { en: "Expected to have no network access.", zh: "预计没有网络通道。" },
    no_cells: {
      en: "Expected to run no cells, so there is no network access either.",
      zh: "预计无法运行单元，因此也不会联网。",
    },
  };
  const NO_REASON = { en: " The reason is not stated here.", zh: "原因未说明。" };

  const NOT_RESTRICTED = { en: "Not restricted while App networking is on.", zh: "「应用联网」开启时不限制。" };

  // The mode rules only while App networking is on, and this answer names that
  // switch only as a reason for the kernel's row.
  it.each([
    ["ask",
      "While App networking is on, reading a page or downloading a file asks first when its host is not already allowed, and a download normally asks for an allowed host too; web search and the science databases do not ask.",
      "「应用联网」开启时，读取网页或下载文件遇到已放行范围之外的网站会先询问，从已放行的网站下载通常也会先询问；网页搜索和科学数据库不询问。"],
    ["allowlist", "Only domains on the allowlist, while App networking is on.", "「应用联网」开启时，只允许白名单里的域名。"],
    ["off", NOT_RESTRICTED.en, NOT_RESTRICTED.zh],
  ])("says what app requests may reach when the mode is %s", async (mode, en, zh) => {
    for (const lang of LANGS) {
      for (const kernel_network of [undefined, { state: "proxy", reason: "seatbelt_loopback_proxy" }]) {
        const { app } = await network({ egress: { mode }, kernel_network }, lang);
        expect(app).toEqual([APP[lang] + { en, zh }[lang]]);
      }
    }
  });

  it.each(["ask", "allowlist", "a mode it does not know"])(
    "says that app requests are refused while App networking is off, whatever the mode: %s", async (mode) => {
      const refused = {
        en: "App networking is switched off: web search, reading pages, downloads and the science databases are refused.",
        zh: "「应用联网」已关闭：网页搜索、读取网页、下载和科学数据库的请求都会被拒绝。",
      };
      for (const lang of LANGS) {
        const { app } = await network({ egress: { mode }, kernel_network: { state: "none", reason: "network_disabled" } }, lang);
        expect(app).toEqual([APP[lang] + refused[lang]]);
      }
    },
  );

  // Every pair the server can answer (`expected_cell_network`), in both languages.
  it.each([
    ["open", "raw_network_or_no_sandbox",
      " Kernels here run without a sandbox, or the server lets them connect directly.",
      "内核没有启用沙箱，或服务器允许内核直接联网。"],
    ["proxy", "seatbelt_loopback_proxy",
      " The macOS sandbox blocks direct connections and lets kernels reach only this proxy.",
      "macOS 沙箱阻止内核直接联网，只放行这个代理。"],
    ["proxy", "bubblewrap_unix_socket_bridge",
      " The Linux sandbox (bubblewrap) blocks direct connections and passes requests to this proxy.",
      "Linux 沙箱（bubblewrap）阻止内核直接联网，只把请求转给这个代理。"],
    ["none", "egress_off",
      " The kernel sandbox blocks direct connections, and OpenAI4S provides no proxy while the outbound allowlist is Off.",
      "内核沙箱阻止直接联网，而出网白名单设为「关闭」时，OpenAI4S 不提供代理。"],
    ["none", "network_disabled",
      " App networking is switched off, which also turns off OpenAI4S's proxy for kernels.",
      "「应用联网」已关闭，OpenAI4S 给内核用的代理也随之停用。"],
    ["none", "team_mode",
      " The kernel sandbox blocks direct connections, and this server runs in team mode, which gives kernels no proxy.",
      "内核沙箱阻止直接联网，而这台服务器处于团队模式，不为内核提供代理。"],
    ["none", "wsl_no_bridge",
      " The kernel sandbox blocks direct connections, and under WSL it cannot use OpenAI4S's proxy.",
      "内核沙箱阻止直接联网，而 WSL 下的沙箱无法使用 OpenAI4S 的代理。"],
    ["none", "unsupported_backend",
      " The kernel sandbox blocks direct connections, and this type of sandbox cannot use OpenAI4S's proxy.",
      "内核沙箱阻止直接联网，而这类沙箱无法使用 OpenAI4S 的代理。"],
    ["no_cells", "sandbox_setting_invalid",
      " The server's kernel sandbox or direct-connection setting is not recognised, so kernels will not start.",
      "服务器上的内核沙箱设置或直接联网设置无法识别，内核将无法启动。"],
    ["no_cells", "sandbox_unavailable",
      " Kernels here must run in a sandbox, and no working one is available, so they will not start.",
      "这台服务器上的内核必须在沙箱里运行，而没有可用的沙箱，内核将无法启动。"],
    ["no_cells", "allowlist_needs_sandbox",
      " With the outbound allowlist set to Allowlist only, a cell runs only when a sandbox is proven to block direct connections, and kernels here have none.",
      "出网白名单设为「仅白名单」时，只有证实沙箱能阻止直接联网，单元才会运行，而这里的内核没有这样的沙箱。"],
    ["no_cells", "platform_unsupported",
      " Kernels do not run on this server's operating system.",
      "服务器的操作系统不支持运行内核。"],
  ] as const)("says how a new kernel is expected to connect, and why: %s, %s", async (state, reason, en, zh) => {
    for (const lang of LANGS) {
      // An older server sends no `if_self_test_fails`; a newer one repeats the
      // state in it where no self-test is outstanding.
      for (const settled of [{}, { if_self_test_fails: state }]) {
        const kernel_network = { state, reason, ...settled };
        const { kernel, page } = await network({ egress: { mode: "ask" }, kernel_network }, lang);
        expect(kernel).toEqual([KERNEL[lang] + STATE[state][lang] + { en, zh }[lang]]);
        expect(page).not.toContain(reason);
      }
    }
  });

  // Whether the sandbox works is known only once a kernel has tested it. Until
  // then the row says what the answer assumes, what a failure would make of it,
  // and where the measured answer is.
  const ASSUMES = {
    en: " This assumes that the sandbox passes its self-test when the kernel starts.",
    zh: "前提是内核启动时的沙箱自检通过。",
  };
  const OTHERWISE = {
    open: {
      en: " If it fails, the kernel starts without a sandbox and connects to the internet directly.",
      zh: "如果不通过，内核会不带沙箱启动，可以直接联网。",
    },
    no_cells: { en: " If it fails, no cell runs.", zh: "如果不通过，单元不会运行。" },
  };
  const MEASURED = {
    en: " The Action Timeline shows what was measured.",
    zh: "以行动时间线里的实测为准。",
  };

  it.each([
    ["proxy", "seatbelt_loopback_proxy", "open"],
    ["proxy", "bubblewrap_unix_socket_bridge", "no_cells"],
    ["none", "egress_off", "open"],
    ["none", "team_mode", "no_cells"],
    ["open", "raw_network_or_no_sandbox", "no_cells"],
  ] as const)("does not promise %s (%s) before a self-test has run: %s if it fails", async (state, reason, otherwise) => {
    for (const lang of LANGS) {
      const settled = await network({ kernel_network: { state, reason, if_self_test_fails: state } }, lang);
      const { kernel, page } = await network({ kernel_network: { state, reason, if_self_test_fails: otherwise } }, lang);
      expect(kernel).toEqual([settled.kernel[0] + ASSUMES[lang] + OTHERWISE[otherwise][lang] + MEASURED[lang]]);
      expect(page).not.toContain(otherwise === "open" ? "if_self_test_fails" : otherwise);
    }
  });

  it("points at the measured answer for an outcome it does not know, and never shows it raw", async () => {
    for (const lang of LANGS) {
      const { kernel, page } = await network(
        { kernel_network: { state: "proxy", reason: "seatbelt_loopback_proxy", if_self_test_fails: "filtered" } }, lang);
      expect(kernel[0]).toContain(STATE.proxy[lang]);
      expect(kernel[0]?.endsWith(ASSUMES[lang] + MEASURED[lang])).toBe(true);
      expect(page).not.toContain("filtered");
    }
  });

  it.each([[null], [["open"]], [{ state: "open" }], [1]])("ignores an outcome that is not text: %j", async (value) => {
    for (const lang of LANGS) {
      const { kernel } = await network(
        { kernel_network: { state: "none", reason: "team_mode", if_self_test_fails: value } }, lang);
      expect(kernel[0]).not.toContain(ASSUMES[lang]);
      expect(kernel[0]).not.toContain(MEASURED[lang]);
    }
  });

  it.each([
    ["none", "egress_off"], ["open", "raw_network_or_no_sandbox"],
  ] as const)("takes the kernel row from the server, not from an app mode of off: %s", async (state, reason) => {
    for (const lang of LANGS) {
      const { app, kernel } = await network({ egress: { mode: "off" }, kernel_network: { state, reason } }, lang);
      expect(app).toEqual([APP[lang] + NOT_RESTRICTED[lang]]);
      expect(kernel).toEqual([expect.stringContaining(KERNEL[lang] + STATE[state][lang])]);
    }
  });

  it.each([
    ["open, a reason it does not know", "open", "vpn_split_tunnel"],
    ["proxy, a reason it does not know", "proxy", "vpn_split_tunnel"],
    ["none, a reason it does not know", "none", "vpn_split_tunnel"],
    ["none, a reason that explains another state", "none", "seatbelt_loopback_proxy"],
    ["none, a reason that is not text", "none", ["team_mode"]],
    ["none, no reason", "none", undefined],
  ] as const)("shows the state alone, and never the raw reason, for %s", async (_case, state, reason) => {
    for (const lang of LANGS) {
      const { kernel, page } = await network({ egress: { mode: "ask" }, kernel_network: { state, reason } }, lang);
      expect(kernel).toEqual([KERNEL[lang] + STATE[state][lang] + NO_REASON[lang]]);
      expect(page).not.toContain(String(reason));
    }
  });

  it.each([
    ["values it does not know", { mode: "audit" }, { state: "filtered", reason: "team_mode" }],
    ["a state it does not know, with an outcome it does", { mode: "audit" },
      { state: "filtered", reason: "team_mode", if_self_test_fails: "open" }],
    ["an answer the server could not work out", undefined,
      { state: "unknown", reason: "unknown", if_self_test_fails: "unknown" }],
    ["missing fields", undefined, undefined],
    ["null fields", null, null],
    ["objects without the value", {}, { reason: "team_mode" }],
    ["text where an object belongs", "off", "open"],
    ["lists where an object belongs", ["off"], ["open"]],
    ["lists where text belongs", { mode: ["off"] }, { state: ["open"], reason: "raw_network_or_no_sandbox" }],
    ["objects where text belongs", { mode: { toString: 1 } }, { state: { toString: 1 }, reason: { toString: 1 } }],
  ])("claims neither open nor restricted for %s", async (_case, egress, kernel_network) => {
    for (const lang of LANGS) {
      const { app, kernel, page } = await network({ egress, kernel_network }, lang);
      expect(app).toEqual([APP[lang] + UNREPORTED[lang]]);
      expect(kernel).toEqual([KERNEL[lang] + UNREPORTED[lang]]);
      for (const raw of ["audit", "filtered", "team_mode", "raw_network"]) expect(page).not.toContain(raw);
    }
  });

  it.each([
    ["only the environment knobs", { kernel_sandbox: "auto", egress: "off" }],
    ["a null posture", { resolved: null }],
    ["no posture at all", undefined],
  ])("says so in both network rows when an older server sends %s", async (_case, security) => {
    for (const lang of LANGS) {
      expect(rows(await opened(security as Record<string, unknown>, lang)))
        .toEqual([APP[lang] + UNREPORTED[lang], KERNEL[lang] + UNREPORTED[lang]]);
    }
  });

  it("shows no network row before the status has arrived, and reads it once", async () => {
    const wait = deferred<Response>(); mocks.passive.mockReturnValue(wait.promise);
    render(); flushEffects();
    await vi.waitFor(() => expect(mocks.passive).toHaveBeenCalledTimes(1));
    expect(rows(render())).toEqual([]);
    expect(content(render())).not.toContain("Not enough information");
    wait.resolve(response({ security: { resolved: RESOLVED }, environment: {}, request_id: "r" }));
    await vi.waitFor(() => expect(rows(render())).toHaveLength(4));
    flushEffects();
    expect(mocks.fetch.mock.calls.map(([url, init]) => [url, init.method || "GET"]))
      .toEqual([["/api/v1/diagnostics/status", "GET"]]);
  });

  it.each([
    [403, "Diagnostics are available to the operator only."], [500, "status unavailable"],
  ])("shows no network row when the status read answers %i", async (status, message) => {
    mocks.passive.mockResolvedValue(response({ error: "status unavailable" }, status));
    render(); flushEffects();
    await vi.waitFor(() => expect(tagged(render(), "data-diagnostics-error").map(content)).toEqual([message]));
    expect(rows(render())).toEqual([]);
    expect(content(render())).not.toContain("Not enough information");
  });
});

// A saved network setting changes what the last check measured: the result is
// kept with its time, and only a check the user runs makes it current again.
describe("DiagnosticsTab after a network settings save", () => {
  const CHECKED_AT = 1234567890000;
  const SAVED_AT = CHECKED_AT + 3_600_000;
  const MODES = ["off", "ask", "allowlist"];
  const at = (tree: unknown) => nodes(tree, (node) => node.type === "time").map((node) => node.props?.dateTime);
  const results = (tree: unknown) => tagged(tree, "data-diagnostics-results").map((node) => node.props?.["data-diagnostics-results"]);
  const stale = (tree: unknown) => tagged(tree, "data-diagnostics-stale").map(content);

  /** An hour later, leave for Settings -> Network and choose a mode with that page's own control. */
  async function chooseEgressMode(mode: string) {
    vi.spyOn(Date, "now").mockReturnValue(SAVED_AT);
    remount(); hookCursor = 0;
    const onSaved = vi.fn();
    const setting = EgressModeSetting({
      state: { mode: "ask", source: "setting", envValue: null, modes: MODES }, readOnly: false, onSaved,
    });
    nodes(setting, (node) => node.type === "button")[MODES.indexOf(mode)]?.props?.onClick?.();
    const busy = () => hookState[0];
    expect(busy()).toBe(true);
    await vi.waitFor(() => expect(busy()).toBe(false));
    remount();
    return onSaved;
  }

  beforeEach(() => { vi.spyOn(Date, "now").mockReturnValue(CHECKED_AT); });

  it.each([
    ["en", "Configuration changed — run checks again.", "Previous results"],
    ["zh", "配置已改变，需要重新检查。", "上次结果"],
  ])("keeps the last result and its time, marks it out of date and checks nothing itself (%s)", async (lang, note, previous) => {
    mocks.lang = lang;
    await check();
    const kept = diagnosticsResult.value;
    expect(await chooseEgressMode("allowlist")).toHaveBeenCalledTimes(1);
    render(); flushEffects();
    await vi.waitFor(() => expect(tagged(render(), "data-diagnostics-knobs")).toHaveLength(1));
    const tree = render();
    expect(results(tree)).toEqual(["previous"]);
    expect(stale(tree)).toEqual([note]);
    expect(content(tree)).toContain(previous);
    expect(content(tree)).toContain("missing key");
    expect(at(tree)).toEqual([new Date(CHECKED_AT).toISOString()]);
    expect(diagnosticsResult.value).toBe(kept);
    // The user's check, their save, and one passive read on coming back.
    expect(mocks.fetch.mock.calls.map(([url, init]) => `${init?.method || "GET"} ${url}`)).toEqual([
      "POST /api/v1/diagnostics/checks", "PUT /api/v1/network/settings", "GET /api/v1/diagnostics/status",
    ]);
  });

  it("becomes current again only through a check that succeeds", async () => {
    await check();
    await chooseEgressMode("off");
    mocks.checks.mockResolvedValue(response({ error: "check runner unavailable" }, 500));
    const failed = await check();
    expect(content(failed)).toContain("check runner unavailable");
    expect(results(failed)).toEqual(["previous"]);
    expect(stale(failed)).toHaveLength(1);
    expect(at(failed)).toEqual([new Date(CHECKED_AT).toISOString()]);

    mocks.checks.mockResolvedValue(response(valid("model", "ok", "configured")));
    const fresh = await check();
    expect(results(fresh)).toEqual(["current"]);
    expect(stale(fresh)).toEqual([]);
    expect(at(fresh)).toEqual([new Date(SAVED_AT).toISOString()]);
  });

  it("does not take the answer of a check the save overtook", async () => {
    await check();
    const kept = diagnosticsResult.value;
    const wait = deferred<Response>(); mocks.checks.mockReturnValue(wait.promise);
    click(render(), "data-diagnostics-run");
    await api("/network/settings", { method: "PUT", body: "{}" });
    wait.resolve(response(valid("model", "ok", "measured before the save"))); await settled();
    const tree = render();
    expect(diagnosticsResult.value).toBe(kept);
    expect(content(tree)).not.toContain("measured before the save");
    expect(results(tree)).toEqual(["previous"]);
    expect(stale(tree)).toHaveLength(1);
  });

  it("marks a check out of date when it answers before a save that was already under way", async () => {
    const save = deferred<Response>(); mocks.settings.mockReturnValue(save.promise);
    const saving = api("/network/settings", { method: "PUT", body: "{}" });
    expect(results(await check())).toEqual(["current"]);
    save.resolve(response({})); await saving;
    expect(results(render())).toEqual(["previous"]);
    expect(stale(render())).toHaveLength(1);
  });

  it.each([
    ["OPENAI4S_EGRESS decides the mode", 409, "egress_mode_env_locked"],
    ["the user may not change it", 403, "admin_only"],
    ["the server fails", 500, "internal_error"],
  ])("leaves the last result current when the save is refused because %s", async (_why, status, code) => {
    await check();
    mocks.settings.mockResolvedValue(response({ error: "not saved", code }, status));
    expect(await chooseEgressMode("allowlist")).not.toHaveBeenCalled();
    expect(mocks.settings).toHaveBeenCalledTimes(1);
    expect(results(render())).toEqual(["current"]);
    expect(stale(render())).toEqual([]);
  });

  it("leaves the last result current when the save never reaches the server", async () => {
    await check();
    mocks.settings.mockRejectedValue(new TypeError("offline"));
    expect(await chooseEgressMode("allowlist")).not.toHaveBeenCalled();
    expect(results(render())).toEqual(["current"]);
  });

  it("leaves the last result current when the settings are only read", async () => {
    await check();
    await api("/network/settings");
    expect(mocks.settings).toHaveBeenCalledTimes(1);
    expect(results(render())).toEqual(["current"]);
  });
});

describe("DiagnosticsTab", () => {
  it("opens with one passive GET and no full checks or bundle request", async () => {
    render(); flushEffects();
    await vi.waitFor(() => expect(mocks.passive).toHaveBeenCalledTimes(1));
    render(); flushEffects();
    expect(mocks.fetch.mock.calls.map(([url, init]) => [url, init.method || "GET"]))
      .toEqual([["/api/v1/diagnostics/status", "GET"]]);
  });

  it("renders each status, detail and remedy with the verified per-check setting", async () => {
    mocks.checks.mockResolvedValue(response({ status: "fail", checks: [
      { name: "model", status: "fail", detail: "missing key", remedy: "Configure a model credential" },
      { name: "connectors", status: "warn", detail: "network disabled", remedy: "Enable networking" },
      { name: "remote", status: "warn", detail: "no host", remedy: "Register a host" },
      { name: "runtime", status: "fail", detail: "R unavailable" },
      { name: "disk", status: "ok", detail: "space available" },
    ] }));
    const tree = await check();
    expect(tagged(tree, "data-diagnostic-check")).toHaveLength(5);
    expect(content(tree)).toContain("Configure a model credential");
    for (const button of tagged(tree, "data-diagnostic-setting")) button.props?.onClick?.();
    expect(mocks.custTab.mock.calls.map(([tab]) => tab)).toEqual(["models", "network", "compute", "compute"]);
    expect(mocks.fetch).toHaveBeenCalledTimes(1);
    expect(mocks.fetch.mock.calls[0]?.[1]).toMatchObject({ method: "POST", body: "{}" });
  });

  it("keeps unknown checks and HTML as text, without arbitrary navigation", async () => {
    const html = '<img src=x onerror="alert(1)">';
    mocks.checks.mockResolvedValue(response({ status: "warn", checks: [{
      name: "constructor", status: "warn", detail: html, remedy: "https://untrusted.example/repair", url: "javascript:alert(1)", facts: { html },
    }] }));
    const tree = await check();
    expect(content(tree)).toContain(html);
    expect(content(tree)).toContain("https://untrusted.example/repair");
    expect(tagged(tree, "data-diagnostic-setting")).toHaveLength(0);
    expect(nodes(tree, (node) => "dangerouslySetInnerHTML" in (node.props || {}) || node.type === "img" || node.type === "a")).toHaveLength(0);
  });

  it("limits collapsed facts to 20 keys and 500 characters without losing 0 or false", async () => {
    const facts = Object.fromEntries(Array.from({ length: 25 }, (_, i) => [`key${i}`, i === 0 ? 0 : i === 1 ? false : "x".repeat(800)]));
    mocks.checks.mockResolvedValue(response({ status: "ok", checks: [{ name: "disk", status: "ok", detail: "ready", facts }] }));
    const tree = await check();
    const details = tagged(tree, "data-diagnostic-facts")[0];
    expect(details?.type).toBe("details"); expect(details?.props?.open).toBeUndefined();
    const values = nodes(details, (node) => node.type === "dd").map(content);
    expect(values).toHaveLength(20); expect(values.slice(0, 2)).toEqual(["0", "false"]);
    expect(values.slice(2).every((value) => value.length === 500)).toBe(true);
    expect(content(details)).not.toContain("key20");
  });

  it("blocks repeated clicks synchronously and across tab remounts", async () => {
    const wait = deferred<Response>(); mocks.checks.mockReturnValue(wait.promise);
    const tree = render(); click(tree, "data-diagnostics-run"); click(tree, "data-diagnostics-run");
    expect(mocks.checks).toHaveBeenCalledTimes(1);
    remount(); const next = render(); click(next, "data-diagnostics-run");
    expect(tagged(next, "data-diagnostics-run")[0]?.props?.disabled).toBe(true);
    expect(mocks.checks).toHaveBeenCalledTimes(1);
    wait.resolve(response(valid())); await settled();
    expect(diagnosticsResult.value).toBeNull();
  });

  it("preserves result and its receipt time across tabs, and marks a failed retry as previous", async () => {
    vi.spyOn(Date, "now").mockReturnValue(1234567890000);
    await check(); remount();
    expect(content(render())).toContain("missing key");
    const original = diagnosticsResult.value;
    mocks.checks.mockResolvedValue(response({ error: "operator only", code: "forbidden", request_id: "req-denied" }, 403));
    const tree = await check();
    expect(content(tree)).toContain("operator only");
    expect(tagged(tree, "data-diagnostics-results", "previous")).toHaveLength(1);
    expect(content(tree)).toContain("Previous results");
    expect(diagnosticsResult.value).toBe(original);
    expect(nodes(tree, (node) => node.type === "time")[0]?.props?.dateTime).toBe("2009-02-13T23:31:30.000Z");
    expect(diagnosticsFailure.value?.requestId).toBe("req-denied");
  });

  it("does not let a late passive GET clear a failed explicit check", async () => {
    const passive = deferred<Response>(); mocks.passive.mockReturnValue(passive.promise);
    render(); flushEffects();
    mocks.checks.mockRejectedValue(new DOMException("late", "TimeoutError"));
    await check(); passive.resolve(response({ security: {}, environment: {}, request_id: "late-passive" }));
    await vi.waitFor(() => expect(content(render())).toContain("timed out"));
    expect(diagnosticsResult.value).toBeNull();
  });

  it.each(["success", "failure"])("ignores a check %s after unmount even with an unchanged generation", async (outcome) => {
    const lease = { alive: true }; mocks.alive = () => lease.alive;
    const wait = deferred<Response>(); mocks.checks.mockReturnValue(wait.promise);
    click(render(), "data-diagnostics-run"); lease.alive = false;
    if (outcome === "success") wait.resolve(response(valid())); else wait.reject(new Error("stale failure"));
    await settled();
    expect(diagnosticsResult.value).toBeNull(); expect(diagnosticsFailure.value).toBeNull();
  });

  it("rejects a result overtaken by a configuration save", async () => {
    const wait = deferred<Response>(); mocks.checks.mockReturnValue(wait.promise);
    click(render(), "data-diagnostics-run");
    await api("/network/status", { method: "PUT", body: "{}" });
    wait.resolve(response(valid())); await settled();
    expect(diagnosticsResult.value).toBeNull();
    expect(content(render())).toContain("Configuration changed");
  });

  it("marks cached results as needing recheck after a successful save without running repairs", async () => {
    await check();
    await api("/model-profiles/example", { method: "PATCH", body: "{}" });
    remount(); const tree = render();
    expect(tagged(tree, "data-diagnostics-stale")).toHaveLength(1);
    expect(content(tree)).toContain("Configuration changed");
    expect(mocks.checks).toHaveBeenCalledTimes(1);
    mocks.checks.mockResolvedValue(response(valid("model", "ok", "configured")));
    const fresh = await check();
    expect(tagged(fresh, "data-diagnostics-results", "current")).toHaveLength(1);
    expect(tagged(fresh, "data-diagnostics-stale")).toHaveLength(0);
  });

  it("shows Chinese labels and uses keyboard-native controls", async () => {
    mocks.lang = "zh"; const tree = await check();
    expect(content(tree)).toContain("本次获取时间"); expect(content(tree)).toContain("下一步");
    expect(content(tree)).toContain("失败");
    expect(tagged(tree, "data-diagnostics-run")[0]?.type).toBe("button");
    expect(tagged(tree, "data-diagnostic-setting")[0]?.type).toBe("button");
  });

  it("keeps support bundle download explicit and separate from the check request", async () => {
    const anchor = { href: "", download: "", click: vi.fn(), remove: vi.fn() };
    vi.stubGlobal("document", { createElement: () => anchor, body: { appendChild: vi.fn() } });
    vi.stubGlobal("window", { setTimeout: vi.fn() });
    vi.spyOn(URL, "createObjectURL").mockReturnValue("blob:diagnostics");
    const tree = render(); expect(mocks.fetch).not.toHaveBeenCalled();
    click(tree, "data-diagnostics-bundle"); await settled();
    expect(mocks.fetch.mock.calls.map(([url]) => url)).toEqual(["/api/v1/diagnostics/bundle"]);
    expect(anchor.click).toHaveBeenCalledTimes(1);
    expect(diagnosticsAttempt.value).toBe(0);
  });
});

describe("diagnostics response and configuration contracts", () => {
  it.each([
    {}, { status: "ok", checks: null }, { status: "ok", checks: [{}] },
    { status: "ok", checks: [null] }, { status: "ok", checks: [{ name: "model", status: "success", detail: "ready" }] },
    { status: "ok", checks: [{ name: "model", status: "ok", detail: {} }] },
    { status: "ok", checks: [{ name: "model", status: "fail", detail: "broken" }] },
    { status: "ok", checks: [{ name: "model", status: "ok", detail: "ready", facts: [] }] },
  ])("rejects malformed or contradictory successful reports: %j", async (body) => {
    mocks.checks.mockResolvedValue(response(body));
    await expect(runDiagnosticsChecks()).rejects.toMatchObject({ code: "invalid_response" });
  });

  it("keeps old valid responses without optional remedy/facts compatible", async () => {
    mocks.checks.mockResolvedValue(response({ status: "ok", checks: [{ name: "model", status: "ok", detail: "ready" }] }));
    expect(await runDiagnosticsChecks()).toEqual({ status: "ok", request_id: "", checks: [{ name: "model", status: "ok", detail: "ready" }] });
  });

  it.each([
    ["/model-profiles", "POST"], ["/model-profiles/example", "PATCH"], ["/model-profiles/example/activate", "POST"],
    ["/network/status", "PUT"], ["/network/settings", "PUT"], ["/search/config", "POST"], ["/connectors", "POST"],
    ["/connectors/example/enabled", "PUT"], ["/connectors/example", "DELETE"],
    ["/compute/remote", "POST"], ["/compute/remote/example", "DELETE"], ["/permissions", "POST"],
    ["/doubao-search/config", "POST"], ["/datapro/config", "POST"], ["/volcengine/configure", "POST"],
    ["/models/default", "PUT"], ["/connectors/example", "PUT"],
    ["/ollama-web/config", "PUT"],
  ])("invalidates a successful config save %s %s", async (path, method) => {
    await api(path, { method }); expect(diagnosticsConfigRevision.value).toBe(1);
  });

  it.each([
    ["/model-profiles", "GET"], ["/model-profiles/example/probe", "POST"], ["/connectors/example/probe", "POST"],
    ["/compute/jobs", "POST"], ["/compute/jobs/example/cancel", "POST"], ["/volcengine/refresh", "POST"],
    ["/doubao-search/search", "POST"], ["/datapro/search", "POST"], ["/kernel/install", "POST"],
    ["/network/settings", "GET"],
  ])("does not invalidate for reads/probes/jobs: %s %s", async (path, method) => {
    await api(path, { method }); expect(diagnosticsConfigRevision.value).toBe(0);
  });

  it("does not invalidate a failed config save", async () => {
    mocks.fetch.mockResolvedValue(response({ error: "denied" }, 403));
    await expect(api("/network/status", { method: "PUT" })).rejects.toMatchObject({ status: 403 });
    expect(diagnosticsConfigRevision.value).toBe(0);
  });
});


describe("diagnostics check deadline", () => {
  it("times out a genuinely pending fetch, preserves prior results and permits a fresh retry", async () => {
    await check();
    const original = diagnosticsResult.value;
    const pending = deferred<Response>();
    // Deliberately ignores abort: the client's wait must remain bounded even
    // when a transport cannot acknowledge cancellation immediately.
    mocks.checks.mockReturnValue(pending.promise);
    vi.useFakeTimers();
    click(render(), "data-diagnostics-run");
    const owner = diagnosticsRequest.value;
    await vi.advanceTimersByTimeAsync(CUST_LOAD_TIMEOUT_MS - 1);
    expect(diagnosticsRequest.value).toBe(owner);
    await vi.advanceTimersByTimeAsync(1);
    expect(diagnosticsRequest.value).toBeNull();
    expect(diagnosticsFailure.value?.code).toBe("timeout");
    expect(diagnosticsResult.value).toBe(original);
    expect(content(render())).toContain("timed out");
    expect(tagged(render(), "data-diagnostics-results", "previous")).toHaveLength(1);
    const signal = mocks.fetch.mock.calls[1]?.[1]?.signal as AbortSignal;
    expect(signal?.aborted).toBe(true);
    expect(mocks.checks).toHaveBeenCalledTimes(2);
    expect(vi.getTimerCount()).toBe(0);
    mocks.checks.mockResolvedValue(response(valid("model", "ok", "fresh")));
    click(render(), "data-diagnostics-run");
    await vi.advanceTimersByTimeAsync(0);
    const fresh = diagnosticsResult.value;
    expect(fresh?.report.checks[0]?.detail).toBe("fresh");
    pending.resolve(response(valid("model", "fail", "late old result")));
    await vi.advanceTimersByTimeAsync(0);
    expect(diagnosticsResult.value).toBe(fresh);
    expect(diagnosticsFailure.value).toBeNull();
    expect(vi.getTimerCount()).toBe(0);
  });

  it("bounds response-body reading after headers have already arrived", async () => {
    vi.useFakeTimers();
    const body = deferred<string>();
    const headers = response(valid());
    vi.spyOn(headers, "text").mockReturnValue(body.promise);
    mocks.checks.mockResolvedValue(headers);
    let error: unknown;
    const pending = runDiagnosticsChecks().catch((reason: unknown) => { error = reason; });
    await vi.advanceTimersByTimeAsync(CUST_LOAD_TIMEOUT_MS);
    expect(error).toMatchObject({ name: "TimeoutError" });
    await pending;
    expect((mocks.fetch.mock.calls[0]?.[1]?.signal as AbortSignal)?.aborted).toBe(true);
    expect(vi.getTimerCount()).toBe(0);
    body.resolve(JSON.stringify(valid()));
    await vi.advanceTimersByTimeAsync(0);
  });

  it.each(["success", "HTTP failure", "network failure"])("cleans its timeout after %s", async (outcome) => {
    vi.useFakeTimers();
    if (outcome === "HTTP failure") mocks.checks.mockResolvedValue(response({ error: "forbidden" }, 403));
    if (outcome === "network failure") mocks.checks.mockRejectedValue(new TypeError("offline"));
    await runDiagnosticsChecks().catch(() => undefined);
    const signal = mocks.fetch.mock.calls[0]?.[1]?.signal as AbortSignal;
    expect(signal).toBeInstanceOf(AbortSignal);
    expect(signal.aborted).toBe(false);
    expect(vi.getTimerCount()).toBe(0);
    await vi.advanceTimersByTimeAsync(CUST_LOAD_TIMEOUT_MS);
    expect(signal.aborted).toBe(false);
    expect(mocks.checks).toHaveBeenCalledTimes(1);
  });

  it("retires a timed-out request after unmount without publishing an old failure", async () => {
    vi.useFakeTimers();
    mocks.checks.mockReturnValue(new Promise<Response>(() => {}));
    const lease = { alive: true }; mocks.alive = () => lease.alive;
    click(render(), "data-diagnostics-run");
    lease.alive = false;
    await vi.advanceTimersByTimeAsync(CUST_LOAD_TIMEOUT_MS);
    expect(diagnosticsRequest.value).toBeNull();
    expect(diagnosticsFailure.value).toBeNull();
    expect(diagnosticsResult.value).toBeNull();
    expect(vi.getTimerCount()).toBe(0);
  });
});
