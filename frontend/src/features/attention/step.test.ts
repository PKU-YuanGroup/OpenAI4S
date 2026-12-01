/**
 * G-34: a needs-you card says which step it is stuck on and how long it has
 * waited ("Stuck at: Fetch a web page: eutils.ncbi.nlm.nih.gov · waiting 9m").
 */
import { afterEach, describe, expect, it, vi } from "vitest";

vi.mock("../../features/attention/navigate", async (orig) => ({
  ...(await orig<typeof import("./navigate")>()),
  applyNavigation: vi.fn(),
}));

import { LANG, setLang } from "../../i18n/runtime";
import { AttentionCard } from "../../components/attention/AttentionCard";
import { cardsFromItems } from "./parse";
import { parseStep, stepLabel, waitedFor } from "./step";
import { DOCK_FOR, type AttentionSourceKind } from "./types";

const NOW = 1_700_000_000_000;
const MIN = 60_000;

function item(kind: AttentionSourceKind, extra: Record<string, unknown> = {}) {
  return {
    id: `${kind}:src`,
    source_kind: kind,
    source_id: "src",
    state: kind === "approval" ? "pending" : kind === "recovery" ? "failed" : "view_only",
    severity: "high",
    frame_id: "frame-1",
    project_id: null,
    title: "Literature scan",
    updated_at: NOW - 9 * MIN,
    target: { surface: "session", dock: DOCK_FOR[kind], frame_id: "frame-1" },
    action_hint: "approve",
    ...extra,
  };
}

type VNode = { props?: Record<string, unknown> & { children?: unknown; class?: string } };

function textOf(node: unknown): string {
  if (node == null || typeof node === "boolean") return "";
  if (typeof node === "string" || typeof node === "number") return String(node);
  if (Array.isArray(node)) return node.map(textOf).join("");
  return textOf((node as VNode).props?.children);
}

function byClass(node: unknown, cls: string): VNode | null {
  if (!node || typeof node !== "object") return null;
  if (Array.isArray(node)) {
    for (const child of node) {
      const hit = byClass(child, cls);
      if (hit) return hit;
    }
    return null;
  }
  const vnode = node as VNode;
  if (String(vnode.props?.class || "").split(/\s+/).includes(cls)) return vnode;
  return byClass(vnode.props?.children, cls);
}

afterEach(async () => {
  if (LANG !== "en") await setLang("en");
});

describe("what a needs-you card is stuck on", () => {
  it("names the tool and host of a pending approval and how long it has waited", async () => {
    await setLang("en");
    const [card] = cardsFromItems(
      [item("approval", { step: { tool: "web_fetch", target: "eutils.ncbi.nlm.nih.gov" } })],
      { now: NOW },
    );
    expect(card!.stuckLabel).toBe("Stuck at: Fetch a web page: eutils.ncbi.nlm.nih.gov · waiting 9m");
    const tree = AttentionCard({ card: card! });
    expect(textOf(byClass(tree, "attn-step"))).toBe(card!.stuckLabel);
    // The wait replaces the bare "9m ago" in the foot.
    expect(byClass(tree, "attn-when")).toBeNull();
  });

  it("says so in Chinese", async () => {
    await setLang("zh");
    const [card] = cardsFromItems([item("approval", { step: { tool: "bash", target: "samtools" } })], {
      now: NOW,
    });
    expect(card!.stuckLabel).toBe("卡在：运行命令（samtools） · 已等 9 分钟");
  });

  it("falls back to the kind when the daemon sent no step", async () => {
    await setLang("en");
    const cards = cardsFromItems([item("approval"), item("recovery", { id: "recovery:src" })], { now: NOW });
    expect(cards.map((c) => c.stuckLabel)).toEqual([
      "Stuck at: your approval · waiting 9m",
      "Stuck at: restoring the session failed · waiting 9m",
    ]);
  });

  it("keeps progress cards free of a stuck line", () => {
    const [card] = cardsFromItems(
      [item("running", { state: "running", severity: "medium", action_hint: "watch" })],
      { now: NOW },
    );
    expect(card!.stuckLabel).toBe("");
  });

  it("refuses a malformed step and keeps an unknown tool's own name", () => {
    expect(parseStep({ tool: "rm -rf /", target: "x" })).toBeNull();
    expect(parseStep("web_fetch")).toBeNull();
    expect(stepLabel("approval", "pending", { tool: "brand_new_tool", target: null })).toBe("brand_new_tool");
  });

  it("formats the wait in minutes, hours and days", async () => {
    await setLang("en");
    expect(waitedFor(NOW - 20_000, NOW)).toBe("<1m");
    expect(waitedFor(NOW - 125 * MIN, NOW)).toBe("2h 5m");
    expect(waitedFor(NOW - 3 * 24 * 60 * MIN, NOW)).toBe("3d");
    expect(waitedFor(0, NOW)).toBe("");
  });
});
