# frontend/src/features/execution

[English](README.md)

F-16 执行视图。Executed-code 历史、变量检查器、产物 Provenance tab，以及 fork 无 checkpoint 时的 409 呈现。recovery/branch 载荷清洗仍在 F-15 `features/timeline/sanitize.ts`；本车道接线 REST 变更，并把缺失 cursor checkpoint 如实显示为 HTTP 409，不重试、不改写。

F-14 已用 `isReady` 门控 `toggleExecutedCode` / `buildExecutedCodeView`。F-17 Viewer 在 `provMode` 时调用 `window.renderProvenanceInto`。本车道挂上这些名字，并把 F-14 `renderNotebook` 与检查器组合。

不改 `stores/`，也不改 `compat/window-exports.ts` 标记线以上的内容。

## 文件

| 文件 | 职责 |
| --- | --- |
| [`types.ts`](types.ts) | Executed-code / lineage / 环境快照记录。 |
| [`api.ts`](api.ts) | 同源 fetch，失败时 `ApiError` 保留 HTTP status（409 与其它错误可区分）。 |
| [`conflict.ts`](conflict.ts) | Fork 409 呈现：不重试，保留服务端原句。`isNoCheckpointText` 判断已存的拒绝是否是“没有游标检查点”那一种（R1-UIA-12）。`forkErrorDisplay` 对 409 和 400 保留服务端原句（还没轮到就被拒绝的两种 409 除外，见 `chrome/queue-refusal.ts`），其他拒绝按错误码经 `timeline/copy.ts` 的 `actionErrorText` 措辞，与时间线自己的控件一致（R1-UIA-21）。 |
| [`lineage.ts`](lineage.ts) | Provenance 链变换（cell / captures / 环境诚实性三态）。记录中的包列表从未读取（有 `packages_unavailable` 且无包）时，`envPackageCount` 返回 null。 |
| [`exec.ts`](exec.ts) | `execSourcesState` / `toggleExecutedCode` / `buildExecutedCodeView`（app.js:10148-10229）。每个单元下方列出它写出的文件（`wrote.ts`，H-39）。 |
| [`wrote.ts`](wrote.ts) | H-39：执行日志里每个单元下方的“写出：a.csv、b.png”（`.nb-exec-wrote`），取自记录的 `files_written` 和 `figures`。捕获时绑定了产物版本的文件（`output_artifacts`，经 `notebookArtifactState`）是一个按钮，在侧栏打开该版本；没有绑定的显示为普通文字，提示“没有保存为产物”。分隔符和文字按界面语言（`copy.ts` 的 `wrote*`）。R1-UIB-13：超过前 12 个文件名（被回答引用的从不折叠）的其余部分折叠在“+N 更多”后面，点击后就地列出。 |
| [`wrote.h39.test.ts`](wrote.h39.test.ts) | H-39：单元写出的文件和图各列一次，没写文件的单元没有这一行；已保存的文件打开它绑定的产物版本；未保存的不是链接并说明原因；中文界面用“、”分隔。 |
| [`wrote.r1.test.ts`](wrote.r1.test.ts) | R1-UIB-13：写出 1,000 个文件的单元在“写出”一行显示 12 个和被引用的那个，点击后全部显示，未保存文件的措辞不变；溯源视图的“wrote”一行显示 12 个标签和“+988 更多”，点击后全部显示。 |
| [`branch.ts`](branch.ts) | Fork / recovery REST 与 409 呈现。切换分支后内核的结果（`kernelOutcome`：哪些变量没有恢复）；旧检查点里没有保存计划、标注和记忆时，另外说明它们保持原样（`stateGapText`）；以及「重启内核并恢复」（`restoreBranchKernel`，把 409 的部分恢复报告当作结果读取）。 内核恢复卡片与分支面板的用语：`recoveryActionWords`（操作做什么，或为什么不能执行，从不显示服务端的原始原因）和 `checkpointLabel`（检查点何时、因何创建）（M-64）。`forkFromMessage`（VIEW-2，负责人决定 35）：会话可以切换分支时，点一下先弹出切换分支本身的确认，再创建分支（以问题的前 20 个字符命名，`questionBranchName`），经窗口上的 `activateSessionBranch` 切换过去，并把问题放回输入框；取消则什么都不创建。这次创建带上 `before_source`，新分支停在这个问题之前，而不是已经含有它（VIEW-2b）；`checkpointLabel` 把这个边界称为「提问前」。R1-UIA-12：因为没有游标检查点而被拒绝的分支（按设计返回 409）在状态行用界面语言说明原因（`branch.noCheckpoint`，不标为错误）；已存的分支错误保留服务端原句；其他拒绝仍用时间线自己的文案表说“分支操作失败：…”。每次创建分支都先撤掉上一个分支操作留下的话（`startFork`），状态行和打开着的分支面板都是如此（`setBranchError` 会重绘面板）；切换到新分支被拒绝时，只由创建这一步说明原因。 R1-UIA-16：守护进程没有给出报告就拒绝的恢复，由 `actionErrorText` 说明。 |
| [`inspector.ts`](inspector.ts) | 变量检查器（app.js:10265-10332）。 文案通过 Notebook 的 `nbLabelT` 获取（中文显示「变量查看器」）。 读者加载过的变量列表在一次运行结束后会重新读取（`refreshLoadedInspector`，M-77）。 |
| [`provenance.ts`](provenance.ts) | Provenance tab（app.js:10631-10833）。未读取的包列表显示为"Packages 未知"（非 Python kernel 为"不适用"），不显示"没有可报告的包"；原因仍作为警告说明保留。下载工具保存的文件（lineage 的 `download`，SCI-10）在代码与审查页显示「由下载工具保存，未经过代码」，以及来源网址（仅 http/https 时是链接）、下载时间、大小、SHA-256 和批准方式，不再显示「未包含生产代码」和「non-Cell action」。 G-56：消息页通过 `messages/progress.ts` 的 `resayProgress` 以界面语言显示平台自己的进度语句，与对话一致（决策 30），角色名称也使用界面语言（`copy.ts` 的 `roleUser` / `roleAssistant` / `roleSystem`）；已存储的行不变。H-96：从文件库或其他会话打开的产物，执行日志按产物的来源会话（根帧）通过 `GET /frames/{fid}/execution-log` 读取并只读显示，附 notebook 下载和“在原会话中打开”；不会打开、订阅那个会话或把它标为已读；读者无权查看的会话（团队模式 404）显示为不可用。R1-UIA-10：后台任务写出的文件显示“由后台任务 exec-… 生成 · 已完成”，而不是“由单元 2 生成”（`notebook/backgroundJob.ts`）。R1-UIA-11：来源卡片里“写入”一行的标签从词典读取（`prov.review.wrote`），不再是英文原词 "wrote"。R1-UIB-13：一行文件标签（`provRow`）先显示前 12 个，然后是“+N 更多”，点击后就地列出其余的。R1-UIB-14：执行日志标签页在每个单元下方加上 H-39 的“写出”一行（`execLogCell`），当前会话和其他会话的日志都有。 R1-UIA-17：生产者在 `delegate` 帧里的版本写作“由子智能体写出（单元 N 委派了这项工作）”并给出子智能体记录，不再是“由单元 N 生成”和“delegate frame · f-…”。 R1-UIA-19：生产单元一行写作“Python · 完成”（运行环境名称与结果使用界面语言；只有内核不只是语言名时才写出内核，后台任务的从不写），所有生产者/捕获记录行都经 `producerFrameText`（“会话记录：f-…”“子智能体记录：f-…”；其他类型保留“<类型> frame · f-…”）。 |
| [`provenance.css`](provenance.css) | H-96：只读来源会话说明及其“在原会话中打开”按钮。R1-UIB-13：“+N 更多”标签。 |
| [`provenance.h96.test.ts`](provenance.h96.test.ts) | H-96：读取另一会话的日志（一次 GET，不标为已读），只读显示且不动当前会话的 Notebook；按钮打开那个会话；404 显示为不可用。 |
| [`provenance.r1.test.ts`](provenance.r1.test.ts) | R1-UIB-14：执行日志标签页列出每个单元写出的文件，当前会话和其他会话的日志都是如此；没有写出文件的单元没有这一行。 |
| [`provenance-messages.test.ts`](provenance-messages.test.ts) | G-56：溯源 → 消息以界面语言显示已存储的进度语句（英文界面显示中文行的英文版，反之亦然），用户与模型自己的文字保持原样，角色名称使用界面语言。 |
| [`boot.ts`](boot.ts) | window 名 + notebook/viewer 组合。 |
| [`index.ts`](index.ts) | 对外再导出。 |
| [`lineage.test.ts`](lineage.test.ts) | Provenance 链数据变换；针对 0.2.x 遗留快照、确实为空的 Python 列表和 R kernel 渲染 Environment 面板。 |
| [`conflict.test.ts`](conflict.test.ts) | 409 呈现；`forkOnce` 只打一次；分支错误横幅以新对象发布；切换分支 / 恢复后的内核结果，变量没有恢复时才提变量；从问题另开分支先确认、再创建、切换并预填问题，取消则不创建（VIEW-2）。没有检查点的 409 用中文和英文说明原因、不说“失败”；404 仍说失败（R1-UIA-12）。从 Notebook 单元或消息创建分支被 404（`not_found`、`branch_not_found`、`not_a_session_root`）或 5xx 拒绝时，状态栏和横幅用页面语言、以时间线的措辞说明；409 和 400 保留服务端原句（R1-UIA-21）。 |
| [`exec.test.ts`](exec.test.ts) | Notebook 侧栏外壳：打开「已执行代码」时移除变量检查器；每次打开、每个 cell 完成后都重新读取快照。 |
| [`inspector.test.ts`](inspector.test.ts) | 变量检查器刷新时，加载中与结果都以新的状态对象发布。 |

- [`copy.ts`](copy.ts): 溯源读取状态与证据边界的双语文案；切换分支的确认、结果与恢复文案（`branchT`）；执行日志的“写出：”一行（`wrote`、`wroteOpen`、`wroteNotSaved`，H-39）；从没有检查点的位置创建分支被拒绝时的原因（`branch.noCheckpoint`、`branch.noCheckpointShort`，R1-UIA-12）。 R1-UIA-17：`delegatedBy` / `delegateFrame` 说明子智能体写出的文件。 R1-UIA-19：`sessionFrame` 说明生产者位于会话自己的 turn 帧。
- [`validation.ts`](validation.ts): 溯源／环境网络响应严格校验，保留历史可空字段。
- [`provenance.test.ts`](provenance.test.ts): 只读重试、乱序响应、产物归属与精确 Cell 跳转测试；下载文件的网址、大小、摘要与批准方式（SCI-10）；后台任务写出的文件写明任务及其结束状态，普通单元（即使在名为 background 的环境里）仍写单元（R1-UIA-10）；“写入”一行的标签使用界面语言（R1-UIA-11）。 R1-UIA-17：SCN-DELEG 的 kid_out.csv 返回的溯源在两种语言下都写明是子智能体写出；会话自己的单元写的文件仍写作该单元生成。 R1-UIA-19：后台任务写出的文件显示“Python · 完成”和“会话记录：f-…”，不再出现“background”“turn frame”或单独的“ok”；conda 环境的内核仍会写出；未知的帧类型保留原样。
