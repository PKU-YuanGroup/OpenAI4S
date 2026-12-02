import { copyLookup, type CopyTable } from "../../i18n/copy";

/**
 * Copy for the viewers added in the H-9x round (the Word preview, H-104).
 * Kept apart from `copy.ts` so these viewers do not rewrite the shared Files
 * table; the viewer kind labels stay there, beside the other `viewer.kind.*`
 * names `rendererLabel` reads.
 */
const COPY: CopyTable = {
  zh: {
    // H-104: the Word preview.
    "viewer.word.loading": "正在转换 Word 文档…",
    "viewer.word.count": "{0} 字",
    "viewer.word.count.one": "1 字",
    "viewer.word.truncated": "文档较长，预览只显示前面一部分；完整内容请下载原文件。",
    "viewer.word.imagesOmitted": "有 {0} 张图片未显示（外链图片、图表或不支持的图片格式）。",
    "viewer.word.unsupported": "这个文件不是可以预览的 Word .docx 文档（旧版 .doc、加密文档或其他格式）。可以下载后用 Word 打开。",
    "viewer.word.tooLarge": "这个 Word 文档太大，无法在这里预览。可以下载后用 Word 打开。",
    "viewer.word.invalid": "这个 Word 文档已损坏或不是有效的 .docx 文件，无法预览。",
    "viewer.word.failed": "Word 预览读取失败。",
    "viewer.word.failedStatus": "Word 预览读取失败（HTTP {0}）。",
  },
  en: {
    "viewer.word.loading": "Converting the Word document…",
    "viewer.word.count": "{0} words",
    "viewer.word.count.one": "1 word",
    "viewer.word.truncated": "The document is long; the preview shows its beginning. Download the file for the rest.",
    "viewer.word.imagesOmitted": "{0} images are not shown (linked pictures, charts or unsupported image formats).",
    "viewer.word.unsupported": "This file is not a Word .docx document that can be previewed (a legacy .doc, an encrypted document or another format). Download it to open it in Word.",
    "viewer.word.tooLarge": "This Word document is too large to preview here. Download it to open it in Word.",
    "viewer.word.invalid": "This Word document is damaged or is not a valid .docx file, so it cannot be previewed.",
    "viewer.word.failed": "The Word preview could not be read.",
    "viewer.word.failedStatus": "The Word preview could not be read (HTTP {0}).",
  },
};

export const viewerT = copyLookup(COPY);
