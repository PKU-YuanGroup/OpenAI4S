import { describe, expect, it, vi } from "vitest";

// G-97: there was no record of the intended use, no notice for a skill whose
// model or data licence restricts commercial use, and no third-party licence
// list. Settings -> Licensing has all three.

const sent = vi.hoisted(() => [] as Array<{ path: string; body: unknown }>);
vi.mock("../customize/api", () => ({
  api: vi.fn(async (path: string, init?: RequestInit) => {
    sent.push({ path, body: init?.body ? JSON.parse(String(init.body)) : null });
    return { use_intent: "commercial", restricted_skills: [], third_party: [] };
  }),
  apiErrorText: String,
}));

import { LicensingBody } from "../../components/customize/LicensingTab";
import { CUST_TABS, OPERATOR_TABS, custTabLabel } from "../customize/tabs";
import { confirmSkill, sanitizeLicensing, setUseIntent } from "./licensing";

type VNode = { type?: unknown; props?: Record<string, unknown> & { children?: unknown } };

function all(node: unknown, match: (n: VNode) => boolean, out: VNode[] = []): VNode[] {
  if (Array.isArray(node)) {
    for (const child of node) all(child, match, out);
    return out;
  }
  if (!node || typeof node !== "object") return out;
  const vnode = node as VNode;
  if (match(vnode)) out.push(vnode);
  return all(vnode.props?.children, match, out);
}

function textOf(node: unknown): string {
  if (node == null || typeof node === "boolean") return "";
  if (typeof node === "string" || typeof node === "number") return String(node);
  if (Array.isArray(node)) return node.map(textOf).join("");
  return textOf((node as VNode).props?.children);
}

const DIGEST = "a".repeat(64);
const OTHER = "b".repeat(64);

const DATA = sanitizeLicensing({
  use_intent: "commercial",
  restricted_skills: [
    { name: "weights-nc", digest: DIGEST, note: "Weights are for non-commercial research.", license: "MIT", confirmed: false },
  ],
  third_party: [
    { name: "3Dmol.js", kind: "web", license: "BSD-3-Clause", version: "", used_for: "molecule viewer" },
    { name: "bioskills", kind: "skill", license: "MIT License", source: "github.com/x/y@abc", used_for: "bundled skill" },
  ],
});

describe("Settings -> Licensing (G-97)", () => {
  it("is a tab every reader can open", () => {
    expect(CUST_TABS).toContain("licensing");
    expect(OPERATOR_TABS.has("licensing")).toBe(false);
    expect(custTabLabel("licensing")).toBe("Licensing");
  });

  it("drops an intent it does not know", () => {
    expect(sanitizeLicensing({ use_intent: "sometimes" }).use_intent).toBe("");
  });

  it("drops a restricted row that names no document: it cannot be confirmed", () => {
    const rows = sanitizeLicensing({
      restricted_skills: [
        { name: "weights-nc", note: "n", license: "", confirmed: false },
        { name: "weights-nc", digest: DIGEST, note: "n", license: "", confirmed: false },
      ],
    }).restricted_skills;
    expect(rows.map((row) => row.digest)).toEqual([DIGEST]);
  });

  it("shows two skills of one name as two rows, each confirming its own document", async () => {
    const calls: Array<() => Promise<unknown>> = [];
    const data = sanitizeLicensing({
      use_intent: "commercial",
      restricted_skills: [
        { name: "lab-fold", digest: DIGEST, note: "Weights are CC-BY-NC.", license: "", confirmed: true },
        { name: "lab-fold", digest: OTHER, note: "Data is for academic use only.", license: "", confirmed: false },
      ],
      third_party: [],
    });
    const tree = LicensingBody({ data, readOnly: false, onChange: (action) => calls.push(action) });
    const rows = all(tree, (n) => n.type === "li" && n.props?.["data-restricted-skill"] === "lab-fold");
    expect(rows.map((n) => n.props?.["data-restricted-digest"])).toEqual([DIGEST, OTHER]);
    expect(new Set(rows.map((n) => (n as { key?: unknown }).key)).size).toBe(2);
    expect(textOf(rows[0])).toContain("Weights are CC-BY-NC.");
    expect(textOf(rows[1])).toContain("Data is for academic use only.");
    expect(textOf(rows[1])).toContain(OTHER.slice(0, 12));
    const boxes = all(tree, (n) => n.type === "input" && n.props?.type === "checkbox");
    expect(boxes.map((n) => n.props?.checked)).toEqual([true, false]);
    (boxes[1]!.props!.onChange as (e: unknown) => void)({ currentTarget: { checked: true } });
    expect(calls).toHaveLength(1);
    const before = sent.length;
    await calls[0]!();
    expect(sent.splice(before)).toEqual([
      { path: "/licensing", body: { confirm: { name: "lab-fold", digest: OTHER, confirmed: true } } },
    ]);
  });

  it("offers the three intents and asks for a confirmation per restricted skill", () => {
    const calls: unknown[] = [];
    const tree = LicensingBody({ data: DATA, readOnly: false, onChange: (action) => calls.push(action) });
    const radios = all(tree, (n) => n.type === "input" && n.props?.type === "radio");
    expect(radios.map((n) => n.props?.value)).toEqual(["non_commercial", "commercial", ""]);
    expect(radios.find((n) => n.props?.checked)?.props?.value).toBe("commercial");
    const box = all(tree, (n) => n.type === "input" && n.props?.type === "checkbox")[0]!;
    expect(box.props?.checked).toBe(false);
    expect(textOf(tree)).toContain("I hold a licence that allows commercial use of weights-nc");
    expect(textOf(tree)).toContain("Weights are for non-commercial research.");
    (box.props!.onChange as (e: unknown) => void)({ currentTarget: { checked: true } });
    expect(calls).toHaveLength(1);
  });

  it("lists the third-party licences, and a team member cannot change anything", () => {
    const tree = LicensingBody({ data: DATA, readOnly: true, onChange: () => undefined });
    const table = all(tree, (n) => n.type === "table")[0]!;
    expect(textOf(table)).toContain("3Dmol.js");
    expect(textOf(table)).toContain("BSD-3-Clause");
    expect(textOf(table)).toContain("bundled skill · github.com/x/y@abc");
    expect(all(tree, (n) => n.type === "fieldset")[0]!.props?.disabled).toBe(true);
    expect(all(tree, (n) => n.props?.type === "checkbox")[0]!.props?.disabled).toBe(true);
  });

  it("sends the intent and a confirmation as PUT /licensing", async () => {
    await setUseIntent("non_commercial");
    await confirmSkill("weights-nc", DIGEST, true);
    expect(sent).toEqual([
      { path: "/licensing", body: { use_intent: "non_commercial" } },
      { path: "/licensing", body: { confirm: { name: "weights-nc", digest: DIGEST, confirmed: true } } },
    ]);
  });
});
