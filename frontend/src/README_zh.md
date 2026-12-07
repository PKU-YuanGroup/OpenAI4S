# frontend/src

[English](README.md)

下一版工作台的源码。F-03 挂载一个 Preact 空壳。后续 F 系列工作项在各自车道里加模块（`compat/`、`stores/`、`components/<area>/`、`features/<area>/`、`islands/`），对 `stores/` 只 import、不改本体。

## 文件

| 文件 | 职责 |
| --- | --- |
| [`app.test.ts`](app.test.ts) | 脚手架 Vitest：`@preact/signals` 能更新；语言变化时应用根节点会重绘。 |
| [`app.tsx`](app.tsx) | 工作台 `App`。F-13 挂载仪表盘/工作台 `Shell`；它读取 `languageRevision`，切换语言时整棵 Shell 树都会重绘。 |
| [`base-path.ts`](base-path.ts) | G-10：页面所在的基础路径，只从网关写入的 `<meta name="openai4s-base">` 读取一次（挂在根路径时没有这个 meta）。`withBase` / `stripBase` 和共用的 `API` 根是客户端构造 API、WebSocket、静态文件、Ketcher、预览和地址栏 URL 的唯一途径；未设置时都原样返回输入。 |
| [`base-path.test.ts`](base-path.test.ts) | G-10 辅助函数单元测试：根路径、`/bio`、末尾斜杠、多级前缀、被拒绝的 meta 值，绝对 URL / 协议相对 URL / 片段保持不变，`stripBase` 能还原 `withBase`。 |
| [`base-path.prefix.test.ts`](base-path.prefix.test.ts) | G-10 在 `/bio` 下经由真实模块验证：所有 API 根、WebSocket、绘制出的产物链接及其识别、Ketcher、预览、3Dmol、沙箱授权（检查不变）、地址栏链接、登录跳转和 `/health`。 |
| [`canonical-html-build.test.ts`](canonical-html-build.test.ts) | 使用真实 Vite 构建验证 LF/CRLF HTML 输入的字节一致性及内联脚本拒绝；关闭测试服务器时保留已有产物字节。 |
| [`lane-names.test.ts`](lane-names.test.ts) | 传给 `callLane` / `callWindow` / `hostFn` / `laneCall` / `runIsland` 的每个名字都必须在某处被赋值：这些查找遇到缺失的名字只会返回 undefined，结果就是一个点了没反应的控件。 |
| [`main.tsx`](main.tsx) | `preact.render` 挂到 `#app`。F-05 在这里 import `compat/window-exports`。F-06 import `features/ws`（`bootWs`）。F-20 import `features/chrome`（`bootChrome`）。后续工作项可以再加一行模块 import。 |
| [`main.tsx`](main.tsx) | `preact.render` 挂到 `#app`。F-05 在这里 import `compat/window-exports`。F-06 import `features/ws`（`bootWs`）。F-19 import `features/customize`（`bootCustomize`）。后续工作项可以再加一行模块 import。 |
| [`main.tsx`](main.tsx) | `preact.render` 挂到 `#app`。F-05 在这里 import `compat/window-exports`。F-06 import `features/ws`（`bootWs`）。F-17 import `features/artifacts`（`bootArtifacts`）。后续工作项可以再加一行模块 import。 |
| [`main.tsx`](main.tsx) | `preact.render` 挂到 `#app`。F-05 在这里 import `compat/window-exports`。F-06 import `features/ws`（`bootWs`）。F-14 import `features/notebook`（`installNotebook`）。 |
| [`main.tsx`](main.tsx) | `preact.render` 挂到 `#app`。F-05 在这里 import `compat/window-exports`。F-06 import `features/ws`（`bootWs`）。F-13 import `features/sessions`。后续工作项可以再加一行模块 import。 |
| [`main.tsx`](main.tsx) | `preact.render` 挂到 `#app`。F-05 在这里 import `compat/window-exports`。F-06 import `features/ws`（`bootWs`）。F-10 import `features/messages`。 |
| [`main.tsx`](main.tsx) | `preact.render` 挂到 `#app`。F-05 在这里 import `compat/window-exports`。F-06 import `features/ws`（`bootWs`）。F-11 import `features/send`，并在 `render` 之后、`bootChrome()` 旁边调用 `bindComposer()`。 |
| [`vite-env.d.ts`](vite-env.d.ts) | Vite 客户端类型（`import.meta.env`）。 |

## 子目录

| 目录 | 职责 |
| --- | --- |
| [`compat/`](compat/) | F-05 的 window 导出层和 `window.S` Proxy。后续车道只允许在标记区 append。 |
| [`components/`](components/) | 视图组件。F-19 加入 `customize/`（九个 tab + vendor 卡）。 |
| [`components/`](components/) | 按车道划分的 Preact 视图。F-17 加入 `artifacts/`（Files dock）。 |
| [`components/`](components/) | 按车道划分的 Preact 视图。F-13 加入 `dashboard/`。 |
| [`features/`](features/) | 按车道划分的功能。F-09 加入 `theme/`。 |
| [`features/`](features/) | F 系列领域内核。F-08 放下 markdown / 高亮 / CSV / 流截断 / 涂抹这些纯函数模块。 |
| [`i18n/`](i18n/) | F-07：抽取的 zh/en 字典、`t()` / `tOptional` 运行时、计划模式 payload 辅助函数。 |
| [`stores/`](stores/) | F-05 的 signal 模块。后续车道只 import 这些文件，不改本体。 |
| [`components/`](components/) | 视图容器。Action Timeline 不在这里：它是 `features/timeline/` 里的命令式孤岛。 |
| [`islands/`](islands/) | F-18 命令式孤岛：3Dmol 懒注入、图片标注器、Ketcher、PDF/html-preview sandbox。 |
| [`properties/`](properties/) | 属性测试（fast-check）：在生成的输入上陈述规则，泛化已修复的 bug；种子固定，门禁每次运行结论相同。 |
