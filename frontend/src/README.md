# frontend/src

[中文说明](README_zh.md)

Source for the next workbench. F-03 mounts a Preact empty shell. Later F-series items add modules in their own lanes (`compat/`, `stores/`, `components/<area>/`, `features/<area>/`, `islands/`) and only import `stores/` rather than editing it.

## Files

| File | Responsibility |
| --- | --- |
| [`app.test.ts`](app.test.ts) | Scaffold Vitest: `@preact/signals` updates; the app root repaints when the language changes. |
| [`app.tsx`](app.tsx) | Workbench `App`. F-13 mounts the dashboard/workspace `Shell`; it reads `languageRevision`, so a language switch repaints the whole Shell tree. |
| [`base-path.ts`](base-path.ts) | G-10: the base path the page is served under, read once from the gateway's `<meta name="openai4s-base">` (absent at the root). `withBase` / `stripBase` and the shared `API` root are the only way the client builds an API, WebSocket, static, Ketcher, preview or address-bar URL; unset, every one returns its input. |
| [`base-path.test.ts`](base-path.test.ts) | G-10 helper units: root, `/bio`, trailing slash, nested prefix, refused metas, absolute / protocol-relative / fragment URLs untouched, `stripBase` undoing `withBase`. |
| [`base-path.prefix.test.ts`](base-path.prefix.test.ts) | G-10 through the real modules under `/bio`: every API root, the WebSocket, drawn artifact links and their recognisers, Ketcher, preview, 3Dmol, the sandbox grant (checks unchanged), address-bar links, the login redirect and `/health`. |
| [`canonical-html-build.test.ts`](canonical-html-build.test.ts) | Real Vite builds keep LF/CRLF HTML inputs byte-identical and still reject inline scripts; closing a test server preserves existing output bytes. |
| [`lane-names.test.ts`](lane-names.test.ts) | Every name passed to `callLane` / `callWindow` / `hostFn` / `laneCall` / `runIsland` is assigned somewhere: those lookups return undefined for a missing name, which ships as a control that silently does nothing. |
| [`main.tsx`](main.tsx) | `preact.render` onto `#app`. F-05 imports `compat/window-exports`. F-06 imports `features/ws` (`bootWs`). F-20 imports `features/chrome` (`bootChrome`). Later items may add one module import here. |
| [`main.tsx`](main.tsx) | `preact.render` onto `#app`. F-05 imports `compat/window-exports`. F-06 imports `features/ws` (`bootWs`). F-19 imports `features/customize` (`bootCustomize`). Later items may add one module import here. |
| [`main.tsx`](main.tsx) | `preact.render` onto `#app`. F-05 imports `compat/window-exports`. F-06 imports `features/ws` (`bootWs`). F-17 imports `features/artifacts` (`bootArtifacts`). Later items may add one module import here. |
| [`main.tsx`](main.tsx) | `preact.render` onto `#app`. F-05 imports `compat/window-exports`. F-06 imports `features/ws` (`bootWs`). F-14 imports `features/notebook` (`installNotebook`). |
| [`main.tsx`](main.tsx) | `preact.render` onto `#app`. F-05 imports `compat/window-exports`. F-06 imports `features/ws` (`bootWs`). F-13 imports `features/sessions`. Later items may add one module import here. |
| [`main.tsx`](main.tsx) | `preact.render` onto `#app`. F-05 imports `compat/window-exports`. F-06 imports `features/ws` (`bootWs`). F-10 imports `features/messages`. |
| [`main.tsx`](main.tsx) | `preact.render` onto `#app`. F-05 imports `compat/window-exports`. F-06 imports `features/ws` (`bootWs`). F-11 imports `features/send` and calls `bindComposer()` after `render`, beside `bootChrome()`. |
| [`vite-env.d.ts`](vite-env.d.ts) | Vite client types (`import.meta.env`). |

## Subdirectories

| Directory | Responsibility |
| --- | --- |
| [`compat/`](compat/) | F-05 window export layer and `window.S` Proxy. Later lanes only append in the marker region. |
| [`components/`](components/) | View components. F-19 adds `customize/` (nine tabs + vendor cards). |
| [`components/`](components/) | Lane-owned Preact views. F-17 adds `artifacts/` (Files dock). |
| [`components/`](components/) | Lane-owned Preact views. F-13 adds `dashboard/`. |
| [`features/`](features/) | Lane-owned features. F-09 adds `theme/`. |
| [`features/`](features/) | F-series domain kernels. F-08 lands the pure-function markdown / highlight / CSV / stream-cap / scrub modules. |
| [`i18n/`](i18n/) | F-07: extracted zh/en dictionaries, `t()` / `tOptional` runtime, plan-mode payload helper. |
| [`stores/`](stores/) | F-05 signal modules. Later lanes import these files; they do not edit them. |
| [`components/`](components/) | View containers. The Action Timeline has no container here: it is the imperative island in `features/timeline/`. |
| [`islands/`](islands/) | F-18 imperative islands: 3Dmol lazy inject, image annotator, Ketcher, PDF/html-preview sandbox. |
| [`properties/`](properties/) | Property tests (fast-check): rules over generated inputs that generalise fixed bugs, with a fixed seed so the gate is the same on every run. |
