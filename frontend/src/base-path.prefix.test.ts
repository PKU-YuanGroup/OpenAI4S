/**
 * G-10: the client under a base path, end to end through the real modules.
 *
 * The page is loaded the way a browser loads it under `/bio/`: the shell
 * carries `<meta name="openai4s-base" content="/bio">` and `base-path.ts`
 * reads it once, before any feature module builds a URL. Every API root, the
 * WebSocket, `/static/`, `/ketcher`, `/preview/`, the sandbox preview, the
 * address-bar links and the artifact links drawn from stored message text
 * then carry the prefix, and the code that recognises those links still
 * does. (`base-path.test.ts` covers the default, unprefixed page.)
 */

import { afterEach, beforeAll, describe, expect, it, vi } from "vitest";

const PREFIX = "/bio";

type Mods = {
  base: typeof import("./base-path");
  sessionsApi: typeof import("./features/sessions/api");
  chromeApi: typeof import("./features/chrome/api");
  customizeApi: typeof import("./features/customize/api");
  executionApi: typeof import("./features/execution/api");
  artifactsApi: typeof import("./features/artifacts/api");
  ws: typeof import("./features/ws/connect");
  md: typeof import("./features/md/render");
  links: typeof import("./features/artifacts/links");
  locate: typeof import("./features/artifacts/locate");
  artifactsStore: typeof import("./stores/artifacts");
  frames: typeof import("./islands/frames");
  mol: typeof import("./islands/mol");
  commands: typeof import("./features/chrome/commands");
  team: typeof import("./features/chrome/team");
  dom: typeof import("./features/sessions/dom");
  whatsNew: typeof import("./features/chrome/whats-new");
};

let m: Mods;

beforeAll(async () => {
  vi.resetModules();
  // Only while base-path.ts evaluates: it reads the meta once, as in a page.
  vi.stubGlobal("document", {
    querySelector: (selector: string) =>
      selector === 'meta[name="openai4s-base"]' ? { getAttribute: () => PREFIX } : null,
  });
  const base = await import("./base-path");
  vi.unstubAllGlobals();
  m = {
    base,
    sessionsApi: await import("./features/sessions/api"),
    chromeApi: await import("./features/chrome/api"),
    customizeApi: await import("./features/customize/api"),
    executionApi: await import("./features/execution/api"),
    artifactsApi: await import("./features/artifacts/api"),
    ws: await import("./features/ws/connect"),
    md: await import("./features/md/render"),
    links: await import("./features/artifacts/links"),
    locate: await import("./features/artifacts/locate"),
    artifactsStore: await import("./stores/artifacts"),
    frames: await import("./islands/frames"),
    mol: await import("./islands/mol"),
    commands: await import("./features/chrome/commands"),
    team: await import("./features/chrome/team"),
    dom: await import("./features/sessions/dom"),
    whatsNew: await import("./features/chrome/whats-new"),
  };
}, 30_000);

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("under /bio", () => {
  it("reads the base from the meta", () => {
    expect(m.base.basePath()).toBe(PREFIX);
  });

  it("gives every feature's API root the prefix", () => {
    for (const api of [m.sessionsApi, m.chromeApi, m.customizeApi, m.executionApi, m.artifactsApi, m.ws]) {
      expect(api.API).toBe("/bio/api/v1");
    }
  });

  it("opens the WebSocket under the prefix", () => {
    expect(m.ws.wsUrl({ protocol: "http:", host: "127.0.0.1:8828" })).toBe("ws://127.0.0.1:8828/bio/api/v1/ws");
    expect(m.ws.wsUrl({ protocol: "https:", host: "lab.example" })).toBe("wss://lab.example/bio/api/v1/ws");
  });

  it("draws stored root-absolute links with the prefix and leaves the rest alone", () => {
    const html = m.md.mdInline(
      "[report.md](/api/v1/artifacts/versions/v-1) [old](/api/artifacts/a-1) " +
        "[ext](https://example.org/x) [top](#top) [mail](mailto:a@b.c)",
    );
    expect(html).toContain('href="/bio/api/v1/artifacts/versions/v-1"');
    expect(html).toContain('href="/bio/api/v1/artifacts/a-1"');
    expect(html).toContain('href="https://example.org/x"');
    expect(html).toContain('href="#top"');
    expect(html).toContain('href="mailto:a@b.c"');
    expect(html).not.toContain("/bio/bio/");
  });

  it("still recognises a drawn artifact link as the session's artifact", () => {
    m.artifactsStore.artifacts.value = [{ id: "a-1", filename: "report.md", version_id: "v-1" }] as never;
    expect(m.links.linkedArtifact("/bio/api/v1/artifacts/a-1")?.id).toBe("a-1");
    expect(m.links.linkedArtifactVersion("/bio/api/v1/artifacts/versions/v-1", "report.md")?.versionId).toBe("v-1");
    // A look-alike prefix is not this app's path.
    expect(m.links.linkedArtifact("/biology/api/v1/artifacts/a-1")).toBeNull();
    const anchor = { getAttribute: () => "/bio/api/v1/artifacts/versions/v-1" } as unknown as Element;
    const host = { querySelectorAll: () => [anchor] };
    expect(m.locate.answerLinkFor(host, { id: "a-1", version_id: "v-1" } as never)).toBe(anchor);
    m.artifactsStore.artifacts.value = [];
  });

  it("prefixes Ketcher, the inert preview and 3Dmol", () => {
    expect(m.frames.ketcherFrameSrc("a 1")).toBe("/bio/ketcher?artifact_id=a%201");
    expect(m.frames.ketcherFrameSrc()).toBe("/bio/ketcher");
    expect(m.frames.htmlPreviewSrc("v-1")).toBe("/bio/preview/v-1");
    expect(m.mol.MOL_VENDOR_SRC).toBe("/bio/static/vendor/3Dmol-min.js");
  });

  it("keeps the sandbox grant checks exactly as strict and prefixes only the accepted path", () => {
    const origin = "http://localhost:8828";
    const ok = { origin, path: "/sandbox/tok_1/preview/a-1" };
    expect(m.frames.grantedHtmlPreviewSrc(origin, ok, "a-1")).toBe("http://localhost:8828/bio/sandbox/tok_1/preview/a-1");
    // The server's path is checked as the server wrote it: no base, no other shape.
    expect(m.frames.grantedHtmlPreviewSrc(origin, { origin, path: "/bio/sandbox/tok_1/preview/a-1" }, "a-1")).toBe("");
    expect(m.frames.grantedHtmlPreviewSrc(origin, { origin, path: "//evil.example/sandbox/t/preview/a-1" }, "a-1")).toBe("");
    expect(m.frames.grantedHtmlPreviewSrc(origin, { origin: "http://evil.example", path: ok.path }, "a-1")).toBe("");
    expect(m.frames.grantedHtmlPreviewSrc(origin, ok, "a-2")).toBe("");
    // The sandbox origin itself is derived exactly as before.
    expect(m.frames.resolveSandboxOrigin({ protocol: "http:", hostname: "127.0.0.1", port: "8828" })).toBe(origin);
    expect(m.frames.resolveSandboxOrigin({ protocol: "https:", hostname: "127.0.0.1", port: "8828" })).toBe("");
  });

  it("puts the prefix in the session links a new tab opens", () => {
    expect(m.commands.sessionHref("f 1", "p")).toBe("/bio/projects/p/frames/f%201");
    expect(m.commands.artifactHref("f", null, "a-1", "v-1")).toBe(
      "/bio/projects/default/frames/f?artifact=a-1&version_id=v-1",
    );
  });

  it("writes the address bar under the prefix", () => {
    const pushState = vi.fn();
    const replaceState = vi.fn();
    vi.stubGlobal("history", { pushState, replaceState });
    vi.stubGlobal("location", { pathname: "/bio/" });
    m.dom.navURL("/projects/p/frames/f");
    expect(pushState).toHaveBeenCalledWith({ path: "/projects/p/frames/f" }, "", "/bio/projects/p/frames/f");
    m.dom.navURL("/", true);
    // Already there: nothing is written.
    expect(replaceState).not.toHaveBeenCalled();
  });

  it("sends a signed-out page to the login under the prefix, with an app path as next", () => {
    vi.stubGlobal("location", { pathname: "/bio/projects/p/frames/f", search: "?artifact=a", replace: () => undefined });
    expect(m.team.loginUrl()).toBe("/bio/login?next=" + encodeURIComponent("/projects/p/frames/f?artifact=a"));
    vi.stubGlobal("location", { pathname: "/bio/", search: "", replace: () => undefined });
    expect(m.team.loginUrl()).toBe("/bio/login");
  });

  it("asks the prefixed /health for the running version", async () => {
    const fetcher = vi.fn(async () => new Response(JSON.stringify({ version: "9.9.9" }), { status: 200 }));
    expect(await m.whatsNew.runningVersion(fetcher as unknown as typeof fetch)).toBe("9.9.9");
    expect(fetcher).toHaveBeenCalledWith("/bio/health", { credentials: "same-origin" });
  });
});
