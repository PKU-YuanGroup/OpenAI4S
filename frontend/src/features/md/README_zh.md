# frontend/src/features/md

[English](README.md)

Markdown + 高亮内核。先整体 `esc` 再标记替换；链接 scheme 白名单 `(https?:|mailto:|/|#)`；不用 marked / DOMPurify。`.tok-*` 类名不变。

## 文件

| 文件 | 职责 |
| --- | --- |
| [`index.ts`](index.ts) | 汇总导出，把契约名 `renderMd` 挂到 `window`，并在 `document` 上绑定代码块复制监听与脚注链接监听（H-105）；在 `document.documentElement` 上启动页面公式监视器（H-36）；引入 `md.css`。 |
| [`copy.ts`](copy.ts) | 代码块的复制按钮：一个委托的 `.cb-copy` 点击监听（app.js 原有，移植时丢了）。只有 `copyText` 确认写入才显示"已复制"；复制被拒时如实提示（功能内文案）并选中代码。 |
| [`copy.test.ts`](copy.test.ts) | 按钮文字与提示来自词典；点按钮任意位置都复制它所在的代码块，监听只绑定一次；"已复制"后复原；复制被拒时报告失败而不是打勾。 |
| [`esc.ts`](esc.ts) | `esc`（`&<>"`）和 `escQuote`（属性纪律）。 |
| [`esc.test.ts`](esc.test.ts) | 引号转义顺序；旧的 `&<>` 断言不破。 |
| [`footnotes.ts`](footnotes.ts) | H-105：`renderMd` 的 GFM 脚注。顶层的 `[^label]: 文本` 定义（代码围栏内的不算；缩进行或惰性续行并入）从正文移出，原位置留空行；有定义的 `[^label]` 变成带编号的 `<sup>` 链接（标签不区分大小写，按首次引用编号），没有定义的保持文字；被引用的脚注按顺序列在文末的 `<section class="md-footnotes">` 里，各带一个返回链接，未被引用的定义不显示。id 带每次渲染的序号，两条回答不会共用；无资源模式不产生链接。一个委托的点击监听把页面滚到脚注处，而不是跳转到 `#…`（片段跳转会触发 `popstate`，工作台会因此重新路由），只处理仍带 `href` 的链接。分区标签与返回链接的文案在功能内表里。 |
| [`highlight.ts`](highlight.ts) | mdHighlight 扫描器；`_OC_KW ∪ MD_KEYWORDS`；EDKW 从同表派生。Julia（`jl`）作为别名，使用 `#` 注释和默认关键字，供源码查看器使用（M-62）。 |
| [`highlight.test.ts`](highlight.test.ts) | `.tok-*` 类名、关键词并集、EDKW 派生。 |
| [`render.ts`](render.ts) | `renderMd` / `mdInline` / `mdCodeBlock`（复制按钮文字与提示走 `t()`）。F-21 把表格包进 `.md-table-wrap`。0.2.0 存下的单段 `/api/artifacts/<id>` 链接（契约 v1 网关一律 404）改写到 `/api/v1/artifacts/<id>`，其它 href 原样保留。引用块与列表嵌套到 32 层为止（更深的按平铺渲染），任何回答都不会让调用栈溢出；方括号内文字不含 `[`，因此一长串 `[` 是线性的。`resources: "none"` 是只供 Notebook 的模式（F7）：不产生图片节点（图片只输出转义后的 alt 文本），也不产生可跳转链接（链接输出纯文本 `文本 (url)`），嵌套的列表/引用/表格路径同样生效；`"default"`/省略时输出与此前逐字一致。自 H-36 起默认开启（对话、其预览与文件查看器共用一套配置；`math: false` 或无资源模式关闭；由 ART-2 引入）：`math` 在转义与强调处理前把 `$…$`、`$$…$$`、`\(…\)`、`\[…\]` 切成惰性 `.md-math` 元素（单个 `$` 按 Pandoc 规则判定，另加 R1-UIA-1：后面紧跟字母的 `$` 不能闭合，扫描遇到第一个不能闭合的 `$` 即停止，所以金额、`$HOME/$USER` 和 R 的 `df$col` 保持文字；`\$` 是字面美元符；未闭合的块不会吞掉后文）；`relativeImages: true` 把目标是相对路径（如 `growth.png`）的图片变成不带 `src` 的 `<img data-md-src>`，由查看器解析。GFM 任务项（`- [x]`、`- [ ]`）在所有界面都渲染成文本前面的 `disabled` 复选框（H-37）。GFM 脚注经 `footnotes.ts` 处理：有定义的 `[^label]` 变成带编号的上标链接，脚注列在文末（H-105）。 |
| [`math.ts`](math.ts) | ART-2 公式懒排版：`typesetMath(root)` 在文档第一次出现 `.md-math` 元素时，把 KaTeX 连同样式表与字体作为一个独立分块载入，再逐个以 `trust: false`、有界的 `maxExpand`/`maxSize` 与 `throwOnError: false` 渲染；加载失败或公式被拒时保留原始 TeX（`md-math-raw`）。H-36：`watchMath(root)` 是一个 `MutationObserver`，在下一个微任务里排版插入到 `root` 下任意位置的 `.md-math` 元素，所以任何把渲染后的 Markdown 放到页面上的界面都无需自己调用就能显示公式；出现公式之前不加载任何东西，并忽略 KaTeX 自己的输出。重叠的排版不会把同一公式渲染（或重试）两次。 |
| [`math.test.ts`](math.test.ts) | 无公式不加载；惰性选项与逐元素的行间/行内模式；加载失败、公式被拒、视图被替换时都保留源码。 |
| [`md.css`](md.css) | 对话与文件查看器共用的 Markdown 样式（由 `index.ts` 引入；基础 `.md` 排版仍在 `webui/style.css`）：KaTeX 载入前的 TeX 源码、行间公式块与 `.katex-display` 的溢出（H-36）；任务列表的只读复选框放在原来项目符号的位置（H-37）；脚注上标与文末的脚注区（H-105）。 |
| [`render.h37.test.ts`](render.h37.test.ts) | H-37：`- [x]` / `- [ ]` / `- [X]` 变成禁用的复选框（勾选或未勾选），标记本身消失，行内标记与嵌套子任务保留，有序、无序列表和仅限 notebook 的模式都一样；链接项、作为链接文字的 `[x]`、`[xy]` 以及列表外的 `[x]` 保持原样；任务文本照常转义。 |
| [`render.h105.test.ts`](render.h105.test.ts) | H-105：引用变成带编号的链接，指向文末列出的脚注，脚注再链接回来；按首次引用编号，重复引用沿用编号且 id 不重复；标签不区分大小写；没有定义的引用保持文字，未被引用的脚注不显示；代码围栏或代码片段里的定义按原文显示；定义前后的段落不会粘连，续行并入；脚注文本照常转义；两次渲染不共用 id；仅限 notebook 的模式不产生链接；没有脚注的文档输出不变；点击监听滚动并聚焦到脚注而不是跳转 `#…`，其他点击不受影响。 |
| [`render.h36.test.ts`](render.h36.test.ts) | H-36：不带任何选项的 `renderMd(text)`（流式输出、历史记录与回答卡片预览都这样调用）对行内、行间和表格单元格里的公式的切分与 Markdown 查看器的选项完全一致；正文里的金额（"$5 and $10"、区间、小数）保持文字；代码片段、代码围栏和 `\$` 原样保留，写在公式里的代码片段留在公式里；`math: false` 与无资源模式不开启。页面监视器对插入的子树用懒加载器只排版一次，忽略 KaTeX 自己的输出和已排版的公式，查看器自己的排版与之重叠时同一公式不会渲染两次，没有 `MutationObserver` 时什么也不做。 |
| [`render.r1.test.ts`](render.r1.test.ts) | R1-UIA-1：金额与 shell 变量同在一行（`$5 … $HOME/$USER`、`PATH=$HOME/bin:$PATH`）以及 R 的 `$` 取列（`df$pvalue and df$padj`）都保持文字，每个美元符号都在；行内公式紧挨标点、后接连字符、紧挨中文，或在同一行的金额之后，照常渲染。公式后面紧跟单位、元素符号或序数词（`$\mu$M`、`37$^\circ$C`、`H$_2$O`、`$i$th`）同样渲染；R 的取列和 `$a$b` 即使旁边有 `^` 也保持文字。 |
| [`render.test.ts`](render.test.ts) | `tests/browser_smoke.mjs` 的 5 个 XSS 样本；scheme 白名单；旧产物链接改写；表格容器；12000 层嵌套引用或列表不会栈溢出；60000 个 `[` 线性完成；不成对的 `[` 保持为文字；Notebook 专用 `resources:"none"` 模式在所有嵌套路径把图片变为转义 alt 文本、链接变为纯文本 `文本 (url)`，默认渲染不变。 |
