import { describe, expect, it, vi } from "vitest";
import { typesetMath, watchMath, type KatexApi } from "./math";
import { renderMd } from "./render";

/**
 * H-36: the conversation (`renderMd(text)`, as the stream, the history and
 * the answer-card preview call it) renders `$…$` and `$$…$$` with the file
 * viewer's configuration, and the page watcher typesets it wherever it lands.
 */
describe("math in the conversation (H-36)", () => {
  const viewer = { math: true, relativeImages: true };

  it("tokenizes math the way the Markdown viewer does, with no option at all", () => {
    for (const text of [
      "The energy is $E = mc^2$, so:",
      "$$\n\\int_0^1 x\\,dx = \\tfrac12\n$$",
      "where $$x$$ holds and \\(a < b\\)",
      "| n | $\\sigma^2$ |\n| --- | --- |\n| 3 | $0.5$ |",
    ]) {
      const chat = renderMd(text);
      expect(chat, text).toContain("md-math");
      expect(chat, text).toBe(renderMd(text, viewer));
    }
    expect(renderMd("$x_1 < y$")).toBe('<p><span class="md-math" data-display="0">x_1 &lt; y</span></p>');
    expect(renderMd("$$\na^2\n$$")).toBe('<div class="md-math md-math-block" data-display="1">a^2</div>');
  });

  it("keeps money in prose as text", () => {
    for (const text of [
      "It costs $5 and $10 today.",
      "Budget: $5,000 to $10,000.",
      "between $5-$10 per sample",
      "A $3 reagent and a $12 kit",
      "Prices rose from $1.50 to $2.",
    ]) {
      expect(renderMd(text), text).not.toContain("md-math");
      expect(renderMd(text), text).toContain("$");
    }
  });

  it("keeps a code span written inside a formula", () => {
    expect(renderMd("add $PATH:`bin`$ to it")).toBe(
      '<p>add <span class="md-math" data-display="0">PATH:`bin`</span> to it</p>',
    );
    expect(renderMd("so $$x_`i<j`$$ and \\(`a` + `b`\\), `c`")).toBe(
      '<p>so <span class="md-math" data-display="1">x_`i&lt;j`</span> and ' +
        '<span class="md-math" data-display="0">`a` + `b`</span>, <code>c</code></p>',
    );
  });

  it("leaves code, escaped dollars and opted-out surfaces alone", () => {
    expect(renderMd("Run `echo $HOME$` first")).not.toContain("md-math");
    expect(renderMd("```bash\necho $A $B\n```")).not.toContain("md-math");
    expect(renderMd("a \\$5\\$ b")).toBe("<p>a $5$ b</p>");
    expect(renderMd("$x$", { math: false })).toBe("<p>$x$</p>");
    expect(renderMd("$x$", { resources: "none" })).toBe("<p>$x$</p>");
    expect(renderMd("$x$", { resources: "none", math: true })).toContain("md-math");
  });
});

class Node {
  nodeType = 1;
  isConnected = true;
  parentNode: Node | null = null;
  children: Node[] = [];
  classes: Set<string>;
  textContent: string;
  constructor(classes: string[] = [], text = "", readonly display = "0") {
    this.classes = new Set(classes);
    this.textContent = text;
  }
  classList = {
    contains: (name: string) => this.classes.has(name),
    add: (name: string) => this.classes.add(name),
  };
  getAttribute(name: string): string | null {
    return name === "data-display" ? this.display : null;
  }
  append(child: Node): Node {
    child.parentNode = this;
    this.children.push(child);
    return child;
  }
  all(): Node[] {
    return this.children.flatMap((c) => [c, ...c.all()]);
  }
  getElementsByClassName(name: string): { length: number } {
    return this.all().filter((n) => n.classes.has(name));
  }
  querySelectorAll(): Node[] {
    return this.all().filter((n) => n.classes.has("md-math") && !n.classes.has("md-math-done"));
  }
}

class FakeObserver {
  static last: FakeObserver | null = null;
  target: unknown = null;
  disconnected = false;
  constructor(readonly callback: (records: Array<{ addedNodes: ArrayLike<Node> }>) => void) {
    FakeObserver.last = this;
  }
  observe(target: unknown): void {
    this.target = target;
  }
  disconnect(): void {
    this.disconnected = true;
  }
  add(...nodes: Node[]): void {
    this.callback([{ addedNodes: nodes }]);
  }
}

const settle = () => new Promise<void>((resolve) => setTimeout(resolve, 0));

describe("the page math watcher (H-36)", () => {
  const katexInto = (log: string[]): KatexApi => ({
    render: (tex, element) => {
      log.push(tex);
      const node = element as unknown as Node;
      node.textContent = "rendered:" + tex;
      node.children = [new Node(["katex"], "rendered:" + tex)];
    },
  });

  it("typesets math in whatever subtree is inserted, once, with the lazy loader", async () => {
    const log: string[] = [];
    const load = vi.fn(async () => katexInto(log));
    const page = new Node();
    const stop = watchMath(page as never, load, FakeObserver as never);
    const observer = FakeObserver.last!;
    expect(observer.target).toBe(page);
    await settle();
    expect(load).not.toHaveBeenCalled(); // nothing on the page yet

    const answer = page.append(new Node(["md"]));
    answer.append(new Node(["md-math"], "E = mc^2"));
    answer.append(new Node(["md-math", "md-math-block"], "\\frac{a}{b}", "1"));
    observer.add(answer);
    await settle();
    expect(log).toEqual(["E = mc^2", "\\frac{a}{b}"]);

    // KaTeX's own output, and an already typeset formula, start nothing.
    observer.add(...answer.children[0]!.children, answer.children[0]!);
    await settle();
    expect(log).toHaveLength(2);
    stop();
    expect(observer.disconnected).toBe(true);
  });

  it("does not render a formula twice when the viewer's own pass overlaps it", async () => {
    const log: string[] = [];
    const katex = katexInto(log);
    const page = new Node();
    const doc = page.append(new Node(["md", "renderer-markdown"]));
    const formula = doc.append(new Node(["md-math"], "x^2"));
    // Both passes collect the formula before the chunk arrives.
    const viewerPass = typesetMath(doc as never, async () => katex);
    watchMath(page as never, async () => katex, FakeObserver as never);
    FakeObserver.last!.add(doc);
    await viewerPass;
    await settle();
    expect(log).toEqual(["x^2"]);
    expect(formula.textContent).toBe("rendered:x^2");
  });

  it("does nothing where there is no MutationObserver", () => {
    const stop = watchMath({} as never, vi.fn(), undefined);
    expect(stop()).toBeUndefined();
  });
});
