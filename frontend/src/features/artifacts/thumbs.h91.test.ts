import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { resetStoreFields } from "../../stores/signal-field";
import { setArtifactsFetch } from "./api";
import { htmlSummary, markdownExcerpt, pruneThumbReads, tileThumb } from "./thumbs";

/**
 * H-91: a library card for a Markdown report or an HTML page showed its
 * source ("Partial preview <!doctype html>…"). The Markdown card now renders
 * its opening paragraphs; the HTML card shows the page's title and the start
 * of its visible text.
 */

class Node {
  children: Node[] = [];
  className = "";
  textContent = "";
  title = "";
  html = "";
  isConnected = true;
  get innerHTML(): string {
    return this.html;
  }
  set innerHTML(value: string) {
    this.children = [];
    this.html = value;
  }
  appendChild(child: Node): Node {
    this.children.push(child);
    return child;
  }
}

const walk = (node: Node): Node[] => [node, ...node.children.flatMap(walk)];
const settle = async (rounds = 6) => {
  for (let i = 0; i < rounds; i++) await new Promise<void>((resolve) => setTimeout(resolve, 0));
};

const PAGE = `<!doctype html>
<html><head><meta charset="utf-8"><title>Probe C &amp; report</title>
<style>body { color: red }</style><script>var secret = "never shown";</script></head>
<body><!-- a comment -->
<h1>Probe C &amp; report</h1>
<p>The mean estimate was <b>2.4</b> &plusmn; nothing.</p>
<p>Second&nbsp;paragraph &#8212; done.</p>
</body></html>`;

describe("H-91 Markdown and HTML library cards", () => {
  let body: string;

  beforeEach(() => {
    resetStoreFields();
    vi.stubGlobal("document", { createElement: () => new Node() });
    setArtifactsFetch(async () => new Response(body));
  });
  afterEach(() => {
    pruneThumbReads();
    setArtifactsFetch(null);
    vi.unstubAllGlobals();
    resetStoreFields();
  });

  it("reads an HTML page's title and visible text, never its markup or scripts", () => {
    const summary = htmlSummary(PAGE);
    expect(summary.title).toBe("Probe C & report");
    expect(summary.text).toBe("The mean estimate was 2.4 ± nothing.\nSecond paragraph — done.");
    expect(summary.text).not.toContain("secret");
    expect(summary.text).not.toContain("<");
    expect(htmlSummary("<html><body><h2>Only a heading</h2><p>x</p></body></html>").title).toBe("Only a heading");
  });

  it("an HTML card shows the title and text, not the source", async () => {
    body = PAGE;
    const tile = tileThumb({ id: "h", filename: "probe_out/report.html", content_type: "text/html", version_id: "v1" });
    await settle();
    const nodes = walk(tile as unknown as Node);
    const all = nodes.map((node) => node.textContent + node.html).join("\n");
    expect(all).not.toContain("<!doctype");
    expect(nodes.find((node) => node.className === "html-thumb-title")?.textContent).toBe("Probe C & report");
    expect(nodes.find((node) => node.className === "html-thumb-text")?.textContent).toContain("The mean estimate was 2.4");
  });

  it("a Markdown card renders its opening, not '# ' source", async () => {
    // R1-UIB-10: the pictures are absolute and one is a raw <img> tag. The
    // relative `![plot](fig.png)` this used to carry never renders as an
    // <img> in any mode, so "no <img" held with every filter removed.
    body = [
      "# Results",
      "",
      "The **mean** estimate was 2.4.",
      "",
      "![plot](https://example.invalid/fig.png)",
      "",
      '<img src="https://example.invalid/raw.png" alt="raw">',
      "",
      "- first",
      "- second",
      "",
    ].join("\n");
    const tile = tileThumb({ id: "m", filename: "summary.md", content_type: "text/markdown", version_id: "v1" });
    await settle();
    const box = walk(tile as unknown as Node).find((node) => node.className === "md-thumb");
    expect(box).toBeTruthy();
    expect(box!.html).toContain("<h1");
    expect(box!.html).toContain("<strong>mean</strong>");
    expect(box!.html).not.toContain("# Results");
    // A picture would be one more read per card: its alt text stands in, and
    // nothing of either picture -- element, escaped tag, or address -- is left.
    expect(box!.html).toContain("<p>plot</p>");
    expect(box!.html).not.toContain("<img");
    expect(box!.html).not.toContain("&lt;img");
    expect(box!.html).not.toContain("example.invalid");
    expect(markdownExcerpt("![a plot](x.png) text")).toBe("a plot text");
  });
});
