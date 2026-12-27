# frontend/src/features/artifacts

[English](README.md)

F-17 artifacts + Files（M-03）。版本缓存、Files 搜索/过滤/分页/深链、渲染器注册表接 `window.OpenAI4SScientificRenderers`（空值防御保留）、十个科学渲染器胶水。不改 `stores/`，也不改 `compat/window-exports.ts` 标记区以上的内容。

## 文件

| 文件 | 职责 |
| --- | --- |
| [`api.ts`](api.ts) | 同源 `api()`、`ApiError`、`bytes`、`looksBinary` / `controlDense`、`el`/`icon`（`el` 与 islands 共用）、用 `isReady` 调 window。三个有界读取入口：严格 `fetchArtifactText(url, opts?)`（完整文件或拒绝）、严格 `readArtifactBytes(url, opts?)`（完整图片/PDF 字节或拒绝；预览使用 blob URL，绝不把产物 URL 直接交给元素；带 `timeoutRestarts` 时，时限从最后收到的字节算起，会话导出需要这样）、前缀 `readArtifactPrefix(url, {maxBytes, …})`（仅文本缩略图，尊重 UTF-8 边界）；F1 常量、`ArtifactReadError.kind`（`too_large`/`timeout`/`aborted`）、HTTP 状态抛 `ApiError`、按容器归属的预览 AbortController（`beginPreviewRead`/`abortPreviewReads`/`abortDetachedPreviews`；重绘或关闭只取消该视图自己的读取并释放 blob URL，另一个仍挂载的预览保留自己的），以及冻结显示上限常量（共享截取 `previewSlice` 在 `cache.ts`）。R1-UIB-12：`fetchArtifactIndexPage` 保留索引的 `total`（缺失或不是数量时为 null）。 |
| [`read-budget.test.ts`](read-budget.test.ts) | F1/F2 读取契约：恰好等于上限时严格模式返回完整文件、伪造/超额/缺失 Content-Length、跨 chunk 越限即 cancel reader、HTTP 状态抛 ApiError、超时（从开始算起，或从最后收到的字节算起）、外部中止、无 body 回退规则、前缀模式在 UTF-8 边界截断且不产生替换字符。 |
| [`api.test.ts`](api.test.ts) | `looksBinary`：单行序列仍是文本；base64 块、控制字符与转义转储仍判为二进制；只对前 1 MiB 做一次线性扫描。 |
| [`artifacts.css`](artifacts.css) | Files 工具条 / 过滤 / Load more / 过期 version 横幅；序列查看器每 60 个残基一行的编号排版（位置列不可选中）；高亮源码文件在页面底色上的词法颜色（亮色与暗色，M-62）。 |
| [`audio.ts`](audio.ts) | H-100：音频播放器。`.wav`/`.mp3`/`.ogg`/`.flac`/`.m4a` 等产物（服务端 `audio` renderer）用浏览器自带的 `<audio controls preload="metadata">` 打开，源是确切版本的同源字节 URL，工作台 CSP 本来就允许（`media-src` 回落到 `default-src 'self'`；不需要也不新增 `blob:`/`data:` 来源）；浏览器解不了码时只提示一次（`role="alert"`）并保留下载；关闭或替换视图时经该视图的读取信号停止加载。`AUDIO_EXT` 与兼容描述符共用。 |
| [`audio.css`](audio.css) | 音频播放器布局：整宽的原生控件，下方是下载与“无法播放”提示。 |
| [`audio.h100.test.ts`](audio.h100.test.ts) | H-100：`audio` 描述符在同源确切版本 URL（从不是 `blob:`）上画出一个原生播放器，带下载、没有“只能下载”卡；类型名已翻译；解码错误只提示一次；关闭视图会清空源；兼容描述符按文件名或 `audio/*` 类型选中播放器；`scientific_renderers.js` 里共用的描述符关口保留 `audio`。 |
| [`boot.test.ts`](boot.test.ts) | DOM 挂载顺序及初始路由先于深链的回归覆盖。 |
| [`boot.ts`](boot.ts) | `bootArtifacts` / `installArtifacts`。挂上 `parseTable` 与 `renderSheet`。 |
| [`cache.test.ts`](cache.test.ts) | 版本缓存、dock 原位 mutate、过期 `loadArtifacts`。 |
| [`cache.ts`](cache.ts) | `artifactCacheKey` / `syncArtifactVersion` / `artUrl`（精确 version 不走 latest）；`previewSlice(text, limit)` 是共享的 F3 显示截取（`{shown, truncated}`，不拆代理对），所有受限预览与旧表格兜底共用。 |
| [`catalog.test.ts`](catalog.test.ts) | UMD 空值防御、兼容渲染器 id、PDB CA 点。 |
| [`catalog.ts`](catalog.ts) | `scientificRenderers()` 空值防御、catalog 与 descriptor 拉取；目录失败不缓存为空成功，HTTP 200 但 `renderers` 不是数组同样算失败（空数组是真实目录并保持缓存）。`rendererCatalog.value` 保持 null、清在途 promise 并拒绝，由该目录算出的描述符一并失效；并发调用共享一次 `/renderers` 请求，成功目录保持缓存。兼容映射让 `.ipynb` 走 notebook 渲染器而不是通用文本路径。 |
| [`copy.ts`](copy.ts) | M-03 搜索/过滤/深链文案；区分核验未知与元数据未提供的数据集来源文案；provenance Environment 面板的无快照与包数量未知/不适用文案；读取失败/完整性状态文案；以及只读 Notebook 标签与省略提示（不改生成的 i18n 字典）。R1-UIB-7：`countKey` 在数量为 1 时选用单数文案（`<key>.1`，两个数量时为 `.1n` / `.n1` / `.11`；字典里文案的单数形式放在这里），`countText` 按页面语言给数字分组。R1-UIB-12：`files.count.loaded`（项目中还有未载入页时的数字说明）。 |
| [`copy.r1.test.ts`](copy.r1.test.ts) | R1-UIB-7，一张表：查看器中所有可能遇到 1 的数量句子（表格形状与隐藏的行/列、基因组特征与序列、无效记录、残基、保存的记录、Notebook 单元与输出、文本行数、筛选行数、Word 图片）在英文下用单数，复数不变，数字分组显示。 |
| [`deeplink.test.ts`](deeplink.test.ts) | 查询串解析；精确 version；禁止静默降级 latest。 |
| [`deeplink.ts`](deeplink.ts) | `?artifact=&version_id=` 解析/序列化/解析 version。空 versions → not-found。 |
| [`drafts.test.ts`](drafts.test.ts) | H-38：稿次编号；只有仍然存在的交付文件的当前版本才算“终稿”；只有一个版本时不显示；没有记录稿次的旧步骤显示为较早的一稿；显示为终稿的标记在列表出现更新的一稿后改写。 |
| [`drafts.ts`](drafts.ts) | H-38：根据会话文件列表的 `version_id`、`version_count`、`version_number` 判断步骤保存的版本是第几稿（`draftInfo`、`draftLabel`：“第 2 稿（共 3 稿）”/“终稿（第 3 稿，共 3 稿）”）；`draftBadge` 生成这一行，列表变化时由同一个监听器改写所有标记。过程文件和已删除的文件不算终稿。 |
| [`events.test.ts`](events.test.ts) | `artifact_created` 版本同步 + 现场插图；跳过 stub 的 `nbRender`。 |
| [`encoding-note.ts`](encoding-note.ts) | UP-4：查看器里“按 GB18030 编码显示（自动识别，非 UTF-8）”提示，经读取的 `onEncoding` 在视图仍挂载时追加；UTF-8 不提示。 |
| [`events.ts`](events.ts) | `artifact_created` 余下 32 行（app.js:5314-5346）。 |
| [`files-index.test.ts`](files-index.test.ts) | cursor 生命周期（filter/project 丢弃）、禁止数组 route 回退、首屏 ≤50。 |
| [`files-index.h23.test.ts`](files-index.h23.test.ts) | H-23：只有 `exists: false` 表示文件已删除；会话文件区不显示它，文件面板只在显示隐藏文件时列出它，且排在最后。 |
| [`files-index.h27.test.ts`](files-index.h27.test.ts) | H-27：文件面板的数字是列出的全部文件，过程文件也算在内，与“本会话的文件”一致；悬浮提示给出各部分。 |
| [`files-index.r1.test.ts`](files-index.r1.test.ts) | R1-UIB-4：英文界面的数量提示写作“1 file: 1 result”和“1 input”，不再是“1 files: 1 results”。R1-UIB-5：超过第一页 50 张卡片后，数字仍与“本会话的文件”一致，有无类型筛选都一样。R1-UIB-11：“最新在前”/“最早在前”按每个文件当前版本的保存时间排序，星标和已删除文件位置不变。R1-UIB-12：项目中的数字是索引的 `total`（“共 1,036 个文件；已载入 50 个”），全部载入后显示各部分，服务端未给总数时仍是已载入的数量。R1-UIB-22：“加载更多”的页不带 `total`，之后数字仍是第一页给的；刷新时取其第一页的新数字。 |
| [`files-index.h28.test.ts`](files-index.h28.test.ts) | H-28：PowerPoint 是报告，空文件归“其他”，列表按内容给出的 `kind` 优先于文件名，未知的值不采用。 |
| [`files-index.ts`](files-index.ts) | 只走 B-06 `GET .../artifact-index`。filter fingerprint 丢弃旧 cursor。ART-12：`artifactKind`（与服务端同一张类别表）、`kind`/`hidden` 过滤，以及 `sortArtifactsForFiles`（星标在前，再按最新/最早/名称；以前是随机 ID 顺序）。H-26：`sessionStripFiles` 给会话文件区排好结果的顺序（被引用的、图和报告、其余），并把过程文件单独列出。H-28：`artifactKind` 优先采用列表按内容给出的 `kind`，空文件归“其他”；PowerPoint 归报告。H-23：`isDeletedFile`（列表的 `exists: false`）；已删除的文件排在最后，不进 `visibleArtifacts`，文件面板只在显示隐藏文件时列出。H-27：`filesPanelCount` 给出文件面板的数字（列出的全部文件）和各部分的悬浮提示（结果、过程文件、输入）；英文界面下只有一个文件、结果或输入时用单数（R1-UIB-4）。R1-UIB-5：`filesPanelCountRows` 决定这个数字数的是什么：会话中是所有符合条件的文件，而不只是已显示的 50 张卡片；项目中是已载入的卡片。R1-UIB-11：最新/最早排序使用会话列表的 `version_created_at`（当前版本的保存时间），没有时用 `created_at`。R1-UIB-12：`filesPanelCounted` 是面板实际显示的数字：项目中尚未全部载入时，是索引给出的所有匹配文件的 `total`。 |
| [`files-view.ts`](files-view.ts) | Files 卡片及其排列：`artCard`、`paintCards`（先结果，再按组折叠 ART-4 的过程文件），以及 G-111 的 `paintSessionGroups`——项目范围下按列表顺序每个会话一个可折叠分组，组标题是会话名、文件数和最新文件的时间；读者的折叠选择在重绘后保留。G-112：`artRow` 是列表布局——每个文件一行（类型图标、名称、说明、类型和大小、时间），不读缩略图，保留卡片的 `.art` / `data-artifact-id` / `.a-name` 标识。卡片和行都可获得焦点，按 Enter 或空格打开。 |
| [`files-view.css`](files-view.css) | 会话分组的标题（展开三角、名称、数量和时间）与组内网格；列表布局的带边框行（手机宽度下隐藏时间列）与网格/列表切换；手机宽度下不横向溢出。 |
| [`files-view.test.ts`](files-view.test.ts) | 分组顺序与最新时间、每个会话一个默认展开且带名称和数量的分组、卡片不再逐张写“来自某会话”、过程文件按组折叠、折叠选择保留，以及 Files 面板只在项目范围下画分组。列表行（保留标识、不读缩略图、过程文件行折叠、项目范围下分组）、Enter/空格打开，以及存储被阻止时布局选择仍可用。 |
| [`fold.ts`](fold.ts) | R1-UIB-13：列表在“+N 更多”之前显示多少个文件（`FOLD_FIRST`，12），以及会话文件区每点一次再加多少张卡片（`FOLD_PAGE`，48）；`foldItems` 按原顺序保留前几个以及每个被回答引用的文件，且不会只折叠一个；`citedArtifactIds` 从会话文件列表读取 H-26 的 `cited`。会话文件区、Notebook 的文件标签、执行日志的“写出”一行和溯源视图都用它。 |
| [`fold.r1.test.ts`](fold.r1.test.ts) | R1-UIB-13：`foldItems` 表驱动用例；有 1,000 个结果的会话显示 12 个（星标和被引用的旧文件在前）和“+990 更多”，每点一次在它前面加 48 个，过程文件始终在它后面；被引用的结果超过 12 个时全部显示；13 个文件不折叠。 |
| [`genome-coords.ts`](genome-coords.ts) | H-98：区间查看器按文件自己的坐标显示。解析器为了绘图统一转成从 0 开始的半开区间；`genomeCoordinates(format)` 把 VCF/GFF/GTF 换回从 1 开始的闭区间（单个位置只显示一个数），BED/bedGraph 保持从 0 开始的半开区间，并用界面语言写出坐标系。轨道标题、特征列表和每个特征的悬停提示都经它显示，列表表头注明坐标系。 |
| [`genome-coords.css`](genome-coords.css) | 区间列表的表头行（H-98）。 |
| [`genome-coords.h98.test.ts`](genome-coords.h98.test.ts) | H-98，经真实解析器：VCF 的 POS 12345 和 GFF3 的 1000–9000 在列表、悬停提示和轨道标题里都按文件原样显示（不是 12,344 / 999）；BED 的 999–9000 保持从 0 开始；摘要与列表表头写出坐标系；格式到坐标系的映射。基因组浏览器的加载器换成测试自己的（`setIgvLoader`）：立即失败，列表作为回退显示，不请求真实的 igv.js。 |
| [`genome-browser.ts`](genome-browser.ts) | H-97：VCF/BED/GFF/GTF/bedGraph 用 igv.js 打开（按需作为独立分块载入），区间列表作为旁边的页签，igv 载入失败时退回到它。轨道数据就是受限预览读取已经拿到的文本，以 `File` 交给 igv；参考序列是由文件本身构造的染色体长度表（VCF `##contig` / GFF `##sequence-region` 的长度，否则取最远的区间）；关闭了 igv 自带的在线基因组列表和位点检索服务，因此不会发出任何外部请求。igv 会把弹窗和标签当作标记写入：轨道名经过转义，弹窗由 `trackclick` 重建为转义后的文本（igv 的标记按文本分三遍线性读完，结果与之前那串替换相同：换行读作空格，再去掉标签，再把它写的实体各解码一次），序列名里含标记字符的文件只显示列表。关闭视图会移除浏览器。R1-UIB-1：igv 的根元素用 `all: initial` 重置样式，因此在它的 shadow root 里、igv 自己的样式表之后再加一张样式表，让 igv 的文字和输入框保持浅色方案（深色主题下它们原本是白底白字）。R1-UIB-2：同一张样式表把 igv 的错误对话框放进 igv 自己的区域内，宽度不超过它，并位于 igv 弹窗之上（igv 原本把这个 400 px 宽的对话框固定在窗口正中，压在对话上）。R1-UIB-6：它让 igv 的工具栏可以换行，序列下拉菜单把工具栏撑宽时，缩放按钮仍留在停靠面板内。R1-UIB-16：工具栏左半部分（标志、序列下拉菜单、位点输入框、窗口大小）也能换行，位点输入框可以变窄，因此在 375 px 的手机上它的搜索按钮和窗口大小仍在 igv 的区域内。 |
| [`genome-browser.css`](genome-browser.css) | 基因组浏览器 / 区间列表页签、参考说明和 igv 的容器（保持浅色，与 igv 的绘制一致）。 |
| [`genome-browser.r1.test.ts`](genome-browser.r1.test.ts) | R1-UIB-1：igv 打开后，查看器的样式表排在 igv 自己的样式表之后，让 igv 的根元素保持浅色方案和深色文字。R1-UIB-2：它把 igv 的错误对话框放在 igv 自己的区域内，宽度不超过该区域，并位于 igv 弹窗之上。R1-UIB-6：igv 的工具栏可以换行，按钮靠右。R1-UIB-16：工具栏左半部分和位点那一行用与 igv 相同的选择器换行，位点输入框可以缩小，搜索按钮和窗口大小保持原尺寸。 |
| [`genome-browser.h97.test.ts`](genome-browser.h97.test.ts) | H-97，经真实解析器：各格式对应的 igv 轨道类型；文件声明的序列长度；由文件构造的参考与初始位点；含标记字符的序列名不会打开 igv；弹窗被转义，文件用实体拼出的标签仍是文本，`genome-browser.textof.json` 里的每个例子都读得与之前那串替换相同，一长串 `<` 也在线性时间内读完；查看器交给 igv 的是 `File`（文件文本与长度表），不加载基因组列表、不开检索服务、轨道名转义、挂上弹窗钩子，列表在另一个页签；关闭视图会移除浏览器；载入失败时带说明显示列表。 |
| [`genome-browser.textof.json`](genome-browser.textof.json) | H-97：一组类似 igv 的标记片段，每个都附上 `textOf()` 还是一串 `.replace` 调用时（42b4ea8eb 之前）给出的文本，从那段代码一次性采集，那段代码本身不再保留。其中包括 igv 的 `<br>` 前多出的 `<`、被标签拆开的实体和属性里的 `<br>`；H-97 测试把每个例子都经 `popupHtml` 读一遍。 |
| [`igv-entry.ts`](igv-entry.ts) | H-97：igv.js 的动态导入入口，把版本、npm integrity 和 MIT 许可文本带进构建产物里的 igv 分块。 |
| [`http-stub.ts`](http-stub.ts) | Vitest 用的 JSON `Response` 替身，带真实 body 流，使有界读取与浏览器一致。 |
| [`json-view.ts`](json-view.ts) | H-102：JSON 文件里 `rows` / `data` / `candidates` / `items`（或顶层数组）是一张表时，表格视图保留，并多一个“原始 JSON”页签，用可折叠的树显示整个文档。树在页签第一次打开时才构建；每个对象或数组在第一次展开时才构建子节点，每次 200 个，可“显示更多”；键和值只以文本插入。`isJsonArtifact` 与文本查看器判断 JSON 的条件相同，用来把该查看器标成“JSON”而不是“文本”。不是 JSON 文档的文本只显示表格。 |
| [`json-view.css`](json-view.css) | 表格 / 原始 JSON 页签，以及树的缩进和值的颜色（浅色与深色，H-102）。 |
| [`json-view.h102.test.ts`](json-view.h102.test.ts) | H-102：`data.json` 里 `experiment` 对象与 5×6 的 `rows` 表并存时，先显示表格，原始 JSON 页签里两个键都在，折叠的对象展开时才构建子节点；`.json` 的头部写 JSON，`.txt` 写文本；450 项的数组每次显示 200 项；表格的列按记录里写的顺序排列；键和值不会变成标记；JSON 内容类型下的分隔文本只显示表格。 |
| [`structure-depiction.ts`](structure-depiction.ts) | H-99：默认对 `.smi`（每行 SMILES 一个，最多 24 个）和 `.sdf`（每条记录一个）里的每个结构做只读绘制。绘制引擎是仓库内置的 Ketcher：在一个隐藏的同源框架里加载它自己的入口页（沿用它原有的安全策略，未改动），整页复用，一次画一个结构；每张 SVG 以视图持有的 blob URL 作为 `<img>` 显示，其中任何内容都不会执行。绘制结果取代 SD 文件原先对第一条记录的内置绘制，并把 SMILES 的说明改为"由每一行绘制"；画不出的结构在自己的格子里说明；Ketcher 无法载入时视图保持原样。这里没有编辑器：编辑仍由 `OPENAI4S_STAGE9_ARTIFACT_WORKBENCH` 控制。R1-UIB-17：超过 20 秒仍没画完的结构会让它的引擎退役（移除框架，结束仍在画它的 worker），下一个结构换用新引擎，因此慢结构后面的结构不再把自己的时间耗在排队上。R1-UIB-18：列表把 SMILES 截到 2000 个字符，绘制时用同一行的完整 SMILES，绝不用截断后的文本（那是另一个分子）。 |
| [`structure-depiction.css`](structure-depiction.css) | 结构网格、每个绘图的浅色卡片与说明文字，以及屏幕外的引擎框架（H-99）。 |
| [`structure-depiction.h99.test.ts`](structure-depiction.h99.test.ts) | H-99，经真实 SMILES 解析器：SD 记录按 `$$$$` 拆分并截止到 `M  END`；每行 SMILES、每条记录各一个输入（无名的行沿用列表里的名字），有上限；查看器把每行 SMILES 和每条 SD 记录画成带说明文字的 blob 图片，单个结构失败时说明，取代第一条记录的内置绘制，保留 SMILES 列表和受开关控制的编辑按钮；引擎无法载入时保留原来的视图。 |
| [`structure-depiction.r1.test.ts`](structure-depiction.r1.test.ts) | R1-UIB-17，引擎一次只画一个结构：两个永远画不完的结构各在 20 秒时失败后，苯和乙醇由新引擎画出，之后也不会再失败；引擎立即拒绝的结构不会让引擎退役，同一文件的其余结构和下一个文件照常使用它。R1-UIB-18：2001–2500 个字符的 SMILES 以各自的名字完整绘制，列表仍显示截断后的文本；列表与文本对不上时，绝不借用别的行的 SMILES。 |
| [`viewer-dom-stub.ts`](viewer-dom-stub.ts) | 轻量查看器的 Vitest 用的最小 DOM（不用 jsdom）：带 class、属性、文本、事件、`contains` 以及 `.class` / 标签选择器的元素；`stubDocument()` 供 `vi.stubGlobal("document", …)`，`stubRoot()` 返回一个算作挂在页面上的根节点。 |
| [`viewer-copy.ts`](viewer-copy.ts) | H-9x 这一轮新增查看器（Word 预览，H-104；基因组浏览器，H-97；结构绘制，H-99）的双语文案，与共用的 Files 文案表分开。 |
| [`word.ts`](word.ts) | H-104：Word 查看器。`.docx`（服务端 `word` renderer）先读取小摘要，把字数放进头部，再用空 sandbox（无脚本、无同源）的 iframe 显示服务端转换好的 HTML，读取的是冻结的版本；文档被截断或有图片未显示时会说明并保留下载；被拒绝时（旧版 `.doc`、损坏、过大）说明原因。 |
| [`word.css`](word.css) | Word 预览框（像 HTML 预览一样占满查看器）及其提示。 |
| [`word-summary.ts`](word-summary.ts) | H-104：Word 文件的判断、摘要路由及其结构，以及回答卡片的摘录读取：回答里的版本链接按 `links.ts` 的规则（头版本，否则同名的唯一一行）找到所属产物，并请求那个确切版本。与 `word.ts` 分开，消息列表不会加载查看器。 |
| [`word.h104.test.ts`](word.h104.test.ts) | H-104：`word` 描述符在冻结版本上用 `sandbox=""` 显示转换后的文档，并把字数放进头部；固定版本的页签请求该版本；截断和未显示的图片会说明；被拒绝时保留下载；类型名已翻译；共用的描述符关口保留 `word`；兼容描述符按文件名或类型选中它，`.doc` 不受影响；回答里的版本链接解析到正确的产物和版本。 |
| [`index.ts`](index.ts) | 对外 re-export。 |
| [`links.test.ts`](links.test.ts) | 普通点击会话内的制品链接会打开 Viewer；带修饰键的点击、其他会话的制品、精确版本链接与外部链接仍交给浏览器。 |
| [`links.ts`](links.ts) | 一个委托点击监听：渲染后的 Markdown（完成摘要的“产物”列表）里的制品链接在应用内 Viewer 打开，而不是跳到原始字节。 |
| [`locate.ts`](locate.ts) | G-110：查看器菜单的「在对话中定位」把对话滚动到生成当前版本的单元卡片（通过对话自己的 `cellCardOnScreen` 查找；生成它的单元先从 Notebook 记录的输出版本读取，否则读产物的版本列表），展开把它收起的步骤组并短暂高亮；没有单元写过的文件退回到链接它的回答，对话里从不出现的单元（手动 Notebook 单元）在 Notebook 中定位并高亮；其他会话的文件先打开那个会话。点击回答里的文件名也会定位生成它的步骤，只用页面已知的信息（不额外读取）。 R1-UIC-8：`revealInTranscript` 还会展开把节点折叠起来的已完成回合过程（“处理过程共 … 步”），方式是按下那个回合自己的标题行；并停止对话跟随末尾，免得展开的内容变高时视图又被拉回底部。 |
| [`locate.css`](locate.css) | 被定位节点的短暂描边（减少动态效果时为静态）。 |
| [`locate.test.ts`](locate.test.ts) | 生成者的选取（固定版本、最新版本、Notebook 绑定、无单元）、最近一条链接回答、展开隐藏的步骤组、退回到回答与「找不到」提示、先打开其他会话，以及点击回答里的链接定位且不额外读取。 |
| [`load.ts`](load.ts) | `loadArtifacts` / `loadProjectArtifacts` / `setFilesScope`。 |
| [`partial.ts`](partial.ts) | F3 `partial` 约定集中于此：`partialNotice`（持续可见的 `role="status"` 提示，`data-state="partial"`）、`downloadLink` 与 `previewDownload`（确切版本下载），由各渲染器、notebook、科学检索视图与旧版表格回退共用。 |
| [`preview.ts`](preview.ts) | 精确版本的 scoped grant 升级（按版本缓存 grant、改写说明文字），以及 grant 被拒后回退到惰性的 `/preview/<id-or-version>`。 |
| [`preview.test.ts`](preview.test.ts) | 生产渲染器 grant 生命周期、grant 复用与过期、源与路径拒绝、精确版本回退、非回环源保持惰性及已移除 iframe 回归测试。 |
| [`repro-panel.ts`](repro-panel.ts) | G-108：溯源 → 代码里的「独立运行的复现脚本」卡片，位于生成该版本的单元原始代码之上（原始代码带「实际运行的代码」标签）。读取 `GET /artifacts/{id}/reproduction?version=`（不调用模型）以得知会用到的单元和该确切版本已缓存的脚本；只有点击「生成脚本」才发出那一次计量的 `POST`（运行期间显示已有的 `prov.code.generating` 文案）。脚本标明为模型生成——模型、单元、时间、「使用前请核对」——并提供复制、下载和重新生成。用错单元的脚本（`script_outdated`，1.0.4 及更早版本生成）会保留，注明正确的单元，「重新生成」成为主按钮。没有模型、没有 Python/R 单元或分支记录已损坏时，按钮禁用并说明原因。读取失败提供重试，生成失败说明原因。状态按确切版本在重绘之间保留。R1-UIB-21：原始代码的标题把后台任务的脚本标为该任务的脚本；子智能体写出的文件则说明所示单元只是委派了这项工作（依据与“来源”卡片相同的血缘读取）；普通单元的标题不变。 |
| [`repro-panel.css`](repro-panel.css) | 复现卡片、标记、说明、操作按钮，以及原始代码的标签。 |
| [`repro-panel.r1.test.ts`](repro-panel.r1.test.ts) | R1-UIB-21：代码页标题的中英文：后台任务的脚本、子智能体所写文件的委派单元，以及普通单元或属于其他文件的血缘读取时保持不变。 |
| [`repro-panel.test.ts`](repro-panel.test.ts) | 卡片位于带标签的原始代码之上、点击前只读取不调用模型、生成中的状态、带复制/下载/重新生成的已标注脚本、用错单元的脚本在重新生成之前的提示、无模型时禁用、分支记录损坏时说明原因并仍显示已存脚本、模型错误说明、读取失败后重试，以及返回内容校验。 |
| [`review-tab.ts`](review-tab.ts) | G-109：溯源的「审阅」页签（`checks`，在「来源」之后）。读取当前显示的确切版本的 `GET /artifacts/{id}/review?version=` 并重新校验类型（格式不对视为读取失败并提供重试），逐条画出看过这个版本的审阅——类型、结论、时间、G-103 的处理结果——先列提到此文件的发现（严重程度、标题、说明、证据、结果和备注），同一次审阅的其他发现折叠；对较早版本的审阅各一行。审阅文字一律以纯文本显示。页签已切走时迟到的结果会被丢弃。 |
| [`review-tab.css`](review-tab.css) | 审阅页签的卡片、发现行、严重程度和结果的颜色；并让溯源的六个页签在手机宽度下换行。 |
| [`review-tab.test.ts`](review-tab.test.ts) | 先列提到此文件的发现及其结果和备注、其余折叠、无审阅时的提示与较早版本的行、按确切版本读取且失败后可重试、丢弃迟到的结果，以及拒绝格式不对的结果。 |
| [`science-results.ts`](science-results.ts) | `readScienceSearchEnvelope(text)`：顶层键集合封闭（`query`/`endpoint`/`request_url`/`retrieved_at`/`source_checksum`/`response_sha256`/`accessions`/`result`），`result.results` 必须是对象数组且 `id`/`title`/`url`/`type`/`attributes` 类型受检，并要求检索身份标记，因此任意带 `result` 的无关 JSON 返回 null 并保持通用路径。视图含“检索记录”（默认）与“原始 JSON”两个标签页：每页 50 最多 500 条、显示“本文件保存 N 条记录”，其下显示来源对结果的提示（`result.note`，例如有几篇论文缺少详情；经脱敏的纯文本，只取前 500 字符，超出时说明全文见“原始 JSON”）、`next_cursor` 只提示“还有后续页未包含在此文件中”（绝不称数据库总量）、可展开最多 8 个标量属性且一律 textContent、标题/标识/类型/属性与链接显示文本都经 publicText 脱敏、仅 http(s) 链接渲染为 `<a target="_blank" rel="noopener noreferrer">` 且显示文本经 publicText 脱敏，原始 JSON 页保留原文显示/展开/下载并绑定 A3 冻结的确切版本；同时保留 `scienceSourceStatus` 供版本历史来源面板使用，读取当前 `alias_conflicts` 键（并兼容旧的 `source_conflicts` 拼写），冲突同样会被点名。 |
| [`science-results.test.ts`](science-results.test.ts) | envelope 拒绝（坏 JSON、缺身份标记、字段类型错误、`result.results` 非数组/非对象、任何多余顶层键）、规范/旧键、来源提示（纯文本、脱敏、截到 500 字符、旧文件没有）、next_cursor、外链协议/凭据脱敏与显示脱敏、标题/属性纯文本与 8 标量上限、空结果、50/500 分页与超限下载、原始 JSON 页（共享与回退）、版本隔离与零网络读取。 |
| [`markdown-assets.ts`](markdown-assets.ts) | ART-2 Markdown 产物里的相对图片：`siblingPath` 以报告所在目录解析 `src`（解码、去掉查询串/片段、不能越出工作区），`findSibling` 先找完全相同的相对文件名，否则找同会话里唯一的同名文件，`resolveRelativeImages` 经 `readArtifactBytes` 读取为视图自有的 blob URL；找不到时显示“图片未找到”提示。 |
| [`markdown-assets.test.ts`](markdown-assets.test.ts) | 路径解析（目录、`..`、解码、拒绝越出根目录）与同伴文件选择（精确匹配、唯一同名、歧义、其它会话、报告自身）。 |
| [`notebook.ts`](notebook.ts) | 只读 nbformat-4 `.ipynb` 预览（F5–F7）：严格 envelope/字段类型校验（cells 数组、Cell 与输出字段类型）；最多 200 个 Cell、每批 50 个（“显示更多”）、每 Cell 20 输出、单文本块 65536 码元（`previewSlice`）；代码 Cell 用 `mdCodeBlock`（复制按钮即 `copy` 能力），Markdown 用 `renderMd(..., {resources:"none"})`，Raw 纯文本；PNG 在创建图像前逐项校验（Base64 估算→签名/IHDR/正尺寸→单张 2 MiB、累计 1600 万像素），最多 2 张并发解码；其他 MIME 只显示不支持提示；导出的 `[OpenAI4S artifacts]` 行保持纯文本；读取使用渲染根的 `previewReadSignal`，PNG URL 经 `previewObjectUrl` 登记，因此各关闭路径调用的 `abortPreviewReads` 即可中止读取、revoke 这些 URL 并清空其容器；侧栏与全屏相互独立。零执行、零 Host、零其他源请求。 |
| [`notebook.test.ts`](notebook.test.ts) | envelope/类型拒绝（坏 JSON、nbformat 3、错误字段类型、未知 cell/output 枚举）、Cell/输出/文本上限与分批“显示更多”、string 与 string-array 字段、代码复制块、Markdown 禁资源（data 与外链图片）、文本/错误输出、不支持富 MIME、PNG 校验与字节/像素上限及两并发解码队列、损坏文件原文、分类读取失败与重试、关闭中止/释放/清空。 |
| [`renderers.ts`](renderers.ts) | 兼容模式的信息行带“重试”，就地重新请求目录与描述符（无需整页刷新；仍失败则再次降级）。十一个科学胶水 + 用 `isReady` 接 image/pdf/html/3Dmol/notebook 孤岛。PDF iframe 不带 `sandbox` 属性（Chromium 不在沙箱 frame 里运行 PDF 查看器），只加载经有界读取、类型为 `application/pdf` 的 blob，由外壳 CSP 的 `frame-src blob:` 放行（ART-1）。图片与 PDF 经 `readArtifactBytes` 读取（blob URL 归该视图所有）。标注视图在读取被拒绝时显示同样的分类失败卡。打开预览时也会拆掉仍在读取的分子结构。有界可取消读取；冻结显示上限统一经 `previewSlice` 截取；`partial` 预览带持续可见的 `role="status"` 提示（说明只显示了前 N 个字符）与确切版本下载（Markdown 经懒加载 KaTeX 排版公式，并把相对图片解析为同会话产物，ART-2；在 `.md` 正文上下各一条提示；原始文本保留“展开完整原文”）；读取失败是第三态，显示分类失败卡。版本冻结（F4）：descriptor 入口一次性计算 `target = artifactMetadataTarget(a)` 与 `url = artUrl(target)`，所有渲染器与下载只用这两个值；没有版本标识的行显示“最新版本（无固定版本标识）”。信息行用界面语言写出查看器类型（`rendererLabel`），并显示「最新版本」或「固定版本」，版本 ID 与渲染器匹配方式只放在悬停提示里，不再作为副标题（ART-15）。序列查看器（SCI-27）用界面语言写出类型（蛋白质 / DNA / RNA），残基每 60 个一行、行首是该行第一个残基的位置（从 1 起）；残基只以文本节点插入。扩展名为聊天高亮器认识的源码文件（`.py`、`.R`、`.jl`、`.sh`、`.sql`、`.yaml` 等）会高亮显示（`codeLanguage`，M-62），其他文本仍为纯文本。 |
| [`renderers.test.ts`](renderers.test.ts) | 文本渲染器：每次渲染只读一次（无下载/文本循环）；序列按源码显示；JSON 只按控制字符判定二进制；body 已被替换时晚到的描述符不再执行渲染胶水。 侧栏与全屏的读取和 Notebook 图片会话彼此独立；关闭后的迟到描述符不能重启读取。FASTA 经真实解析器渲染出记录摘要、每条长度和每 60 个残基一行的编号（SCI-27）。R 脚本高亮后文本逐字节不变，文件里自带的标记会被转义（M-62）。 |
| [`session-strip.h26.test.ts`](session-strip.h26.test.ts) | H-26 / H-27：会话文件区先列被引用的文件，再列图和报告，然后是其余文件；所有结果都显示，只有过程文件折叠在“过程文件 · N”后面；标题里的数目把结果和过程文件一起算。 |
| [`sheet.test.ts`](sheet.test.ts) | `sheetShape` 键并集；5000×100 上限，列从文件最左边数起；ART-3 表头排序（数值序、空值置后、回到文件原序、键盘）、`列名:值` 与任意列筛选及匹配计数、显示全部列开关及其提示。 |
| [`sheet.ts`](sheet.ts) | `renderSheet` / `sheetShape`（app.js:8771-8802）。按行自带的列名绘制（`../csv/csv.ts` 的 `TableRows`），没有时取各行键的并集。ART-3：默认（未开工作台）表格点击表头排序（升序、降序、文件原序），按子串或 `列名:值` 筛选，超过 100 列时可按需显示全部列，绘制行数按同样的 50 万单元格预算截断；全部在前端对已读取的行完成。R1-UIB-10：`sheetCellText` 把嵌套的单元格值写成紧凑 JSON，写到 `SHEET_CELL_DEPTH`（6）层，之后是“…”和“（嵌套 N 层）”；深度的计算不递归，所以 5000 层深的数组能显示，不再栈溢出（“读取失败”），对象也不再显示为“[object Object]”。 |
| [`sheet.r1.test.ts`](sheet.r1.test.ts) | R1-UIB-10：5000 层深的数组和 5000 层深的对象单元格经 JSON 查看器渲染，截断并注明深度；对该列排序和筛选不抛错；20 万层深的值不递归地写出；标量照旧，浅层结构写成紧凑 JSON。 |
| [`source-lines.ts`](source-lines.ts) | H-101：文本与代码查看器的行号和“跳到行”。行号是源码 `<pre>` 旁边一个 `aria-hidden`、不可选中的栏，不在 `<pre>` 里面，所以复制源码只复制文件内容。跳到行只接受 1 到 N，行不存在时会说明，否则标出该行并滚动到它。带行号的源码不自动换行，长行横向滚动。 |
| [`source-lines.css`](source-lines.css) | 跳到行工具栏、带行号的框、行号栏（`user-select: none`）和行标记（H-101）。 |
| [`source-lines.h101.test.ts`](source-lines.h101.test.ts) | H-101：600 行的日志和高亮的脚本在单独的行号栏里编号，`<pre>` 文本保持为文件原文；跳到行标出正确的行，对 4 行文本的第 9 行给出提示并拒绝，回车键可用；加载完整文本后重新编号；行数计算；行号栏的 `user-select: none`。 |
| [`state.ts`](state.ts) | 车道局部 M-03 signal。不上升进 `stores/`。G-112：`filesView`（网格或列表），浏览器允许时保存在 `localStorage`，每次访问都有保护。R1-UIB-12：`filesIndexTotal`，项目索引的 `total`。 |
| [`table-preview.ts`](table-preview.ts) | ART-11：浏览器不整份读取的表格——超过 8 MiB 读取预算的 CSV、`.xlsx` 工作簿（工作表标签）或 gzip 文件——经 `GET /artifacts/{id}/preview-table` 读取确切版本的前若干行。用 `renderSheet` 绘制，其提示改为整份文件的规模（“共 900,000 行 × 6 列，仅显示前 100 行（文件 39.0 MB，……）”），保留确切版本下载，并逐一说明拒绝原因（`not_tabular`、`unsupported_format` 等），不提供无意义的重试。每个视图只发一个请求，随视图或更新的工作表请求取消，30 秒期限后结束。另含 gzip 磁贴与 gzip/工作簿判定。文案在它自己的表里。 |
| [`table-preview.test.ts`](table-preview.test.ts) | 路由路径与响应校验、行记录的键（重复表头、xlsx 行号）、文件规模句（精确、下限、gzip、超出预算）、拒绝文案、切换工作表时较慢的旧响应不会覆盖、500 后重试、期限、随视图取消、默认表格查看器在超预算和二进制字节时的移交，以及不读取任何字节的 gzip 磁贴。 |
| [`thumbs.ts`](thumbs.ts) | 由按版本、有上限的预览缓存生成磁贴缩略图、`parseMolPoints` / `molSvg`。全局 FIFO 前缀队列（最多 4 个在途、共享 15 秒期限），每个磁贴 DOM 元素登记为缓存键的消费者，`pruneThumbReads()` 只在全部消费者都离开文档时中止并释放图片 blob URL；同一版本缓存未命中时，仍有磁贴在显示则复用那份 blob，全部消费者离开后才释放；被截断的文本/分子磁贴标“部分预览”，被截断的数据磁贴只显示列名、不显示行数。行列数标签按界面语言显示（“241 行 · 11 列”），读不出形状的数据磁贴的“数据”标签也一样（R1-UIB-8），按非 UTF-8 解码的磁贴会标出编码（UP-4）。图片磁贴按 8 MiB 主预览上限整文件读取（前缀无法解码），绝不把产物 URL 赋给 `img.src`；超过 256 KiB 磁贴预算的位图先缩成 480 px 副本，磁贴只保留该副本。H-92：数据磁贴按回答卡片的推断给每列标类型；不论表格是否被截断，`tileTable` 都从同一次解析得出列名和类型，所以空列名保留自己的位置和类型。被截断的 JSON 只读其中完整的记录；一条都没有时不列列名。H-91：Markdown 磁贴用渲染器的无外部资源模式渲染开头几行（`markdownExcerpt`，图片换成替代文字），因此不加载任何图片，链接显示为文字加地址（R1-UIB-3）；HTML 磁贴显示页面标题和可见正文的开头（`htmlSummary`，从源码读取，去掉脚本、样式和 head；页面里的任何东西都不运行、不加载）。H-90：PDF 卡显示第一页：列表标了 `page_preview` 时读该版本的 PNG，否则用同一会话里与它同名的图片（`pdfSiblingImage`，与那张图自己的卡片是同一次读取），再否则显示图标，从不读取 PDF 本身。R1-UIB-19：Agent 已删除的图片（会话列表里 `exists: false`）绝不当作这张同名图片。 |
| [`tab-order.ts`](tab-order.ts) | G-113：右侧面板的文件标签页可在彼此之间重排——把一个拖到另一个上（拖动数据带专用类型，从桌面拖入的文件不会被当成标签页），或在获得焦点的标签页上按 Ctrl+Shift+← / →；焦点不在文本框时，在整个页面按这组键会移动当前的文件标签页（`bindTabReorderShortcut`，启动时只绑定一次）。固定标签页位置不变。文件标签页可获得焦点，按 Enter 或空格打开，带 `aria-keyshortcuts`，键盘移动后焦点留在原标签页上。 |
| [`tab-order.css`](tab-order.css) | 拖动中标签页的半透明效果，以及放在前面 / 后面的落点标记；H-95 固定版本标签上的小图标；R1-UIB-15 的浅色文件夹提示（`.t-dir`），比文件名先被截断。 |
| [`tab-order.test.ts`](tab-order.test.ts) | 移动一位（到头为止）、放在前 / 后、快捷键的确切按键、获得焦点时的键盘移动与 Enter、拖放标签页与忽略桌面文件，以及整页快捷键跳过文本框和固定标签页。 |
| [`text-encoding.ts`](text-encoding.ts) | UP-4 所有有界文本读取共用的解码：UTF-16 BOM 判定 UTF-16，合法 UTF-8 即 UTF-8（去 BOM），合法 GB18030 且读起来是中文文本才判为 GB18030，否则仍按 UTF-8 加替换字符；只读前缀时丢弃截断处的半个字符。与 `openai4s/server/text_decoding.py` 相同。 |
| [`text-encoding.test.ts`](text-encoding.test.ts) | UTF-8 及其 BOM 不变、识别 GBK、UTF-16 LE/BE BOM、二进制与 Windows-1252 不会被当成中文、面向用户的编码名称。 |
| [`thumbs.r1.test.ts`](thumbs.r1.test.ts) | R1-UIB-3：Markdown 卡不渲染任何图片和链接，即使是从摘录里去掉一张图片后拼出来的另一张；数学公式照常渲染。R1-UIB-8：读不出形状的数据卡（不是表格的 JSON 值、读取失败）按页面语言标注（“数据”）。R1-UIB-19：PDF 卡的同名图片绝不是会话列表标为已删除的图片，无论哪个列表的行排在前面；仍在的或状态未知的图片照常使用。 |
| [`thumbs.h91.test.ts`](thumbs.h91.test.ts) | H-91：Markdown 卡渲染开头几段（不含图片），HTML 卡显示页面标题和可见正文，绝不显示标记或脚本。R1-UIB-9：卡里的图片改为绝对地址的 Markdown 图片和一个原始 `<img>` 标签，“图片什么都不留下”（元素、转义后的标签、地址）的断言在去掉摘录的图片过滤后就会失败；相对地址的图片在任何模式下都不会渲染成图片。 |
| [`thumbs.h92.test.ts`](thumbs.h92.test.ts) | H-92：表格卡按回答卡片的推断给每列标类型（数值、日期、是/否、文本），前缀只看完整的行，数值列不再显示文本的“T”。大表格的卡片与小表格列出同样的列名和类型：索引列名为空、只有类型声明而文件名对不上、列名本身是数字时都一样；下面没有完整一行的列不标类型。大 JSON 表格的卡片也是这样，读不出完整记录时不列列名。 |
| [`thumbs.test.ts`](thumbs.test.ts) | 每个产物版本只读一次；错误页和失败的读取不缓存；LRU 上限。 |
| [`thumbs.h90.test.ts`](thumbs.h90.test.ts) | H-90：PDF 卡读取该版本的首页预览，或显示它旁边同名的图片；都没有时保留图标且不读取任何东西；同名图片必须路径完全相同且在同一会话。 |
| [`types.ts`](types.ts) | Artifact DTO、页大小 50/100、TEXT_EXT / MOL_EXT。R1-UIB-11：`version_created_at`（会话列表）。R1-UIB-12：`ArtifactIndexPage.total`。 |
| [`vector-twin.css`](vector-twin.css) | R1-UIB-20：查看器标题栏里 PDF 链接所在位置的“无 PDF：……”说明。 |
| [`vector-twin.r1.test.ts`](vector-twin.r1.test.ts) | R1-UIB-20：未保留 PDF 副本的图会说明这一点及原因，依据服务端的 `vector_twin_omitted`（`marks` 或 `points`、数量与上限），中英文均有：版本历史行显示整句，查看器标题栏在原链接位置显示一次简短标签、整句作为提示。未知原因或数字不合规时不显示；有副本的图仍显示链接。 |
| [`vector-twin.test.ts`](vector-twin.test.ts) | 只有带 PDF 副本的版本才显示 PDF 链接；下载的是该版本自己的副本，文件名取自图的文件名主干。 |
| [`vector-twin.ts`](vector-twin.ts) | G-101：自动捕获的图的 PDF 矢量副本（版本列表里的 `vector_twin`，由 `/artifacts/versions/{id}/vector` 提供）在版本历史行和查看器标题栏（异步读取、按版本缓存）里显示为“PDF”下载链接（功能内文案）。R1-UIB-20：因图过于密集而没有副本的版本（`vector_twin_omitted`）在这两处改为说明这一点及原因。 |
| [`ui.ts`](ui.ts) | Files 网格、dock 标签、`openViewer`、深链；`renderViewer` 交给 islands 的 Viewer。提供 `version_id` 时绝不静默 latest。卡片显示按人能读懂的类型而非 MIME，被隐藏的文件显示「已隐藏」与「在列表中显示」（`unhideArtifact`，ART-12）。Files 标签出现过一次后就保留在标签栏里，打开很多文件时当前标签会滚动到可见处（ART-15）。H-95：文件标签只写文件名，路径和版本类型放在悬浮提示里，固定版本或历史版本用小图标表示（`dockTabLabel`）。R1-UIB-12：文件面板的数字显示 `filesPanelCounted`。R1-UIB-13：会话文件区先显示前 12 个结果（所有星标和被引用的都在内）和“+N 更多”，每点一次就地再加 48 张卡片；过程文件和输入文件同样折叠。R1-UIB-15：同名文件打开的标签还会显示能把它们区分开的最短一段所在文件夹（`dockTabHints`），并告诉读屏软件；其他标签不变。 |
| [`ui.r1.test.ts`](ui.r1.test.ts) | R1-UIB-15：同名标签的文件夹提示（同级的运行目录、共享最近一层文件夹、根目录文件、三个同名、没有重名、同一文件两次、反斜杠路径），以及标签栏只在重名标签上显示它并带 `aria-label`。 |
| [`ui.h95.test.ts`](ui.h95.test.ts) | H-95：dock 标签只写文件名，路径放在悬浮提示里，固定版本用小图标表示，不再加“· 固定版本”后缀。 |
| [`ui.test.ts`](ui.test.ts) | 深链 apply / `openViewer` 精确 pin / stale 不打开 latest。 |
| [`editor.ts`](editor.ts) | 版本绑定草稿、有界 UTF-8 存储、校验读取与条件保存。UTF-8 BOM 不进入文本框，保存时放回文件最前（ART-13），在开头输入的字符不会跑到 BOM 前面。会话正忙而被拒绝的保存不会锁住草稿：可以继续修改，也可以再次保存。 |
| [`editor-view.ts`](editor-view.ts) | 编辑控件及冲突／未知结果的只读恢复。 |
| [`editor.test.ts`](editor.test.ts) | 加载、版本、保存、核对和草稿容量合同，以及会话正忙时被拒绝的保存。 |

- [`validation.ts`](validation.ts): 完整校验元数据导出必需版本与产物行，不静默丢弃畸形记录。
