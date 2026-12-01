import { describe, expect, it, vi } from "vitest";
import { saveBody } from "../../components/customize/CloudStorageSettings";
import { cloudT, exportToCloud, parseExport } from "./export";

/** A tiny DOM: what paintExport builds, as text, links and a progress value. */
class FakeNode {
  children: FakeNode[] = [];
  className = "";
  textContent = "";
  href = "";
  target = "";
  rel = "";
  type = "";
  max = 0;
  value = 0;
  attrs: Record<string, string> = {};
  onclick: (() => void) | null = null;
  constructor(public tag: string) {}
  appendChild(child: FakeNode) {
    this.children.push(child);
    return child;
  }
  setAttribute(name: string, value: string) {
    this.attrs[name] = value;
  }
  set text(v: string) {
    this.textContent = v;
  }
}

function fakeDoc(): Document {
  return { createElement: (tag: string) => new FakeNode(tag) } as unknown as Document;
}

function panel(): FakeNode {
  const node = new FakeNode("div");
  // paintExport clears with textContent = "": drop the children too.
  Object.defineProperty(node, "textContent", {
    get: () => "",
    set: () => {
      node.children = [];
    },
  });
  return node;
}

function all(node: FakeNode): FakeNode[] {
  return [node, ...node.children.flatMap(all)];
}

describe("G-84 export to cloud storage", () => {
  it("reads a job defensively and refuses a non-http link", () => {
    expect(parseExport({ id: "exp-1", state: "done", url: "javascript:alert(1)" })!.url).toBe("");
    expect(parseExport({ id: "exp-1", state: "weird" })!.state).toBe("running");
    expect(parseExport({ nope: 1 })).toBeNull();
  });

  it("shows progress, then the address and a link to open or copy", async () => {
    const states = [
      { id: "exp-1", state: "running", bytes_sent: 1024, total: 2048, filename: "plot.png" },
      { id: "exp-1", state: "done", bytes_sent: 2048, total: 2048, filename: "plot.png", object_uri: "s3://b/k", url: "https://s3.example.org/b/k?X-Amz-Signature=1" },
    ];
    const target = panel();
    const painted: string[][] = [];
    const doc = fakeDoc();
    const post = vi.fn(async () => ({ id: "exp-1", state: "running", bytes_sent: 0, total: 2048, filename: "plot.png" }));
    const view = await exportToCloud({ id: "a-1", version_id: "v-1", filename: "plot.png" }, vi.fn(), {
      post,
      read: async () => states.shift(),
      wait: async () => {
        painted.push(all(target).map((n) => n.tag));
      },
      show: () => target as unknown as HTMLElement,
      hint: vi.fn(),
      doc,
    });
    expect(post).toHaveBeenCalledWith("v-1");
    expect(view!.state).toBe("done");
    // Each running state drew a progress bar before the next read.
    expect(painted.every((tags) => tags.includes("progress"))).toBe(true);
    const nodes = all(target);
    expect(nodes.map((n) => n.textContent)).toContain(cloudT("cloud.done", "s3://b/k"));
    const link = nodes.find((n) => n.tag === "a")!;
    expect(link.href).toBe("https://s3.example.org/b/k?X-Amz-Signature=1");
    expect(link.rel).toContain("noopener");
    expect(nodes.find((n) => n.tag === "progress")).toBeUndefined();
  });

  it("points at the Storage page when cloud storage is not set up", async () => {
    const hint = vi.fn();
    const error = Object.assign(new Error("not set up"), { code: "object_storage_not_configured" });
    const result = await exportToCloud({ id: "a", version_id: "v" }, hint, {
      post: async () => {
        throw error;
      },
      read: async () => null,
      wait: async () => undefined,
      show: () => null,
      hint,
    });
    expect(result).toBeNull();
    expect(hint).toHaveBeenCalledWith(cloudT("cloud.notSetUp"), true);
  });

  it("sends a key only when one was typed", () => {
    const form = {
      endpoint: " https://s3.example.org ",
      region: "us-east-1",
      bucket: "b",
      prefix: "",
      path_style: true,
      has_access_key: true,
      has_secret_key: true,
      configured: true,
    };
    expect(saveBody(form, "", "")).toEqual({ endpoint: "https://s3.example.org", region: "us-east-1", bucket: "b", prefix: "", path_style: true });
    expect(saveBody(form, " AK ", "SK")).toMatchObject({ access_key_id: "AK", secret_access_key: "SK" });
  });
});
