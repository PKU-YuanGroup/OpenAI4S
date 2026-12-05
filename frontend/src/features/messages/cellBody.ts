/**
 * H-35: an opened cell card shows its code and its output as two blocks.
 *
 * The body used to be one `<pre>`: the code, a "----- output -----" rule, then
 * whatever the cell printed, with nothing saying whether it was Python or R,
 * which environment ran it, no line numbers and no way to copy the code. The
 * code is now a block whose header names the language and the environment and
 * carries a Copy button, with a line-number gutter beside it (the H-101
 * viewer's approach: a separate `aria-hidden` column, so selecting the code
 * never picks up a number, and code that does not wrap so each number stays on
 * its line). The output is a block of its own under it.
 *
 * The stream still arrives as one text: the server sends the code and the
 * divider together, then the output (`cell_run._start_stream`), and a reopened
 * card is fed the same two parts (`cellCard.ts` `streamedParts`). The sink
 * below splits it at the divider, so the streaming handle's line count and
 * output cap work as before, and the G-58 live tail shows the output block.
 * A sub-agent's card has no code: all of its stream is output.
 */

import { LANG } from "../../i18n/runtime";
import { lineCount } from "../artifacts/source-lines";
import { copyText } from "../chrome/clipboard";
import { kernelLabel } from "../notebook/labels";
import { OUTPUT_DIVIDER, bindStreamingPre, type AppendableText, type StreamingPreHandle } from "./delta";
import { el } from "./dom";

type BodyCopyKey = "copy" | "copyCode" | "copied" | "copyFailed" | "output" | "defaultEnv" | "env";
const COPY: Record<"en" | "zh", Record<BodyCopyKey, string>> = {
  en: {
    copy: "Copy",
    copyCode: "Copy the code",
    copied: "Copied",
    copyFailed: "Copy failed",
    output: "Output",
    defaultEnv: "default",
    env: "env",
  },
  zh: {
    copy: "复制",
    copyCode: "复制代码",
    copied: "已复制",
    copyFailed: "复制失败",
    output: "输出",
    defaultEnv: "默认",
    env: "环境",
  },
};

function copy(key: BodyCopyKey): string {
  return (COPY[LANG === "zh" ? "zh" : "en"] || COPY.en)[key];
}

const DIVIDER_LINE = "\n" + OUTPUT_DIVIDER + "\n";

export type CardBody = {
  body: HTMLElement;
  /** The output `<pre>` (the live stream's `toolPre`). */
  pre: HTMLElement;
  handle: StreamingPreHandle;
};

function gutterText(lines: number): string {
  const out = new Array<string>(lines);
  for (let i = 0; i < lines; i++) out[i] = String(i + 1);
  return out.join("\n");
}

/**
 * `.a-body > (.a-code: header + numbered code) + (.a-output: label + pre)`,
 * with the streaming handle that fills both.
 */
export function buildCardBody(subagent = false): CardBody {
  const body = el("div", "a-body");

  const code = el("div", "os-code a-code");
  code.hidden = true;
  const head = el("div", "oc-head");
  const lang = el("span", "oc-lang");
  lang.appendChild(el("span", "a-lang", kernelLabel("python")));
  head.appendChild(lang);
  const right = el("div", "oc-right");
  const env = el("span", "oc-env a-env");
  env.appendChild(el("span", "oc-env-k", copy("env")));
  env.appendChild(el("span", "oc-env-v", copy("defaultEnv")));
  right.appendChild(env);
  const copyButton = el("button", "a-copy", copy("copy")) as HTMLButtonElement;
  copyButton.type = "button";
  copyButton.setAttribute("aria-label", copy("copyCode"));
  right.appendChild(copyButton);
  head.appendChild(right);
  code.appendChild(head);
  const lines = el("div", "a-lines");
  const gutter = el("div", "a-gutter");
  gutter.setAttribute("aria-hidden", "true");
  const src = el("pre", "a-src");
  lines.appendChild(gutter);
  lines.appendChild(src);
  code.appendChild(lines);

  const output = el("div", "a-output");
  output.hidden = true;
  output.appendChild(el("div", "a-out-head", copy("output")));
  const pre = el("pre", "a-out");
  const outText = document.createTextNode("");
  pre.appendChild(outText);
  output.appendChild(pre);

  if (!subagent) body.appendChild(code);
  body.appendChild(output);

  let source = "";
  const showCode = (text: string): void => {
    source = text;
    src.textContent = text;
    gutter.textContent = gutterText(lineCount(text));
    code.hidden = !text;
  };
  const showOutput = (text: string): void => {
    if (!text) return;
    outText.appendData(text);
    output.hidden = false;
  };
  // Before the divider everything is code (shown as it comes); from the
  // divider on, output. A sub-agent's stream is output from the start.
  let split = subagent;
  let raw = "";
  const sink: AppendableText = {
    appendData(data: string): void {
      if (split) {
        showOutput(data);
        return;
      }
      raw += data;
      const at = raw.indexOf(DIVIDER_LINE);
      if (at < 0) {
        showCode(raw);
        return;
      }
      split = true;
      showCode(raw.slice(0, at));
      const rest = raw.slice(at + DIVIDER_LINE.length);
      raw = "";
      showOutput(rest);
    },
  };

  let reset: ReturnType<typeof setTimeout> | null = null;
  copyButton.onclick = async (event?: Event) => {
    event?.stopPropagation?.();
    const ok = await copyText(source);
    copyButton.textContent = copy(ok ? "copied" : "copyFailed");
    if (reset) clearTimeout(reset);
    reset = setTimeout(() => {
      copyButton.textContent = copy("copy");
      reset = null;
    }, 1600);
  };

  return { body, pre, handle: bindStreamingPre(sink, "") };
}

/**
 * The code block's header: the cell's language and the environment its
 * kernel ran in, from the Cell's `language` and `kernel_id` ("python",
 * "python — struct", "r", "r — bioc"; no suffix is the default environment).
 */
export function labelCardKernel(card: HTMLElement, language: unknown, kernelId: unknown): void {
  const kernel = typeof kernelId === "string" ? kernelId.trim() : "";
  const [base = "", envName = ""] = kernel.split(" — ");
  const lang = typeof language === "string" && language ? language : base || "python";
  const langNode = card.querySelector(".a-code .a-lang");
  if (langNode) langNode.textContent = kernelLabel(lang);
  const envNode = card.querySelector(".a-code .oc-env-v");
  if (envNode) envNode.textContent = envName.trim() || copy("defaultEnv");
}
