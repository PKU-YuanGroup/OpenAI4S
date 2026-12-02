import { copyLookup, type CopyTable } from "../../i18n/copy";

/**
 * Copy for the viewers added in the H-9x round (the Word preview, H-104;
 * the genome browser, H-97; the structure drawings, H-99).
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
    "viewer.word.imagesOmitted.1": "有 {0} 张图片未显示（外链图片、图表或不支持的图片格式）。",
    "viewer.word.unsupported": "这个文件不是可以预览的 Word .docx 文档（旧版 .doc、加密文档或其他格式）。可以下载后用 Word 打开。",
    "viewer.word.tooLarge": "这个 Word 文档太大，无法在这里预览。可以下载后用 Word 打开。",
    "viewer.word.invalid": "这个 Word 文档已损坏或不是有效的 .docx 文件，无法预览。",
    "viewer.word.failed": "Word 预览读取失败。",
    "viewer.word.failedStatus": "Word 预览读取失败（HTTP {0}）。",
    // H-97: the genome browser.
    "viewer.igv.tab.browser": "基因组浏览器",
    "viewer.igv.tab.intervals": "区间列表",
    "viewer.igv.loading": "正在加载基因组浏览器…",
    "viewer.igv.reference": "参考：文件自身的 {0} 条序列（长度取文件声明的值，否则到最远的区间为止）。没有加载参考基因组或基因注释。",
    "viewer.igv.reference.one": "参考：文件自身的 1 条序列（长度取文件声明的值，否则到最远的区间为止）。没有加载参考基因组或基因注释。",
    "viewer.igv.unavailable": "基因组浏览器无法在这里打开，下面显示区间列表。",
    // H-99: read-only structure drawings.
    "viewer.structure.drawing": "正在绘制结构…",
    "viewer.structure.more": "只绘制了前 {0} 个结构；其余见下方的原始内容。",
    "viewer.structure.failed": "无法绘制这个结构。",
    "viewer.structure.record": "记录 {0}",
    "viewer.structure.smilesDrawn": "上面的结构由每一行 SMILES 绘制（只读）。下面列出每一条 SMILES。",
  },
  en: {
    "viewer.word.loading": "Converting the Word document…",
    "viewer.word.count": "{0} words",
    "viewer.word.count.one": "1 word",
    "viewer.word.truncated": "The document is long; the preview shows its beginning. Download the file for the rest.",
    "viewer.word.imagesOmitted": "{0} images are not shown (linked pictures, charts or unsupported image formats).",
    "viewer.word.imagesOmitted.1": "{0} image is not shown (a linked picture, a chart or an unsupported image format).",
    "viewer.word.unsupported": "This file is not a Word .docx document that can be previewed (a legacy .doc, an encrypted document or another format). Download it to open it in Word.",
    "viewer.word.tooLarge": "This Word document is too large to preview here. Download it to open it in Word.",
    "viewer.word.invalid": "This Word document is damaged or is not a valid .docx file, so it cannot be previewed.",
    "viewer.word.failed": "The Word preview could not be read.",
    "viewer.word.failedStatus": "The Word preview could not be read (HTTP {0}).",
    "viewer.igv.tab.browser": "Genome browser",
    "viewer.igv.tab.intervals": "Intervals",
    "viewer.igv.loading": "Loading the genome browser…",
    "viewer.igv.reference": "Reference: the file's own {0} sequences (lengths as the file declares them, else up to the furthest interval). No reference genome or gene annotation is loaded.",
    "viewer.igv.reference.one": "Reference: the file's own sequence (its length as the file declares it, else up to the furthest interval). No reference genome or gene annotation is loaded.",
    "viewer.igv.unavailable": "The genome browser could not open here; the interval list is shown below.",
    "viewer.structure.drawing": "Drawing the structures…",
    "viewer.structure.more": "Only the first {0} structures are drawn; the rest are in the original content below.",
    "viewer.structure.failed": "This structure could not be drawn.",
    "viewer.structure.record": "Record {0}",
    "viewer.structure.smilesDrawn": "The structures above are drawn from each SMILES line (read-only). Each SMILES is listed below.",
  },
};

export const viewerT = copyLookup(COPY);
