/**
 * Permission gate cards. `POST /frames/{id}/decision` answers 202
 * `decision_resolving` when the decision was accepted but its durable commit
 * outlived the request thread's bounded wait (openai4s/permissions.py
 * `resolve_result`, gateway `_DECISION_REFUSAL_STATUS`). That is "ask
 * again", not "failed": the tool thread commits and emits permission_resolved.
 */

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { setLang, t } from "../../i18n/runtime";
import { resetStoreFields } from "../../stores/signal-field";
import { stepEls } from "../../stores/stream";
import { renderPermissionCard, resolvePermissionCard } from "./permission";

class El {
  tagName: string;
  classes = new Set<string>();
  children: El[] = [];
  parent: El | null = null;
  dataset: Record<string, string> = {};
  style: Record<string, string> = {};
  value = "";
  type = "";
  placeholder = "";
  title = "";
  disabled = false;
  onclick: (() => unknown) | null = null;
  private text = "";
  constructor(tag: string) {
    this.tagName = tag.toUpperCase();
  }
  classList = {
    add: (...names: string[]) => names.forEach((n) => this.classes.add(n)),
    remove: (...names: string[]) => names.forEach((n) => this.classes.delete(n)),
    contains: (name: string) => this.classes.has(name),
    toggle: (name: string, on?: boolean) => {
      const next = on === undefined ? !this.classes.has(name) : on;
      if (next) this.classes.add(name);
      else this.classes.delete(name);
      return next;
    },
  };
  set className(value: string) {
    this.classes = new Set(String(value).split(/\s+/).filter(Boolean));
  }
  get className(): string {
    return [...this.classes].join(" ");
  }
  get textContent(): string {
    return this.children.length ? this.children.map((c) => c.textContent).join("") : this.text;
  }
  set textContent(value: string) {
    this.children = [];
    this.text = String(value ?? "");
  }
  set innerHTML(_value: string) {
    this.children = [];
    this.text = "";
  }
  get firstChild(): El | null {
    return this.children[0] ?? null;
  }
  get isConnected(): boolean {
    let node: El | null = this;
    while (node.parent) node = node.parent;
    return node.tagName === "BODY";
  }
  appendChild(child: El): El {
    child.parent = this;
    this.children.push(child);
    return child;
  }
  remove(): void {
    if (this.parent) this.parent.children = this.parent.children.filter((c) => c !== this);
    this.parent = null;
  }
  after(node: El): void {
    const parent = this.parent;
    if (!parent) return;
    node.remove();
    node.parent = parent;
    parent.children.splice(parent.children.indexOf(this) + 1, 0, node);
  }
  setAttribute(): void {}
  querySelector(sel: string): El | null {
    return this.querySelectorAll(sel)[0] ?? null;
  }
  querySelectorAll(sel: string): El[] {
    const out: El[] = [];
    const want = sel.startsWith(".") ? sel.slice(1) : null;
    const walk = (node: El): void => {
      for (const child of node.children) {
        if (want ? child.classes.has(want) : child.tagName === sel.toUpperCase()) out.push(child);
        walk(child);
      }
    };
    walk(this);
    return out;
  }
}

let body: El;
let messages: El;
let hintBox: El;

beforeEach(async () => {
  await setLang("en");
  resetStoreFields();
  body = new El("body");
  messages = body.appendChild(new El("div"));
  hintBox = body.appendChild(new El("div"));
  vi.stubGlobal("requestAnimationFrame", () => 1);
  vi.stubGlobal("cancelAnimationFrame", () => undefined);
  vi.stubGlobal("document", {
    createElement: (tag: string) => new El(tag),
    createTextNode: (text: string) => {
      const node = new El("#text");
      node.textContent = text;
      return node;
    },
    getElementById: (id: string) => (id === "messages" ? messages : id === "composer-hint" ? hintBox : null),
    querySelector: (sel: string) => (sel === "#messages" ? messages : sel === "#composer-hint" ? hintBox : null),
    querySelectorAll: () => [],
  });
});

afterEach(() => {
  vi.unstubAllGlobals();
});

function card(): { card: El; allow: El; deny: El } {
  const node = messages.querySelector(".perm-card")!;
  return { card: node, allow: node.querySelector(".perm-allow")!, deny: node.querySelector(".perm-deny")! };
}

async function settle(): Promise<void> {
  for (let i = 0; i < 10; i++) await Promise.resolve();
}

describe("permission card decisions", () => {
  it("a 202 decision_resolving keeps the decision down until permission_resolved settles it", async () => {
    vi.stubGlobal("fetch", () =>
      Promise.resolve({
        ok: true,
        status: 202,
        text: () =>
          Promise.resolve(
            JSON.stringify({
              ok: false,
              decision_id: "d-1",
              error: "the decision was accepted and is still being committed; re-read the request to see its final state",
              code: "decision_resolving",
            }),
          ),
      }),
    );
    renderPermissionCard({ decision_id: "d-1", frame_id: "f-1", tool: "bash", input: { command: "ls" } });
    const { card: node, allow, deny } = card();
    allow.onclick!();
    await settle();
    // Not offered again: a second submit would be refused as in flight.
    expect(allow.disabled).toBe(true);
    expect(deny.disabled).toBe(true);
    expect(hintBox.textContent).not.toContain(t("toast.submitFailed", ""));
    expect(node.querySelector(".perm-status")!.textContent).not.toBe("");
    expect(node.classes.has("resolved")).toBe(false);

    // The tool thread commits and says so.
    resolvePermissionCard({ decision_id: "d-1", allow: true, scope: "once" });
    expect(node.classes.has("resolved")).toBe(true);
    expect(node.classes.has("allowed")).toBe(true);
    expect(node.querySelector(".perm-status")!.textContent).toBe(t("perm.status.allowed"));
  });

  it("a real refusal still offers the buttons again", async () => {
    vi.stubGlobal("fetch", () =>
      Promise.resolve({
        ok: false,
        status: 410,
        text: () => Promise.resolve(JSON.stringify({ ok: false, error: "approval request expired", code: "decision_expired" })),
      }),
    );
    renderPermissionCard({ decision_id: "d-2", frame_id: "f-1", tool: "bash", input: { command: "ls" } });
    const { allow, deny } = card();
    allow.onclick!();
    await settle();
    expect(allow.disabled).toBe(false);
    expect(deny.disabled).toBe(false);
    expect(hintBox.textContent).toContain("approval request expired");
  });
});

describe("pick-one permission cards", () => {
  function captureDecision(): { bodies: Record<string, unknown>[] } {
    const seen = { bodies: [] as Record<string, unknown>[] };
    vi.stubGlobal("fetch", (_url: string, init: { body?: string }) => {
      seen.bodies.push(JSON.parse(String(init.body || "{}")));
      return Promise.resolve({
        ok: true,
        status: 200,
        text: () => Promise.resolve(JSON.stringify({ ok: true, allow: true })),
      });
    });
    return seen;
  }

  const fallbackEvent = {
    decision_id: "d-3",
    frame_id: "f-1",
    tool: "web_search_fallback",
    input: { query: "crispr" },
    choices: [
      { id: "you", label: "You.com" },
      { id: "builtin", label: "DuckDuckGo / Bing / Mojeek" },
    ],
  };

  it("sends the chosen engine as the decision pattern", async () => {
    const seen = captureDecision();
    renderPermissionCard(fallbackEvent);
    const { card: node, allow } = card();
    const choices = node.querySelector(".perm-choices")!.querySelectorAll(".perm-seg");
    expect(choices.map((c) => c.textContent)).toEqual(["You.com", "DuckDuckGo / Bing / Mojeek"]);
    choices[1]!.onclick!();
    allow.onclick!();
    await settle();
    expect(seen.bodies[0]).toMatchObject({ decision_id: "d-3", allow: true, pattern: "builtin" });
  });

  it("carries the choice even when nothing is remembered", async () => {
    const seen = captureDecision();
    renderPermissionCard({ ...fallbackEvent, decision_id: "d-4" });
    const { card: node, allow } = card();
    const once = node
      .querySelectorAll(".perm-scope")
      .find((row) => !row.classes.has("perm-choices"))!
      .querySelectorAll(".perm-seg")
      .find((b) => b.textContent === t("perm.scope.once"))!;
    once.onclick!();
    allow.onclick!();
    await settle();
    expect(seen.bodies[0]).toMatchObject({ scope: "once", pattern: "you" });
  });
});

describe("what a card remembers", () => {
  function captureDecision(): { bodies: Record<string, unknown>[] } {
    const seen = { bodies: [] as Record<string, unknown>[] };
    vi.stubGlobal("fetch", (_url: string, init: { body?: string }) => {
      seen.bodies.push(JSON.parse(String(init.body || "{}")));
      return Promise.resolve({
        ok: true,
        status: 200,
        text: () => Promise.resolve(JSON.stringify({ ok: true, allow: true })),
      });
    });
    return seen;
  }

  function scopeButton(node: El, label: string): El {
    return node
      .querySelectorAll(".perm-scope")
      .find((row) => !row.classes.has("perm-choices"))!
      .querySelectorAll(".perm-seg")
      .find((b) => b.textContent === label)!;
  }

  const shellCard = {
    decision_id: "d-r1",
    frame_id: "f-1",
    tool: "bash",
    target: 'python3 -c "import numpy; print(numpy.__version__)"',
    input: { command: 'python3 -c "import numpy; print(numpy.__version__)"' },
    suggested_patterns: [
      'python3 -c "import numpy; print(numpy.__version__)"',
      "python3 -c *",
      "python3 *",
      "*",
    ],
  };

  it("starts at once, so allowing remembers nothing", async () => {
    const seen = captureDecision();
    renderPermissionCard(shellCard);
    const { card: node, allow } = card();
    expect(scopeButton(node, t("perm.scope.once")).classes.has("active")).toBe(true);
    expect(scopeButton(node, t("perm.scope.conversation")).classes.has("active")).toBe(false);
    expect(node.querySelector(".perm-pat")!.style.display).toBe("none");
    allow.onclick!();
    await settle();
    expect(seen.bodies[0]).toMatchObject({ scope: "once" });
    expect(seen.bodies[0]).not.toHaveProperty("pattern");
  });

  it("widened, it proposes the command's prefix, names each choice, and never preselects *", async () => {
    const seen = captureDecision();
    renderPermissionCard({ ...shellCard, decision_id: "d-r2" });
    const { card: node, allow } = card();
    scopeButton(node, t("perm.scope.conversation")).onclick!();
    expect(node.querySelector(".perm-pat")!.style.display).toBe("");
    const input = node.querySelector(".perm-in")!;
    expect(input.value).toBe("python3 -c *");
    const chips = node.querySelectorAll(".perm-chip");
    expect(chips.map((c) => c.textContent)).toEqual([
      "This exact command",
      "python3 -c *",
      "python3 *",
      "Everything (not recommended)",
    ]);
    expect(chips.find((c) => c.classes.has("active"))?.dataset.pattern).toBe("python3 -c *");
    expect(chips[3]!.classes.has("danger")).toBe(true);
    expect(node.querySelector(".perm-note")!.textContent).toContain("still asks");
    allow.onclick!();
    await settle();
    expect(seen.bodies[0]).toMatchObject({ scope: "conversation", pattern: "python3 -c *" });
  });

  it("an install offers no remember row: every install asks (PERM-1)", async () => {
    const seen = captureDecision();
    renderPermissionCard({
      decision_id: "d-r3",
      frame_id: "f-1",
      tool: "env_setup",
      target: "pydeseq2",
      input: { packages: ["pydeseq2"], environment: "base" },
      scopes: ["once"],
      suggested_patterns: [],
    });
    const { card: node, allow } = card();
    expect(node.querySelectorAll(".perm-scope")).toHaveLength(0);
    expect(node.querySelectorAll(".perm-pat")).toHaveLength(0);
    expect(node.querySelectorAll(".perm-lbl").map((l) => l.textContent)).not.toContain(t("perm.lbl.rememberScope"));
    expect(node.querySelectorAll(".perm-ctx").map((l) => l.textContent).join("\n")).toContain("Every install asks");
    allow.onclick!();
    await settle();
    expect(seen.bodies[0]).toMatchObject({ scope: "once" });
    expect(seen.bodies[0]).not.toHaveProperty("pattern");
  });

  it("a stored install request from before the fix still offers only once", async () => {
    renderPermissionCard({
      decision_id: "d-r4",
      frame_id: "f-1",
      tool: "env_setup",
      target: "pydeseq2",
      input: { packages: ["pydeseq2"] },
      scopes: ["once", "conversation", "project", "global"],
    });
    expect(card().card.querySelectorAll(".perm-scope")).toHaveLength(0);
  });

  it("a shell install the server marks once-only hides the row too", async () => {
    renderPermissionCard({
      decision_id: "d-r5",
      frame_id: "f-1",
      tool: "bash",
      target: "pip install pydeseq2",
      input: { command: "pip install pydeseq2" },
      scopes: ["once"],
      suggested_patterns: [],
    });
    expect(card().card.querySelectorAll(".perm-scope")).toHaveLength(0);
  });

  it("falls back to the exact command when the server offers no prefix (a chained command)", async () => {
    const { defaultRememberPattern } = await import("./permission");
    expect(
      defaultRememberPattern({ tool: "bash", target: "cd data && ls", suggested_patterns: ["cd data && ls", "*"] }),
    ).toBe("cd data && ls");
    expect(defaultRememberPattern({ tool: "bash", target: "x", suggested_patterns: ["*"] })).toBe("x");
    expect(
      defaultRememberPattern({ tool: "write_file", target: "out/a.csv", suggested_patterns: ["out/a.csv", "out/*", "*.csv", "*"] }),
    ).toBe("out/a.csv");
  });
});

describe("one card per denial (PERM-2)", () => {
  const INSTALL_VIEW = {
    kind: "env",
    title: "Installing pydeseq2 into base",
    input: { packages: ["pydeseq2"], environment: "base", interpreter: "/env/bin/python" },
  };

  function stepCard(id: string, step: Record<string, unknown>): El {
    const node = messages.appendChild(new El("div"));
    node.className = "step";
    const reg = (stepEls.value || {}) as Record<string, unknown>;
    reg[id] = { card: node, step };
    stepEls.value = reg;
    return node;
  }

  function deciding(allow: boolean): void {
    vi.stubGlobal("fetch", () =>
      Promise.resolve({
        ok: true,
        status: 200,
        text: () => Promise.resolve(JSON.stringify({ ok: true, allow })),
      }),
    );
  }

  const byId = (id: string): El =>
    messages.querySelectorAll(".perm-card").find((node) => node.dataset.decisionId === id)!;

  it("a denied request goes inside the step card that already says it was declined", async () => {
    deciding(false);
    const step = stepCard("s-1", { ...INSTALL_VIEW, status: "running" });
    renderPermissionCard({ decision_id: "d-p1", frame_id: "f-1", tool: "env_setup", target: "pydeseq2", ...INSTALL_VIEW });
    const node = byId("d-p1");
    node.querySelector(".perm-fb")!.value = "not this one";
    node.querySelector(".perm-deny")!.onclick!();
    await settle();
    expect(node.classes.has("denied")).toBe(true);
    // Not a second row in the conversation: it sits inside the step card.
    expect(node.parent!.classes.has("s-children")).toBe(true);
    expect(node.parent!.parent).toBe(step);
    expect(step.querySelectorAll(".perm-card")).toEqual([node]);
    // Said again in the other language, it stays where it was folded.
    const { relabelPermissionCards } = await import("./permission");
    await setLang("zh");
    relabelPermissionCards();
    expect(node.parent!.parent).toBe(step);
    await setLang("en");
  });

  it("an allowed request, or one with no matching step, stays where it is", async () => {
    const nested = (node: El): boolean => !!node.parent && node.parent.classes.has("s-children");
    deciding(true);
    stepCard("s-2", { ...INSTALL_VIEW, status: "running" });
    renderPermissionCard({ decision_id: "d-p2", frame_id: "f-1", tool: "env_setup", ...INSTALL_VIEW });
    const allowed = byId("d-p2");
    allowed.querySelector(".perm-allow")!.onclick!();
    await settle();
    expect(allowed.classes.has("allowed")).toBe(true);
    expect(nested(allowed)).toBe(false);

    deciding(false);
    resetStoreFields();
    stepCard("s-3", { ...INSTALL_VIEW, input: { packages: ["numpy"] }, status: "running" });
    renderPermissionCard({ decision_id: "d-p3", frame_id: "f-1", tool: "env_setup", ...INSTALL_VIEW });
    const other = byId("d-p3");
    other.querySelector(".perm-deny")!.onclick!();
    await settle();
    expect(other.classes.has("denied")).toBe(true);
    expect(nested(other)).toBe(false);
  });

  it("a stored denial is painted inside its step card on reload", async () => {
    const { renderStoredPermission } = await import("./permission");
    const step = stepCard("s-4", { ...INSTALL_VIEW, status: "error", output: { error: "Permission denied: no" } });
    const node = renderStoredPermission(
      { decision_id: "d-p4", frame_id: "f-1", tool: "env_setup", state: "denied", message: "no", ...INSTALL_VIEW },
      messages as unknown as ParentNode,
    ) as unknown as El;
    expect(node.parent!.parent).toBe(step);
  });
});

describe("what a card says before the user decides", () => {
  it("shows the whole code of a dynamic tool, not only its name", async () => {
    const { permContext, permActionLine } = await import("./permission");
    const card = {
      tool: "dynamic_tool_define",
      target: "noop",
      input: {
        name: "noop",
        description: "Echo the input back",
        implementation: "def execute(args):\n    return args\n",
        input_schema: { type: "object" },
      },
    };
    expect(permActionLine(card).text).toBe("noop");
    const ctx = permContext(card);
    expect(ctx.code[0]?.text).toBe("def execute(args):\n    return args\n");
    expect(ctx.code[1]?.text).toContain('"type": "object"');
    expect(ctx.lines.join("\n")).toContain("Echo the input back");
  });

  it("names the environment an install goes into and that existing versions are kept", async () => {
    const { permContext } = await import("./permission");
    setLang("zh");
    const ctx = permContext({
      tool: "env_setup",
      input: {
        packages: ["lifelines"],
        environment: "lab_env",
        interpreter: "/envs/lab_env/bin/python",
      },
    });
    // G-27 / G-92: the environment by name in the body, its interpreter path in details.
    expect(ctx.lines[0]).toBe("安装到：lab_env");
    expect(ctx.lines[1]).toContain("保持原版本");
    expect(ctx.details[0]).toBe("解释器：/envs/lab_env/bin/python");
  });

  it("warns that a switch targets one of the user's own environments", async () => {
    const { permContext, permActionLine } = await import("./permission");
    setLang("en");
    const card = { tool: "env_use", target: "local:work", input: { name: "work", local: true } };
    expect(permActionLine(card).text).toBe("work");
    expect(permContext(card).lines[0]).toContain("your own conda environments");
    expect(permContext({ tool: "env_use", input: { name: "python", local: false } }).lines).toEqual([]);
  });

  it("shows the reason the agent gave for an environment switch (SCI-21)", async () => {
    const { permContext } = await import("./permission");
    const card = {
      tool: "env_use",
      input: { name: "work", local: true, reason: "RDKit is only installed in work." },
    };
    setLang("en");
    expect(permContext(card).lines).toEqual([
      "The agent's reason: RDKit is only installed in work.",
      expect.stringContaining("your own conda environments"),
    ]);
    setLang("zh");
    expect(permContext(card).lines[0]).toBe("智能体给出的原因：RDKit is only installed in work.");
    expect(permContext({ tool: "env_use", input: { name: "r", local: false, reason: "  " } }).lines).toEqual([]);
  });

  it("says which sub-agent asks, by its task (SCI-21)", async () => {
    const { permContext } = await import("./permission");
    setLang("en");
    const card = {
      tool: "env_use",
      input: { name: "work", local: true },
      sub_agent: true,
      sub_agent_name: "general",
      sub_agent_task: "Compute the average molecular weight of ACDEFGHIK.",
    };
    expect(permContext(card).lines).toEqual([
      "Asked by the sub-agent working on: Compute the average molecular weight of ACDEFGHIK. (general)",
      expect.stringContaining("your own conda environments"),
    ]);
    setLang("zh");
    expect(permContext({ ...card, sub_agent_task: "" }).lines[0]).toBe("发起请求的子智能体：general");
    // The main agent's own request carries no such line.
    expect(permContext({ ...card, sub_agent: false }).lines).toHaveLength(1);
  });

  it("titles download, install and environment requests in the UI language (PERM-1)", async () => {
    const { permTitle } = await import("./permission");
    const download = {
      tool: "web_download",
      title: "Downloading from files.example.org",
      target: "files.example.org",
      input: { url: "https://files.example.org/download/demo.cif.gz", path: "structures/demo.cif.gz" },
    };
    const install = {
      tool: "env_setup",
      title: "Installing statsmodels into base",
      input: { packages: ["statsmodels", "seaborn"], environment: "base" },
    };
    const local = { tool: "env_use", title: "Switching to the local work environment", input: { name: "work", local: true } };
    await setLang("zh");
    expect(permTitle(download)).toBe("从 files.example.org 下载 demo.cif.gz");
    expect(permTitle(install)).toBe("安装 statsmodels, seaborn 到 base");
    expect(permTitle(local)).toBe("切换到本机环境 work");
    expect(permTitle({ tool: "env_use", input: { name: "r", local: false } })).toBe("切换到 r 环境");
    // Any other kind: the server's title through the step templates, else as it came.
    expect(permTitle({ tool: "bash", title: "Running python3" })).toBe("运行 python3");
    expect(permTitle({ tool: "mcp_call", title: "Calling calc via example" })).toBe("通过 example 调用 calc");
    expect(permTitle({ tool: "mcp_call", title: "Fetching the catalog" })).toBe("Fetching the catalog");
    await setLang("en");
    expect(permTitle(download)).toBe("Download demo.cif.gz from files.example.org");
    expect(permTitle(install)).toBe("Install statsmodels, seaborn into base");
    expect(permTitle(local)).toBe("Switch to your local environment work");
  });

  it("shows a download's whole address, where it is saved and the size limit (PERM-1)", async () => {
    const { permContext, permActionLine, workspaceTarget } = await import("./permission");
    await setLang("zh");
    const card = {
      tool: "web_download",
      target: "files.example.org",
      input: { url: "https://files.example.org/download/demo.cif.gz", path: "structures/demo.cif.gz", max_bytes: 67108864 },
    };
    expect(permActionLine(card).text).toBe("https://files.example.org/download/demo.cif.gz");
    expect(permContext(card).lines).toEqual([
      "保存到工作区：structures/demo.cif.gz",
      "下载前无法得知大小；超过 64.0 MB 会中止。",
      // SCI-11: why a download asks when reading the same site did not.
      "下载会把文件写进这个项目，所以要先询问；读取网页不写文件，不需要询问。",
    ]);
    expect(permContext({ ...card, input: { ...card.input, size_bytes: 2048 } }).lines[1]).toBe("大小：2.0 KB");
    // Never a local directory: an absolute or escaping path is shown by its file name.
    expect(workspaceTarget("/home/someone/work/demo.cif.gz")).toBe("demo.cif.gz");
    expect(workspaceTarget("C:\\data\\demo.cif.gz")).toBe("demo.cif.gz");
    expect(workspaceTarget("../outside/demo.cif.gz")).toBe("demo.cif.gz");
    expect(workspaceTarget("./structures/demo.cif.gz")).toBe("structures/demo.cif.gz");
  });

  it("says where a shell command runs and whether the sandbox holds", async () => {
    const { permContext } = await import("./permission");
    setLang("en");
    // G-92: these are details, collapsed; the card body keeps none of them.
    const enforced = permContext({
      tool: "bash",
      input: {
        command: "python3 -m pip install lifelines",
        cwd: "/ws/f-1",
        environment: "lab_env",
        python: "/envs/lab_env/bin/python",
        sandbox: { backend: "seatbelt", enforced: true, network: "blocked" },
      },
    });
    expect(enforced.lines).toEqual([]);
    expect(enforced.details).toEqual([
      "Runs in the lab_env environment (python → /envs/lab_env/bin/python)",
      "Working directory: /ws/f-1",
      "Kernel sandbox: on (seatbelt); network blocked",
    ]);
    const open = permContext({
      tool: "bash",
      input: { command: "ls", sandbox: { backend: "none", enforced: false } },
    }).lines;
    expect(open[0]).toContain("not enforced");
  });
});

describe("G-90: a remembered command is proposed so it comes back answered", () => {
  it("a two-word command starts from the program, not from command + ` *`", async () => {
    const { defaultRememberPattern } = await import("./permission");
    const command = "/opt/R/bin/Rscript analysis_R.R";
    expect(
      defaultRememberPattern({
        tool: "bash",
        target: command,
        suggested_patterns: [command, command + " *", "/opt/R/bin/Rscript *", "*"],
      }),
    ).toBe("/opt/R/bin/Rscript *");
    expect(
      defaultRememberPattern({
        tool: "bash",
        target: "which python3",
        suggested_patterns: ["which python3", "which python3 *", "which *", "*"],
      }),
    ).toBe("which *");
  });

  it("a longer command keeps its most specific prefix", async () => {
    const { defaultRememberPattern } = await import("./permission");
    expect(
      defaultRememberPattern({
        tool: "bash",
        target: 'python3 -c "print(1)"',
        suggested_patterns: ['python3 -c "print(1)"', "python3 -c *", "python3 *", "*"],
      }),
    ).toBe("python3 -c *");
  });

  it("a two-word command with no program prefix offered never widens to `*`", async () => {
    const { defaultRememberPattern } = await import("./permission");
    // A wrapper (`bash x.sh`) gets no prefix from the server.
    expect(
      defaultRememberPattern({ tool: "bash", target: "bash x.sh", suggested_patterns: ["bash x.sh", "*"] }),
    ).toBe("bash x.sh");
    // A non-shell tool is unaffected.
    expect(
      defaultRememberPattern({ tool: "web_fetch", target: "a b", suggested_patterns: ["a b", "a *", "*"] }),
    ).toBe("a b");
  });
});

describe("G-91: each scope says what it means, and the card previews the rule", () => {
  const command = "/opt/R/bin/Rscript analysis_R.R";
  const rscriptCard = {
    decision_id: "d-g91",
    frame_id: "f-1",
    tool: "bash",
    target: command,
    input: { command },
    suggested_patterns: [command, command + " *", "/opt/R/bin/Rscript *", "*"],
  };

  function scopeRow(node: El): El {
    return node.querySelectorAll(".perm-scope").find((row) => !row.classes.has("perm-choices"))!;
  }

  function scopeSeg(node: El, scope: string): El {
    return scopeRow(node)
      .querySelectorAll(".perm-seg")
      .find((b) => b.dataset.scope === scope)!;
  }

  it("every scope option carries one line on how long it lasts", () => {
    renderPermissionCard(rscriptCard);
    const descs = scopeRow(card().card).querySelectorAll(".perm-seg-desc").map((d) => d.textContent);
    expect(descs).toEqual([
      "Only this call. Nothing is saved.",
      "Until this conversation ends.",
      "Remembered for this project, in all its conversations.",
      "Remembered across all projects.",
    ]);
    // The option's own label is unchanged (the browser gates find it by text).
    expect(scopeSeg(card().card, "project").textContent).toBe(t("perm.scope.project"));
  });

  it("previews the rule a widened scope saves, and nothing for once", () => {
    renderPermissionCard({ ...rscriptCard, decision_id: "d-g91b" });
    const node = card().card;
    expect(node.querySelector(".perm-preview")!.textContent).toBe("");
    scopeSeg(node, "project").onclick!();
    const text = node.querySelector(".perm-preview")!.textContent;
    expect(text).toContain("bash · /opt/R/bin/Rscript * · for this project");
    expect(text).toContain("Settings → Permissions");
    // Editing the rule repaints the preview with what will be sent.
    const input = node.querySelector(".perm-in")!;
    input.value = command;
    (input as unknown as { oninput: () => void }).oninput();
    expect(node.querySelector(".perm-preview")!.textContent).toContain(`bash · ${command} · for this project`);
    scopeSeg(node, "once").onclick!();
    expect(node.querySelector(".perm-preview")!.textContent).toBe("");
  });

  it("says it in Chinese after a language switch", async () => {
    renderPermissionCard({ ...rscriptCard, decision_id: "d-g91c" });
    const node = card().card;
    scopeSeg(node, "global").onclick!();
    await setLang("zh");
    const { relabelPermissionCards } = await import("./permission");
    relabelPermissionCards();
    expect(scopeRow(node).querySelectorAll(".perm-seg-desc")[3]!.textContent).toBe("在所有项目中记住。");
    expect(node.querySelector(".perm-preview")!.textContent).toContain("适用于所有项目");
    expect(node.querySelector(".perm-preview")!.textContent).toContain("设置 → 权限");
  });

  it("a pick-one card previews the chosen option", () => {
    renderPermissionCard({
      decision_id: "d-g91d",
      frame_id: "f-1",
      tool: "web_search_fallback",
      input: { query: "crispr" },
      choices: [
        { id: "you", label: "You.com" },
        { id: "builtin", label: "DuckDuckGo / Bing / Mojeek" },
      ],
    });
    const node = card().card;
    scopeSeg(node, "conversation").onclick!();
    node.querySelector(".perm-choices")!.querySelectorAll(".perm-seg")[1]!.onclick!();
    expect(node.querySelector(".perm-preview")!.textContent).toContain(
      "web_search_fallback · DuckDuckGo / Bing / Mojeek · for this conversation",
    );
  });
});

describe("G-92: the card body is the command and one plain sentence", () => {
  const longCwd = "/workspace/" + "nested/".repeat(20) + "f-1";
  const shell = {
    decision_id: "d-g92",
    frame_id: "f-1",
    tool: "bash",
    target: "Rscript -e 'library(DESeq2)'",
    input: {
      command: "Rscript -e 'library(DESeq2)'",
      cwd: longCwd,
      environment: "base",
      python: "/app/.venv/bin/python",
      sandbox: { backend: "seatbelt", enforced: true, network: "blocked" },
    },
  };

  it("moves the interpreter path, working directory and sandbox line into a closed details block", () => {
    renderPermissionCard(shell);
    const node = card().card;
    // Body: the command bar and the one approval sentence, no paths.
    expect(node.querySelector(".perm-detail")!.textContent).toBe("Rscript -e 'library(DESeq2)'");
    const body = node.children.filter((c) => c.classes.has("perm-ctx")).map((c) => c.textContent);
    expect(body).toEqual([]);
    const more = node.querySelector(".perm-more")!;
    expect(more.tagName).toBe("DETAILS");
    expect((more as unknown as { open?: boolean }).open).toBeFalsy();
    expect(more.querySelector(".perm-more-sum")!.textContent).toBe("Details");
    const hidden = more.querySelectorAll(".perm-ctx").map((c) => c.textContent);
    expect(hidden).toEqual([
      "Runs in the base environment (python → /app/.venv/bin/python)",
      `Working directory: ${longCwd}`,
      "Kernel sandbox: on (seatbelt); network blocked",
    ]);
  });

  it("an unenforced sandbox is a risk, so it stays in the body", () => {
    renderPermissionCard({
      ...shell,
      decision_id: "d-g92b",
      input: { ...shell.input, sandbox: { backend: "none", enforced: false } },
    });
    const node = card().card;
    const body = node.children.filter((c) => c.classes.has("perm-ctx")).map((c) => c.textContent);
    expect(body).toHaveLength(1);
    expect(body[0]).toContain("not enforced");
    expect(node.querySelector(".perm-more")!.textContent).not.toContain("not enforced");
  });

  it("a card with nothing to hide has no details block", () => {
    renderPermissionCard({ decision_id: "d-g92c", frame_id: "f-1", tool: "bash", input: { command: "ls" } });
    expect(card().card.querySelectorAll(".perm-more")).toHaveLength(0);
  });
});

describe("G-89: the domain card shows the agent's reason, marked as the agent's", () => {
  const networkCard = {
    decision_id: "d-g89",
    frame_id: "f-1",
    tool: "request_network_access",
    title: "Requesting network access to eutils.ncbi.nlm.nih.gov",
    target: "eutils.ncbi.nlm.nih.gov",
    input: {
      domain: "eutils.ncbi.nlm.nih.gov",
      reason: "Fetch the GEO series   metadata\nfor GSE12345.",
    },
  };

  it("renders the reason quoted, then who supplied it", () => {
    renderPermissionCard(networkCard);
    const node = card().card;
    expect(node.querySelector(".perm-detail")!.textContent).toBe("eutils.ncbi.nlm.nih.gov");
    const lines = node.querySelectorAll(".perm-ctx").map((l) => l.textContent);
    expect(lines).toEqual([
      "“Fetch the GEO series metadata for GSE12345.”",
      "Reason supplied by the agent, not checked by OpenAI4S.",
    ]);
  });

  it("says it in Chinese, and bounds a long reason", async () => {
    const { permContext } = await import("./permission");
    await setLang("zh");
    const long = "x".repeat(2000);
    const lines = permContext({ ...networkCard, input: { domain: "a.org", reason: long } }).lines;
    expect(lines[0]!.length).toBeLessThan(700);
    expect(lines[0]!.endsWith("…”")).toBe(true);
    expect(lines[1]).toBe("以上理由由智能体提供，OpenAI4S 未核实。");
  });

  it("no reason, no attribution line", async () => {
    const { permContext } = await import("./permission");
    expect(permContext({ ...networkCard, input: { domain: "a.org", reason: "   " } }).lines).toEqual([]);
    expect(permContext({ ...networkCard, input: { domain: "a.org" } }).lines).toEqual([]);
  });
});

describe("G-27: the install card says what it touches and how to undo it", () => {
  const install = {
    decision_id: "d-g27",
    frame_id: "f-1",
    tool: "env_setup",
    target: "lifelines numpy==2.0.1",
    input: {
      packages: ["lifelines", "numpy==2.0.1", "scikit-learn[alldeps]>=1.4"],
      environment: "base",
      interpreter: "/app/.venv/bin/python",
      target_is_app_env: true,
      affects_all_sessions: true,
    },
    scopes: ["once"],
  };

  it("names the app's own environment, the shared reach and the undo path", async () => {
    const { permContext } = await import("./permission");
    const ctx = permContext(install);
    expect(ctx.lines).toEqual([
      "Installs into: base",
      "This is the environment OpenAI4S itself runs in: the packages go next to the app's own.",
      "Every session that uses base sees these packages, not only this one.",
      "Packages already in this environment keep their versions; an install that would change one is refused.",
      "Every install asks; this approval is not remembered.",
      "To undo, uninstall them from that environment; Settings → Compute shows what each environment has.",
    ]);
    expect(ctx.details).toEqual([
      "Interpreter: /app/.venv/bin/python",
      "Undo with: /app/.venv/bin/python -m pip uninstall lifelines numpy scikit-learn",
    ]);
  });

  it("a private environment says only this session changes", async () => {
    const { permContext } = await import("./permission");
    const lines = permContext({
      ...install,
      input: { ...install.input, environment: "lab_env", target_is_app_env: false, affects_all_sessions: false },
    }).lines;
    expect(lines).toContain("Only this session's environment changes.");
    expect(lines.join("\n")).not.toContain("OpenAI4S itself runs in");
  });

  it("without the new payload fields it claims neither", async () => {
    const { permContext } = await import("./permission");
    const lines = permContext({ tool: "env_setup", input: { packages: ["x"], environment: "base" } }).lines;
    expect(lines.join("\n")).not.toContain("OpenAI4S itself runs in");
    expect(lines.join("\n")).not.toContain("Every session that uses");
    expect(lines.join("\n")).not.toContain("Only this session");
    expect(lines.join("\n")).toContain("To undo");
  });

  it("still offers only once, with the details block closed", () => {
    renderPermissionCard(install);
    const node = card().card;
    expect(node.querySelectorAll(".perm-scope")).toHaveLength(0);
    expect(node.querySelector(".perm-more")!.querySelectorAll(".perm-ctx")).toHaveLength(2);
    const body = node.children.filter((c) => c.classes.has("perm-ctx")).map((c) => c.textContent);
    expect(body.join("\n")).not.toContain("/app/.venv");
  });
});

describe("G-87: the domain card a fetch outside the categories raises", () => {
  it("shows the whole address and why it asks, without an agent-reason label", () => {
    renderPermissionCard({
      decision_id: "d-g87",
      frame_id: "f-1",
      tool: "request_network_access",
      kind: "fetch",
      title: "Reading example.org",
      target: "example.org",
      input: { url: "https://example.org/data.json" },
      scopes: ["once", "conversation", "project", "global"],
      suggested_patterns: ["example.org", "*"],
    });
    const node = card().card;
    expect(node.querySelector(".perm-detail")!.textContent).toBe("https://example.org/data.json");
    const lines = node.children.filter((c) => c.classes.has("perm-ctx")).map((c) => c.textContent);
    expect(lines).toEqual([
      "example.org is outside the allowlist categories switched on in Settings → Network. Allowing it here does not switch a category on; a wider scope remembers this host only.",
    ]);
    expect(lines.join("\n")).not.toContain("supplied by the agent");
  });
});

// G-93: Auto Mode's state as the session options menu last read it. Hoisted by
// Vitest above the imports, like every `vi.mock`.
const autoMode = vi.hoisted(() => ({ status: { phase: "idle" } as Record<string, unknown> }));
vi.mock("../automode/status", () => ({ autoModeStatus: () => autoMode.status }));

describe("G-93: the first card of a session points at Auto Mode", () => {
  const ask = (id: string, frame = "f-g93") => ({
    decision_id: id,
    frame_id: frame,
    tool: "bash",
    target: "Rscript -e 'library(DESeq2)'",
    input: { command: "Rscript -e 'library(DESeq2)'" },
  });
  const ready = (preset: string, approvals: string) => ({
    phase: "ready",
    frameId: "f-g93",
    view: { selection: { preset, approvals_reviewer: approvals } },
  });
  const pointerOf = (id: string) =>
    messages.querySelectorAll(".perm-card").find((c) => c.dataset.decisionId === id)!.querySelector(".perm-automode");

  beforeEach(async () => {
    const { resetAutoModePointer } = await import("./permission");
    resetAutoModePointer();
    autoMode.status = { phase: "idle" };
  });

  it("shows once per session, with a button that opens the setting and enables nothing", async () => {
    const clicked: string[] = [];
    const optionsButton = { click: () => clicked.push("session-options") };
    const doc = document as unknown as { getElementById: (id: string) => unknown };
    const original = doc.getElementById;
    doc.getElementById = (id: string) => (id === "session-options-btn" ? optionsButton : original(id));
    const writes: unknown[] = [];
    vi.stubGlobal("fetch", (...args: unknown[]) => {
      writes.push(args);
      return Promise.resolve({ ok: true, status: 200, text: () => Promise.resolve("{}") });
    });
    renderPermissionCard(ask("d-g93a"));
    const pointer = pointerOf("d-g93a")!;
    expect(pointer.querySelector(".perm-automode-text")!.textContent).toBe(
      "Approving routine steps one by one? Auto Mode can review approvals for you.",
    );
    const button = pointer.querySelector(".perm-automode-btn")!;
    expect(button.textContent).toBe("Open Auto Mode settings");
    button.onclick!();
    expect(clicked).toEqual(["session-options"]);
    expect(writes).toEqual([]);
    // The second card of the same session does not repeat it; another session's first does.
    renderPermissionCard(ask("d-g93b"));
    expect(pointerOf("d-g93b")).toBeNull();
    renderPermissionCard(ask("d-g93c", "f-other"));
    expect(pointerOf("d-g93c")).not.toBeNull();
  });

  it.each([
    ["the autonomous preset", ready("autonomous", "auto_review")],
    ["auto review of approvals", ready("off", "auto_review")],
  ])("is not shown when Auto Mode is on (%s)", (_why, status) => {
    autoMode.status = status;
    renderPermissionCard(ask("d-g93d"));
    expect(pointerOf("d-g93d")).toBeNull();
  });

  it("is shown when Auto Mode is read as off", () => {
    autoMode.status = ready("off", "user");
    renderPermissionCard(ask("d-g93e"));
    expect(pointerOf("d-g93e")).not.toBeNull();
  });

  it("follows a language switch", async () => {
    renderPermissionCard(ask("d-g93f"));
    await setLang("zh");
    const { relabelPermissionCards } = await import("./permission");
    relabelPermissionCards();
    expect(pointerOf("d-g93f")!.querySelector(".perm-automode-btn")!.textContent).toBe("打开自动模式设置");
  });
});

// G-21: `env_create_task` (lane VB) asked with the generic card: the server's
// English title and the bare target. It is built like the install card now.
describe("G-21: the task-environment card says what is built and where", () => {
  const create = {
    decision_id: "d-g21",
    frame_id: "f-1",
    tool: "env_create_task",
    kind: "env",
    title: "Creating environment task-ml-regression with scikit-learn>=1.5, pandas",
    target: "task-ml-regression: python=3.11 scikit-learn>=1.5 pandas",
    input: {
      environment: "task-ml-regression",
      target_env_name: "task-ml-regression",
      packages: ["scikit-learn>=1.5", "pandas"],
      python: "3.11",
      channel: "conda-forge",
      location: "OpenAI4S data folder",
      target_is_app_env: false,
      affects_all_sessions: false,
      reason: "sklearn is not in any existing environment.",
    },
    scopes: ["once", "conversation", "project", "global"],
  };

  afterEach(async () => {
    await setLang("en");
  });

  it("names the packages, the environment, Python, channel, place and the agent's reason", async () => {
    const { permActionLine, permContext, permTitle } = await import("./permission");
    expect(permTitle(create)).toBe("Create the task-ml-regression environment for this task");
    expect(permActionLine(create)).toEqual({ mono: true, text: "scikit-learn>=1.5 pandas" });
    expect(permContext(create).lines).toEqual([
      "New environment: task-ml-regression",
      "Python version: 3.11",
      "Packages come only from the conda-forge channel.",
      "Built in the OpenAI4S data folder; no existing environment changes.",
      "Once it is built, this session's Python kernel switches to it from the next cell. The build can take minutes.",
      "The agent's reason: sklearn is not in any existing environment.",
      "Reason supplied by the agent, not checked by OpenAI4S.",
      "Every new environment asks; this approval is not remembered.",
    ]);
  });

  it("offers only once, even when an older request carries every scope", () => {
    renderPermissionCard(create);
    const node = messages.querySelectorAll(".perm-card").find((c) => c.dataset.decisionId === "d-g21")!;
    expect(node.querySelectorAll(".perm-scope")).toHaveLength(0);
    expect(node.querySelector(".perm-title")!.textContent).toBe("Create the task-ml-regression environment for this task");
  });

  it("claims only the fields it carries", async () => {
    const { permContext, permTitle } = await import("./permission");
    const bare = { decision_id: "d-g21b", frame_id: "f-1", tool: "env_create_task", input: { packages: "not-a-list" } };
    expect(permTitle(bare)).toBe("Create a new environment for this task");
    const lines = permContext(bare).lines;
    expect(lines.join("\n")).not.toContain("New environment:");
    expect(lines.join("\n")).not.toContain("Python version");
    expect(lines.join("\n")).not.toContain("channel");
    expect(lines.join("\n")).not.toContain("data folder");
    expect(lines.join("\n")).not.toContain("agent's reason");
    expect(lines[lines.length - 1]).toBe("Every new environment asks; this approval is not remembered.");
    expect(() => renderPermissionCard(bare)).not.toThrow();
    expect(() => renderPermissionCard({ decision_id: "d-g21c", frame_id: "f-1", tool: "env_create_task" })).not.toThrow();
  });

  it("says why a request it could not read is refused, and speaks Chinese", async () => {
    const { permContext, permTitle } = await import("./permission");
    const broken = { tool: "env_create_task", input: { error: "`python` must look like '3.11'" } };
    expect(permContext(broken).lines[0]).toBe("The request is not valid: `python` must look like '3.11'");
    expect(permContext(broken).lines.join("\n")).not.toContain("switches to it");
    await setLang("zh");
    expect(permTitle(create)).toBe("为这个任务新建环境 task-ml-regression");
    expect(permContext(create).lines[3]).toBe("建在 OpenAI4S 数据目录里；不改动任何已有环境。");
  });
});

// Owner decision 14: the server refuses a remembered answer whose text names
// no host (`network_rule_refused`). The card said so in the server's English,
// on a Chinese page too; it says it as Settings -> Permissions does.
describe("a remembered answer refused for a text that names no host", () => {
  const networkCard = {
    decision_id: "d-o14",
    frame_id: "f-1",
    tool: "request_network_access",
    target: "other.example",
    input: { domain: "other.example" },
    suggested_patterns: ["other.example"],
  };
  const serverWords = "Not saved: a network rule is matched against the host a request goes to";

  async function answeredAlways(lang: "en" | "zh", decisionId: string): Promise<{ allow: El; deny: El }> {
    vi.stubGlobal("fetch", () =>
      Promise.resolve({
        ok: false,
        status: 400,
        text: () =>
          Promise.resolve(JSON.stringify({ ok: false, error: serverWords, code: "network_rule_refused" })),
      }),
    );
    await setLang(lang);
    renderPermissionCard({ ...networkCard, decision_id: decisionId });
    const node = messages.querySelectorAll(".perm-card").find((c) => c.dataset.decisionId === decisionId)!;
    node
      .querySelectorAll(".perm-seg")
      .find((b) => b.dataset.scope === "global")!
      .onclick!();
    node.querySelector(".perm-in")!.value = "10.0.0.0/8";
    const allow = node.querySelector(".perm-allow")!;
    allow.onclick!();
    await settle();
    return { allow, deny: node.querySelector(".perm-deny")! };
  }

  it("says it in Chinese on a Chinese page, and the card can be answered again", async () => {
    const { allow, deny } = await answeredAlways("zh", "d-o14-zh");
    expect(hintBox.textContent).toContain("未保存：没有哪个主机写作“10.0.0.0/8”");
    expect(hintBox.textContent).toContain("*.example.org");
    expect(hintBox.textContent).not.toContain(serverWords);
    expect(allow.disabled).toBe(false);
    expect(deny.disabled).toBe(false);
  });

  it("says it in the page's own words in English", async () => {
    await answeredAlways("en", "d-o14-en");
    expect(hintBox.textContent).toContain("Not saved: no host is written “10.0.0.0/8”");
    expect(hintBox.textContent).toContain("2001:db8::1");
    expect(hintBox.textContent).not.toContain(serverWords);
  });
});
