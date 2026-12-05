import { el } from "./api";
import { countKey, countText, filesT } from "./copy";
import "./source-lines.css";

/**
 * H-101: line numbers and "go to line N" for the text and code viewer.
 *
 * The numbers are a separate, `aria-hidden` gutter beside the source `<pre>`,
 * not part of it: the `<pre>` keeps exactly the file's text (or its
 * highlighted markup), so selecting and copying the source never picks up a
 * number, and the gutter itself cannot be selected (`user-select: none`).
 * Numbered source does not wrap: a wrapped line would push every later
 * number out of line with its text, so a long line scrolls sideways instead.
 */

/** Lines in `text`; a final newline ends the last line rather than starting another. */
export function lineCount(text: string): number {
  let lines = 1;
  for (let i = 0; i < text.length; i++) if (text.charCodeAt(i) === 10) lines++;
  if (text.length && text.charCodeAt(text.length - 1) === 10) lines--;
  return Math.max(1, lines);
}

function gutterText(lines: number): string {
  const out = new Array<string>(lines);
  for (let i = 0; i < lines; i++) out[i] = String(i + 1);
  return out.join("\n");
}

/** Where line 1 starts inside the frame, and how tall a line is, in CSS pixels. */
function lineMetrics(pre: HTMLElement): { top: number; height: number } {
  const view =
    typeof getComputedStyle === "function" ? (getComputedStyle(pre) as Pick<CSSStyleDeclaration, "lineHeight" | "paddingTop">) : null;
  const height = view ? parseFloat(view.lineHeight) : NaN;
  const pad = view ? parseFloat(view.paddingTop) : NaN;
  return {
    top: (pre.offsetTop || 0) + (Number.isFinite(pad) ? pad : 16),
    height: Number.isFinite(height) && height > 0 ? height : 20,
  };
}

/**
 * Put `pre` into `container` inside a numbered frame, with a "go to line"
 * bar above it. Returns the function to call with the text `pre` now shows
 * (initially, and again after "show complete text").
 */
export function numberSourceLines(container: HTMLElement, pre: HTMLElement): (text: string) => void {
  const bar = el("div", "renderer-goto");
  const label = el("label", "renderer-goto-label", filesT("viewer.text.goToLine"));
  const input = el("input", "renderer-goto-input");
  input.type = "number";
  input.min = "1";
  input.inputMode = "numeric";
  input.setAttribute("aria-label", filesT("viewer.text.lineNumber"));
  label.appendChild(input);
  bar.appendChild(label);
  const go = el("button", "outline-btn small", filesT("viewer.text.go"));
  go.setAttribute("type", "button");
  bar.appendChild(go);
  const status = el("span", "renderer-goto-status");
  status.setAttribute("role", "status");
  bar.appendChild(status);

  const frame = el("div", "renderer-lines");
  const gutter = el("div", "renderer-gutter");
  gutter.setAttribute("aria-hidden", "true");
  const mark = el("div", "renderer-line-mark");
  mark.setAttribute("aria-hidden", "true");
  mark.hidden = true;
  frame.appendChild(gutter);
  frame.appendChild(pre);
  frame.appendChild(mark);
  container.appendChild(bar);
  container.appendChild(frame);

  let lines = 1;
  const jump = (): void => {
    const wanted = Number(String(input.value).trim());
    if (!Number.isInteger(wanted) || wanted < 1 || wanted > lines) {
      mark.hidden = true;
      status.textContent = filesT(countKey("viewer.text.lineOutOfRange", lines), String(input.value).trim(), countText(lines));
      return;
    }
    status.textContent = filesT("viewer.text.lineShown", wanted.toLocaleString());
    const { top, height } = lineMetrics(pre);
    mark.style.top = `${top + (wanted - 1) * height}px`;
    mark.style.height = `${height}px`;
    mark.hidden = false;
    if (typeof mark.scrollIntoView === "function") mark.scrollIntoView({ block: "center" });
  };
  go.onclick = jump;
  input.onkeydown = (event: KeyboardEvent) => {
    if (event.key !== "Enter") return;
    event.preventDefault();
    jump();
  };
  return (text: string) => {
    lines = lineCount(text);
    gutter.textContent = gutterText(lines);
    input.max = String(lines);
    mark.hidden = true;
  };
}
