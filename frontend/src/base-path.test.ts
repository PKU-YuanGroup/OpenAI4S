import { afterEach, describe, expect, it } from "vitest";
import { API, BASE_META_NAME, basePath, readBasePath, setBasePathForTests, stripBase, withBase } from "./base-path";

/** A document with (or without) the gateway's `<meta name="openai4s-base">`. */
function doc(content: string | null) {
  return {
    querySelector(selector: string) {
      if (content === null || selector !== `meta[name="${BASE_META_NAME}"]`) return null;
      return { getAttribute: (name: string) => (name === "content" ? content : null) };
    },
  };
}

afterEach(() => setBasePathForTests(null));

describe("readBasePath", () => {
  it("is the root without a meta, an empty one, or no document", () => {
    expect(readBasePath(doc(null))).toBe("");
    expect(readBasePath(doc(""))).toBe("");
    expect(readBasePath(doc("/"))).toBe("");
    expect(readBasePath(null)).toBe("");
    expect(readBasePath(undefined)).toBe("");
  });

  it("reads a prefix, a nested prefix and a trailing slash", () => {
    expect(readBasePath(doc("/bio"))).toBe("/bio");
    expect(readBasePath(doc("/bio/"))).toBe("/bio");
    expect(readBasePath(doc(" /lab/openai4s/ "))).toBe("/lab/openai4s");
    expect(readBasePath(doc("/a.b_c~d-e"))).toBe("/a.b_c~d-e");
  });

  it("treats anything that is not plain path segments as the root", () => {
    for (const bad of [
      "bio",
      "//evil.example",
      "/\\evil.example",
      "https://evil.example/bio",
      "/bio/../x",
      "/./bio",
      "/..",
      "/bio//x",
      "/bi o",
      "/bio%2f",
      "/bio?x",
      "/bio#x",
      "javascript:alert(1)",
    ]) {
      expect(readBasePath(doc(bad)), bad).toBe("");
    }
  });

  it("never throws on a document that does", () => {
    const broken = { querySelector: () => { throw new Error("boom"); } };
    expect(readBasePath(broken)).toBe("");
  });
});

describe("withBase", () => {
  it("changes nothing at the root (the default deployment)", () => {
    for (const path of ["/api/v1/frames", "/", "/static/style.css", "/ketcher?artifact_id=a", "https://x/y"]) {
      expect(withBase(path, "")).toBe(path);
    }
  });

  it("puts the base in front of an app path", () => {
    expect(withBase("/api/v1/frames?limit=1", "/bio")).toBe("/bio/api/v1/frames?limit=1");
    expect(withBase("/", "/bio")).toBe("/bio/");
    expect(withBase("/static/vendor/3Dmol-min.js", "/lab/openai4s")).toBe("/lab/openai4s/static/vendor/3Dmol-min.js");
  });

  it("leaves absolute, protocol-relative, relative and fragment URLs alone", () => {
    for (const url of [
      "https://example.org/x",
      "http://127.0.0.1:8760/api/v1/x",
      "//evil.example/x",
      "/\\evil.example/x",
      "blob:http://127.0.0.1/abc",
      "data:image/png;base64,AAAA",
      "mailto:a@b.c",
      "#section",
      "?q=1",
      "relative/path.png",
      "",
    ]) {
      expect(withBase(url, "/bio"), url).toBe(url);
    }
  });
});

describe("stripBase", () => {
  it("takes the base off an address-bar path", () => {
    expect(stripBase("/bio/projects/p/frames/f", "/bio")).toBe("/projects/p/frames/f");
    expect(stripBase("/bio/", "/bio")).toBe("/");
    expect(stripBase("/bio", "/bio")).toBe("/");
    expect(stripBase("/lab/openai4s/api/v1/artifacts/a", "/lab/openai4s")).toBe("/api/v1/artifacts/a");
  });

  it("leaves a path outside the base, and every path at the root, as it is", () => {
    expect(stripBase("/projects/p/frames/f", "/bio")).toBe("/projects/p/frames/f");
    expect(stripBase("/biology/x", "/bio")).toBe("/biology/x");
    expect(stripBase("/bio/projects/p", "")).toBe("/bio/projects/p");
  });

  it("undoes withBase", () => {
    for (const path of ["/", "/projects/p/frames/f", "/api/v1/artifacts/versions/v"]) {
      expect(stripBase(withBase(path, "/bio"), "/bio")).toBe(path);
    }
  });
});

describe("the page's base", () => {
  it("is the root here (no document), so the API root is unchanged", () => {
    expect(basePath()).toBe("");
    expect(API).toBe("/api/v1");
    expect(withBase("/api/v1/x")).toBe("/api/v1/x");
  });

  it("is what the test seam pins, then read again once forgotten", () => {
    setBasePathForTests("/bio");
    expect(basePath()).toBe("/bio");
    expect(withBase("/x")).toBe("/bio/x");
    expect(stripBase("/bio/x")).toBe("/x");
    setBasePathForTests(null);
    expect(basePath()).toBe("");
  });
});
