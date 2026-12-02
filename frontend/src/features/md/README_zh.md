# frontend/src/features/md

[English](README.md)

Markdown + 高亮内核。先整体 `esc` 再标记替换；链接 scheme 白名单 `(https?:|mailto:|/|#)`；不用 marked / DOMPurify。`.tok-*` 类名不变。

## 文件

| 文件 | 职责 |
| --- | --- |
| [`index.ts`](index.ts) | 汇总导出，把契约名 `renderMd` 挂到 `window`，并在 `document` 上绑定代码块复制监听。 |
| [`copy.ts`](copy.ts) | 代码块的复制按钮：一个委托的 `.cb-copy` 点击监听（app.js 原有，移植时丢了）。只有 `copyText` 确认写入才显示"已复制"；复制被拒时如实提示（功能内文案）并选中代码。 |
| [`copy.test.ts`](copy.test.ts) | 按钮文字与提示来自词典；点按钮任意位置都复制它所在的代码块，监听只绑定一次；"已复制"后复原；复制被拒时报告失败而不是打勾。 |
| [`esc.ts`](esc.ts) | `esc`（`&<>"`）和 `escQuote`（属性纪律）。 |
| [`esc.test.ts`](esc.test.ts) | 引号转义顺序；旧的 `&<>` 断言不破。 |
| [`highlight.ts`](highlight.ts) | mdHighlight 扫描器；`_OC_KW ∪ MD_KEYWORDS`；EDKW 从同表派生。Julia（`jl`）作为别名，使用 `#` 注释和默认关键字，供源码查看器使用（M-62）。 |
| [`highlight.test.ts`](highlight.test.ts) | `.tok-*` 类名、关键词并集、EDKW 派生。 |
| [`render.ts`](render.ts) | `renderMd` / `mdInline` / `mdCodeBlock`（复制按钮文字与提示走 `t()`）。F-21 把表格包进 `.md-table-wrap`。0.2.0 存下的单段 `/api/artifacts/<id>` 链接（契约 v1 网关一律 404）改写到 `/api/v1/artifacts/<id>`，其它 href 原样保留。引用块与列表嵌套到 32 层为止（更深的按平铺渲染），任何回答都不会让调用栈溢出；方括号内文字不含 `[`，因此一长串 `[` 是线性的。`resources: "none"` 是只供 Notebook 的模式（F7）：不产生图片节点（图片只输出转义后的 alt 文本），也不产生可跳转链接（链接输出纯文本 `文本 (url)`），嵌套的列表/引用/表格路径同样生效；`"default"`/省略时输出与此前逐字一致。仅 Markdown 产物开启（ART-2）：`math: true` 在转义与强调处理前把 `$…$`、`$$…$$`、`\(…\)`、`\[…\]` 切成惰性 `.md-math` 元素（单个 `$` 按 Pandoc 规则判定，金额保持文字；`\$` 是字面美元符；未闭合的块不会吞掉后文）；`relativeImages: true` 把目标是相对路径（如 `growth.png`）的图片变成不带 `src` 的 `<img data-md-src>`，由查看器解析。GFM 任务项（`- [x]`、`- [ ]`）在所有界面都渲染成文本前面的 `disabled` 复选框（H-37）。 |
| [`math.ts`](math.ts) | ART-2 公式懒排版：`typesetMath(root)` 在文档第一次出现 `.md-math` 元素时，把 KaTeX 连同样式表与字体作为一个独立分块载入，再逐个以 `trust: false`、有界的 `maxExpand`/`maxSize` 与 `throwOnError: false` 渲染；加载失败或公式被拒时保留原始 TeX（`md-math-raw`）。 |
| [`math.test.ts`](math.test.ts) | 无公式不加载；惰性选项与逐元素的行间/行内模式；加载失败、公式被拒、视图被替换时都保留源码。 |
| [`md.css`](md.css) | 对话与文件查看器共用的 Markdown 样式（由 `index.ts` 引入；基础 `.md` 排版仍在 `webui/style.css`）：任务列表的只读复选框放在原来项目符号的位置（H-37）。 |
| [`render.h37.test.ts`](render.h37.test.ts) | H-37：`- [x]` / `- [ ]` / `- [X]` 变成禁用的复选框（勾选或未勾选），标记本身消失，行内标记与嵌套子任务保留，有序、无序列表和仅限 notebook 的模式都一样；链接项、作为链接文字的 `[x]`、`[xy]` 以及列表外的 `[x]` 保持原样；任务文本照常转义。 |
| [`render.test.ts`](render.test.ts) | `tests/browser_smoke.mjs` 的 5 个 XSS 样本；scheme 白名单；旧产物链接改写；表格容器；12000 层嵌套引用或列表不会栈溢出；60000 个 `[` 线性完成；不成对的 `[` 保持为文字；Notebook 专用 `resources:"none"` 模式在所有嵌套路径把图片变为转义 alt 文本、链接变为纯文本 `文本 (url)`，默认渲染不变。 |
