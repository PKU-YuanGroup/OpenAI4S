/**
 * G-29: the example sessions from other fields, offered in the empty session
 * of the Example project beside the biology example.
 *
 * `GET /example/disciplines` lists them with the session each became;
 * "Add these examples" posts `{confirm: true, lang, order}` and follows the
 * seed until it ends. The list -- and the order they are seeded in -- puts
 * the researcher's own field first (G-30 answers, `rankByProfile`).
 */

import { isReady } from "../../compat/stub";
import { LANG } from "../../i18n/runtime";
import { currentId } from "../../stores/session";
import { el } from "../messages/dom";
import { rankByProfile, researchProfile, type ResearchProfile } from "../onboarding/profile";
import { api, apiErrorText } from "../sessions/api";
import { examplesT } from "./copy";
import "./examples.css";

export const EXAMPLE_PROJECT = "proj_example";
const POLL_MS = 1500;

export type DisciplineExample = {
  key: string;
  field: string;
  data: string[];
  name: { en?: string; zh?: string };
  frame_id: string | null;
};

export type DisciplineStatus = {
  examples: DisciplineExample[];
  running: boolean;
  error: string | null;
};

function asText(value: unknown): string {
  return typeof value === "string" ? value : "";
}

/** The route's answer, with anything malformed dropped. */
export function sanitizeDisciplines(raw: unknown): DisciplineStatus {
  const row = raw && typeof raw === "object" ? (raw as Record<string, unknown>) : {};
  const list = Array.isArray(row.examples) ? row.examples : [];
  const examples = list
    .map((item) => (item && typeof item === "object" ? (item as Record<string, unknown>) : null))
    .filter((item): item is Record<string, unknown> => !!item && !!asText(item.key))
    .map((item) => {
      const name = item.name && typeof item.name === "object" ? (item.name as Record<string, unknown>) : {};
      return {
        key: asText(item.key),
        field: asText(item.field),
        data: Array.isArray(item.data) ? item.data.map(asText).filter(Boolean) : [],
        name: { en: asText(name.en), zh: asText(name.zh) },
        frame_id: asText(item.frame_id) || null,
      };
    });
  return { examples, running: row.running === true, error: asText(row.error) || null };
}

/** The examples with the researcher's field first, then their kind of data. */
export function orderedExamples(
  examples: DisciplineExample[],
  profile: ResearchProfile = researchProfile.value,
): DisciplineExample[] {
  return rankByProfile(
    examples.map((example) => ({ ...example, fields: [example.field] })),
    profile,
  ).map(({ fields: _fields, ...example }) => example);
}

export async function readDisciplines(): Promise<DisciplineStatus> {
  return sanitizeDisciplines(await api("/example/disciplines"));
}

export async function requestDisciplines(order: string[]): Promise<DisciplineStatus> {
  return sanitizeDisciplines(
    await api("/example/disciplines", {
      method: "POST",
      body: JSON.stringify({ confirm: true, lang: LANG, order }),
    }),
  );
}

function exampleName(example: DisciplineExample): string {
  return (LANG === "zh" ? example.name.zh : example.name.en) || example.name.en || example.key;
}

function openSession(frameId: string): void {
  const open = (globalThis as Record<string, unknown>).openConversation;
  if (isReady(open)) void (open as (fid: string, pid: string) => unknown)(frameId, EXAMPLE_PROJECT);
}

/** Fill `slot` with the card; nothing is shown when the list cannot be read. */
export function mountDisciplineCard(slot: HTMLElement): void {
  const frame = currentId.value;
  const live = () => currentId.value === frame && slot.isConnected !== false;
  const box = el("section", "examples-card");
  box.setAttribute("aria-labelledby", "examples-card-title");
  const title = el("div", "examples-title", examplesT("examples.title"));
  title.id = "examples-card-title";
  const hint = el("div", "examples-hint", examplesT("examples.hint"));
  const list = el("ul", "examples-list");
  const button = el("button", "solid-btn", examplesT("examples.run")) as HTMLButtonElement;
  button.type = "button";
  button.dataset.examplesRun = "";
  const note = el("div", "examples-note");
  note.setAttribute("role", "status");
  for (const part of [title, hint, list, button, note]) box.appendChild(part);

  const paint = (st: DisciplineStatus): string[] => {
    while (list.firstChild) list.removeChild(list.firstChild);
    const ordered = orderedExamples(st.examples);
    for (const example of ordered) {
      const item = el("li", "examples-item");
      item.dataset.example = example.key;
      const label = el("span", "examples-name", exampleName(example));
      item.appendChild(label);
      if (example.frame_id) {
        const open = el("button", "outline-btn small", examplesT("examples.open")) as HTMLButtonElement;
        open.type = "button";
        open.setAttribute("aria-label", examplesT("examples.open") + " — " + exampleName(example));
        const fid = example.frame_id;
        open.onclick = () => openSession(fid);
        item.appendChild(open);
      } else {
        item.appendChild(el("span", "examples-state", examplesT("examples.notYet")));
      }
      list.appendChild(item);
    }
    const missing = ordered.filter((example) => !example.frame_id);
    button.hidden = missing.length === 0;
    return ordered.map((example) => example.key);
  };

  let order: string[] = [];
  const follow = (st: DisciplineStatus): void => {
    if (!live()) return;
    order = paint(st);
    if (st.running) {
      button.disabled = true;
      button.textContent = examplesT("examples.running");
      setTimeout(() => {
        if (live()) readDisciplines().then(follow, (error: unknown) => fail(apiErrorText(error)));
      }, POLL_MS);
      return;
    }
    button.disabled = false;
    button.textContent = examplesT("examples.run");
    note.textContent = st.error ? examplesT("examples.failed", st.error) : "";
  };
  const fail = (message: string): void => {
    button.disabled = false;
    button.textContent = examplesT("examples.run");
    note.textContent = examplesT("examples.failed", message);
  };
  button.onclick = () => {
    button.disabled = true;
    button.textContent = examplesT("examples.running");
    requestDisciplines(order).then(follow, (error: unknown) => fail(apiErrorText(error)));
  };
  readDisciplines()
    .then((st) => {
      if (!live() || !st.examples.length) return;
      slot.appendChild(box);
      follow(st);
    })
    .catch(() => undefined);
}
