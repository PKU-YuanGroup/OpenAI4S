# frontend/src/features/autocomplete

[English](README.md)

F-12 作曲框（`@` / `#` / `/`）与右侧编辑器自动补全。关键词表来自 F-08 `features/md/highlight.ts` 的 `editorKeywords`——本车道不另留一份 EDKW。window 名字（`ac`、`edacTeardown`）由本模块赋值，不再留给 F-05 占位。

## 文件

| 文件 | 职责 |
| --- | --- |
| [`detect.ts`](detect.ts) | `acDetectFrom`（`@/#/`；紧跟中日文字后的 `/` 也会触发，并标记 `afterCjk`）与 `edacDetectFrom`（ASCII 标识符 ≥2）。 |
| [`detect.test.ts`](detect.test.ts) | 触发词解析：边界、空 query、词中、汉字/IME、紧跟中文的 `/`（`@`/`#` 与网址不算）。 |
| [`copy.ts`](copy.ts) | `acT`：`/` 技能选择器的计数行与「无匹配」行（本功能自带的中英文案）。 |
| [`autocomplete.css`](autocomplete.css) | G-49：`@` 选择器的分区标题和版本按键说明行。 G-50：变暗（无法运行）的技能行和「显示全部」行。 |
| [`catalog.ts`](catalog.ts) | `loadSkillsCatalog`：`/` 补全与 `send()` 的 `/skill` 指令共用的唯一技能目录加载器（命令面板也可改用它）。并发调用共享同一个请求；读取失败时 reject 且不缓存，下一次调用会重试。 |
| [`composer.test.ts`](composer.test.ts) | 文件列表乱序返回：以最新按键为准；替换起点取加载完成后光标处的 token；光标已离开 token 时关闭弹层。技能目录读取失败后 `/` 补全能恢复；共享目录不缓存失败，并发加载只发一次请求。`/` 选择器能显示多于 8 行并给出总数、无匹配时明确说明、能按中文关键词和说明找到技能、紧跟中文也能触发，并且不打扰「和/或」这样的正文。 G-41：`#` 选择器唯一的请求是其他项目的会话列表。 切换会话后：新会话的列表和那一页都还在途时，不出现上一个会话的任何文件；上一个会话打开的弹层会关闭，它迟到的那一页也不会让弹层重新出现。 |
| [`composer.ts`](composer.ts) | 现场 `ac` 控制器与 `#composer-ac` 弹出层，挂在输入卡片上沿之上（每次渲染测量 `bottom` 和高度），不会盖住正在输入的那一行。`@` 按文件名请求一页 artifact-index（limit 20，150 ms 防抖），项目、会话、查询或更新代际已过期的响应会被丢弃；弹层仍最多 8 项，按光标处的 token 确定替换起点，插入文本为 `name#version`。搜索在途（防抖或请求中）时，Enter、Tab 和发送按钮会等这一页落地，再补全按下时所在的那个 `@` token；页里带来同一文件的新版本时，高亮项按 artifact 身份保持不变；请求超过 8 秒仍未返回时显示失败提示。候选在 `.ac-list` 里滚动，提示行始终显示在列表下方。`/` 最多显示 60 个排好序的技能并给出总数，没有匹配时显示「无匹配」行（Escape 可关闭）；紧跟中文选中的技能会在前面补一个空格，让 `send()` 能识别。行带 `listbox`/`option` 角色，悬停可看完整说明。 现场 `ac` 控制器与 `#composer-ac` 弹出层。`@` 按文件名请求一页 artifact-index（limit 20，150 ms 防抖），项目、会话、查询或更新代际已过期的响应会被丢弃；弹层仍最多 8 项，按光标处的 token 确定替换起点，插入文本为 `@name`，所选版本钉在 `mentions.ts` 里。搜索在途（防抖或请求中）时，Enter、Tab 和发送按钮会等这一页落地，再补全按下时所在的那个 `@` token；页里带来同一文件的新版本时，高亮项按 artifact 身份保持不变；请求超过 8 秒仍未返回时显示失败提示。候选在 `.ac-list` 里滚动，提示行始终显示在列表下方。UP-5：项目绑定了文件夹时，其顶层最多 5 个匹配文件也进入 `@` 候选，插入 `@project:<路径>`（不是产物，因此不带版本）。 G-40：有候选项的选择器底部显示一行键位提示（`chrome/keys.ts`）。 G-41：`#` 条目来自 `sessions/picker.ts`，`acRender` 为每组加标题（`.ac-group`）。 `@` 列表分区绘制并带版本提示；`/` 列表先列 `/btw` 命令、最近使用和精选技能，本机用不了的技能置灰并收在“显示全部”之后（G-49、G-50）。 `@` 弹层里本会话的文件只取 store 中属于当前显示会话（及其视图代际）的产物列表；切换会话后、新会话的列表还没到时，store 里仍是上一个会话的列表，这些行不会出现。切换会话会关闭弹层、取消在途搜索，并丢弃上一会话迟到的那一页。 |
| [`mentions.test.ts`](mentions.test.ts) | token 边界（标点、中文、含空格与正则字符的文件名、文本形式）、删除和重选后保留哪些钉选、数量上限、清空/恢复、token 抹除，以及显示时去掉版本号。 |
| [`mentions.ts`](mentions.ts) | 一份草稿携带的 `@` 钉选（ART-16）：选中候选时输入框只写 `@name`，`{filename, version_id}` 留在这里，由 `send()` 以 `mentions` 字段发出。只有 `@name` 仍在文字里时钉选才算数（服务端用同一条规则）；同名文件被选的次数多于文中出现的次数时，保留最近的几次。`stripRefVersions` 把文本形式的 `@name#v-<id>` 显示为 `@name`。 |
| [`rank.test.ts`](rank.test.ts) | 排序、按身份去重、F-08 词表、无私有 EDKW；技能排序（`/lit` 时 literature-review 排第一，中文关键词和说明里的词能找到技能，空查询保留全部技能）。；文件候选的版本钉在文件名旁边，而不写进文件名。 |
| [`rank.ts`](rank.ts) | `@`/`#` 仍是过滤 + 上限 8；`/` 用 `rankSkillItems`：返回全部匹配，名称优先于词首、词首优先于说明，支持中文科研关键词以及连字符/空格/下划线写法，同分时按目录顺序且内置技能在合集成员之前；在输入框里（`byCollection`），3 个字符以上、作为某个技能合集 id 开头的查询也会列出该合集的成员，排在直接匹配之后。编辑器先关键词再缓冲区标识符。`@` 文件候选只插入文件名，版本放在 `mention` 里随行携带。 G-41：`AcItem` 可带 `group` 分组标题。 `AcItem` 还带有 `@` 选择器用的 `section`，以及 `/` 选择器用的 `dimmed` / `kind`（G-49、G-50）。 |
| [`sections.test.ts`](sections.test.ts) | G-49：行上的大小与产出会话、四个分区及其顺序，以及 ← → 切换行上固定的版本（最旧与最新处停住；文本只保留名称）。 |
| [`editor.ts`](editor.ts) | 每编辑器一个控制器、光标镜像、`execCommand('insertText')`。编辑器在挂载处自行绑定（`bindEditorAutocomplete`）；`watchEditAreas` 只绑定一次当时已有的，不再对整个文档做 MutationObserver。 |
| [`index.ts`](index.ts) | `installAutocomplete` 往 window 赋值；绑定作曲框与 `.edit-area`。 |
| [`install.test.ts`](install.test.ts) | `ac` 是现场对象；`edacTeardown` 通过 `isReady`；不会用 MutationObserver 监视整个文档来找编辑器文本框。 |
