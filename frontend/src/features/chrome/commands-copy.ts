/**
 * Copy for the workbench's navigation commands: the documentation entry
 * (G-43), key hints and the shortcuts list (G-40), the palette's new commands,
 * result keys and scope (G-39). Feature-local because the generated
 * `i18n/en.ts` / `zh.ts` are byte-checked extracts.
 */

import { copyLookup, type CopyTable } from "../../i18n/copy";

const COPY: CopyTable = {
  zh: {
    "cmd.docs": "文档",
    "cmd.docsTip": "在新标签页打开 OpenAI4S 文档",
  },
  en: {
    "cmd.docs": "Documentation",
    "cmd.docsTip": "Open the OpenAI4S documentation in a new tab",
  },
};

export const cmdT = copyLookup(COPY);
