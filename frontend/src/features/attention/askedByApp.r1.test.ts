/**
 * R1-UIC-5: the attention board's card for the app's own question (the
 * contact e-mail) carries the daemon's `asked_by_app` mark as an "OpenAI4S
 * asks" badge. A model's `ask_user` that copies the card's header gets the
 * same "Stuck at" line and no badge.
 */
import { afterEach, describe, expect, it } from "vitest";
import { LANG, setLang } from "../../i18n/runtime";
import { AttentionCard } from "../../components/attention/AttentionCard";
import { cardsFromItems, parseAttentionPage } from "./parse";
import { parseStep } from "./step";
import { DOCK_FOR } from "./types";

const NOW = 1_700_000_000_000;

function question(id: string, step: unknown) {
  return {
    id: "question:" + id,
    source_kind: "question",
    source_id: id,
    state: "waiting",
    severity: "high",
    frame_id: "frame-" + id,
    project_id: null,
    title: "Scripted check",
    updated_at: NOW - 60_000,
    target: { surface: "session", dock: DOCK_FOR.question, frame_id: "frame-" + id },
    action_hint: "answer",
    step,
  };
}

type VNode = { props?: { class?: string; children?: unknown } };
function spans(node: unknown, out: VNode[] = []): VNode[] {
  if (Array.isArray(node)) node.forEach((n) => spans(n, out));
  else if (node && typeof node === "object") {
    out.push(node as VNode);
    spans((node as VNode).props?.children, out);
  }
  return out;
}
const badge = (card: unknown) => spans(card).find((n) => n.props?.class === "attn-app");

const before = LANG;
afterEach(async () => {
  await setLang(before);
});

describe("the app's question on the attention board (R1-UIC-5)", () => {
  it("the mark becomes a badge; an imitation with the same header gets none", async () => {
    await setLang("en");
    // As api.ts does: the page is parsed, then its items into cards.
    const page = parseAttentionPage({
      items: [
        question("q-app", { tool: "ask_user", target: "Contact e-mail", asked_by_app: true }),
        question("q-model", { tool: "ask_user", target: "Contact e-mail" }),
      ],
    });
    const [app, model] = cardsFromItems(page.items, { now: NOW });
    expect(app?.askedByApp).toBe(true);
    expect(model?.askedByApp).toBeUndefined();
    expect(app?.stuckLabel).toBe(model?.stuckLabel);
    expect(badge(AttentionCard({ card: app! }))?.props?.children).toBe("OpenAI4S asks");
    expect(badge(AttentionCard({ card: model! }))).toBeUndefined();
  });

  it("only a boolean true is the mark, and only on a question", async () => {
    await setLang("zh");
    expect(parseStep({ tool: "ask_user", target: "x", asked_by_app: "true" })).toEqual({ tool: "ask_user", target: "x" });
    const [approval] = cardsFromItems(
      [{ ...question("q-ap", { tool: "web_fetch", target: "example.org", asked_by_app: true }), source_kind: "approval", id: "approval:q-ap", action_hint: "approve", target: { surface: "session", dock: DOCK_FOR.approval, frame_id: "frame-q-ap" } }],
      { now: NOW },
    );
    expect(approval?.askedByApp).toBeUndefined();
    const [app] = cardsFromItems([question("q-zh", { tool: "ask_user", target: "联系邮箱", asked_by_app: true })], { now: NOW });
    expect(badge(AttentionCard({ card: app! }))?.props?.children).toBe("由应用询问");
  });
});
