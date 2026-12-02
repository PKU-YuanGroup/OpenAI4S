import { el } from "./api";
import { filesT } from "./copy";
import { renderSheet } from "./sheet";
import "./json-view.css";

/**
 * H-102: a JSON file whose `rows` / `data` / `candidates` / `items` (or top
 * level array) is a table keeps that table, and a "Raw JSON" tab shows the
 * whole document as a collapsible tree. Before, only the table was drawn and
 * everything else in the file (an `experiment` object beside `rows`, say)
 * could not be seen at all.
 *
 * The tree is built only when the tab is first opened, and each object or
 * array builds its children only when it is first expanded, a page at a time,
 * so a large document costs nothing until someone looks. Keys and values go
 * into the DOM as text only.
 */

/** The same test the text viewer uses to send a file to the JSON branch. */
export function isJsonArtifact(a: { filename?: string | null; content_type?: string | null }): boolean {
  return /json/.test(String(a.content_type || "").toLowerCase()) || /\.json$/i.test(String(a.filename || ""));
}

/** Children an expanded object or array shows before "show more". */
export const JSON_CHILD_PAGE = 200;

function count(n: number, one: string, many: string): string {
  return n === 1 ? filesT(one) : filesT(many, n.toLocaleString());
}

function leaf(key: string | null, value: unknown): HTMLElement {
  const row = el("div", "json-leaf");
  if (key !== null) row.appendChild(el("span", "json-key", key));
  let kind: string = value === null ? "null" : typeof value;
  let text: string;
  if (Array.isArray(value)) {
    kind = "empty";
    text = "[]";
  } else if (value !== null && typeof value === "object") {
    kind = "empty";
    text = "{}";
  } else if (typeof value === "string") {
    text = JSON.stringify(value);
  } else {
    text = String(value);
  }
  row.appendChild(el("span", `json-value json-${kind}`, text));
  return row;
}

function node(key: string | null, value: unknown, open: boolean): HTMLElement {
  if (value === null || typeof value !== "object") return leaf(key, value);
  const list = Array.isArray(value) ? (value as unknown[]) : null;
  const record = value as Record<string, unknown>;
  const keys = list ? null : Object.keys(record);
  const total = list ? list.length : (keys as string[]).length;
  if (!total) return leaf(key, value);

  const details = el("details", "json-node");
  const summary = el("summary", "json-summary");
  if (key !== null) summary.appendChild(el("span", "json-key", key));
  summary.appendChild(el("span", "json-brace", list ? "[…]" : "{…}"));
  summary.appendChild(
    el(
      "span",
      "json-count",
      list ? count(total, "viewer.json.item", "viewer.json.items") : count(total, "viewer.json.key", "viewer.json.keys"),
    ),
  );
  details.appendChild(summary);
  const children = el("div", "json-children");
  details.appendChild(children);
  const more = el("button", "outline-btn small json-more");
  more.setAttribute("type", "button");
  more.hidden = true;
  details.appendChild(more);

  let shown = 0;
  const page = (): void => {
    const end = Math.min(total, shown + JSON_CHILD_PAGE);
    for (let i = shown; i < end; i++) {
      if (list) children.appendChild(node(String(i), list[i], false));
      else {
        const name = (keys as string[])[i] as string;
        children.appendChild(node(name, record[name], false));
      }
    }
    shown = end;
    more.hidden = shown >= total;
    more.textContent = filesT("viewer.json.more", (total - shown).toLocaleString());
  };
  more.onclick = page;
  details.ontoggle = () => {
    if (details.open && !shown) page();
  };
  if (open) {
    details.open = true;
    page();
  }
  return details;
}

/** The whole document as a tree; the top level starts expanded. */
export function jsonTree(value: unknown): HTMLElement {
  const tree = el("div", "json-tree");
  tree.appendChild(node(null, value, true));
  return tree;
}

/**
 * The table a JSON file contains, with a "Raw JSON" tab beside it. When the
 * text does not parse as JSON (a `.json` name over delimited text, say) there
 * is no document to show, and only the table is drawn, as before.
 */
export function renderJsonTable(container: HTMLElement, rows: Record<string, unknown>[], text: string): void {
  let doc: unknown;
  try {
    doc = JSON.parse(text);
  } catch {
    renderSheet(container, rows);
    return;
  }
  const tabs = el("div", "json-tabs");
  tabs.setAttribute("role", "tablist");
  const tab = (label: string): HTMLButtonElement => {
    const button = el("button", "json-tab", label);
    button.setAttribute("type", "button");
    button.setAttribute("role", "tab");
    tabs.appendChild(button);
    return button;
  };
  const tableTab = tab(filesT("viewer.json.table"));
  const rawTab = tab(filesT("viewer.json.raw"));
  const tablePane = el("div", "json-pane");
  const rawPane = el("div", "json-pane");
  tablePane.setAttribute("role", "tabpanel");
  rawPane.setAttribute("role", "tabpanel");
  container.appendChild(tabs);
  container.appendChild(tablePane);
  container.appendChild(rawPane);
  renderSheet(tablePane, rows);

  let built = false;
  const show = (raw: boolean): void => {
    if (raw && !built) {
      rawPane.appendChild(jsonTree(doc));
      built = true;
    }
    tablePane.hidden = raw;
    rawPane.hidden = !raw;
    tableTab.setAttribute("aria-selected", String(!raw));
    rawTab.setAttribute("aria-selected", String(raw));
    tableTab.classList.toggle("active", !raw);
    rawTab.classList.toggle("active", raw);
  };
  tableTab.onclick = () => show(false);
  rawTab.onclick = () => show(true);
  show(false);
}
