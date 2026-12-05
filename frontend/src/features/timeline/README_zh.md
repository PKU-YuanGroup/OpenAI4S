# frontend/src/features/timeline

[English](README.md)

F-15 Action Timeline 内核。`sanitize*` / `mergeActionTimelines` 是纯函数。虚拟化 ledger、SVG overview 和工作台面板在 `island.ts`，保留 `_timelineView` 对象同一性与 E2E 函数名。契约清单上的 window 名字由本模块自己赋值（不改 `window-exports.ts` 除标记区注释）。

## 文件

| 文件 | 职责 |
| --- | --- |
| [`api.ts`](api.ts) | 同源 `/api/v1` fetch、`optionalApi`、`hint` / 后续车道 `isReady` 调用。 |
| [`cell-title.test.ts`](cell-title.test.ts) | G-55：单元自己的标题是模型给的描述或开头的注释，绝不是生成的“Running analysis · cell N”（代码已以它开头时也不显示）；单元在操作时间线里的行取 Notebook 中最新一次尝试的标题（实时或已保存），否则保留服务器的标题。 |
| [`copy.ts`](copy.ts) | 车道本地的 zh/en 文案（生成的 `i18n` 词典来自冻结的 `app.js`）：C2 远程任务面板（`computeRecordsT`）与排队条（`queueT`；“正在停止”一行按单条/多条分别措辞）。`workbenchT`：沙盒与权限面板、诊断区块的平实文案（NAV-6）。 `timelineT`（一个 `overrideLookup`）替换时间线里中文界面显示为英文的标签（标题、行动类型、面板、检查点相关用语）和术语化的副标题；`island.ts` 用它作为 `t`。`timelineStatusText`：行状态用界面语言显示（被拒绝的请求显示「已拒绝」而不是 failed；VIEW-1）。`restartDecisionTitle`：守护进程重启后才处理的批准请求，用界面语言显示，工具用权限表里的说法，而不是「Approval denied after restart: env_setup」（VIEW-1b）。`contextUsageT`：会话菜单「上下文用量」在总数之外的内容——模型上下文窗口、最近一次请求占窗口多少、何时自动压缩（SET-5）。 R1-UIA-16：`actionErrorText` 按路由的错误码（`branch_not_found`、`session_busy`、`not_a_session_root`、`not_found` 或任何 404、任何 5xx）说明分支或恢复操作为什么被拒绝；其他错误码保留服务器的原句。 R1-UIA-22：`timeline.childFrame`，子智能体页面在分支与恢复操作的位置显示的那一句。 |
| [`compute-records.test.ts`](compute-records.test.ts) | C2 行为测试（HTTP 替身）：503 为「任务记录暂不可用」（非「无任务」）且有重试；同会话失败保留过期页；切会话/筛选清空；仅成功空页显示无任务；缺 `total_live_count` 保持本页口径；加载更多按游标追加并按 job_id 去重；行显示记录自身更新时间。 |
| [`dom.ts`](dom.ts) | `el` / `iconEl` / `ghostIconBtn` / `svgElement` / `$` / `bytes`。 |
| [`execution-request.ts`](execution-request.ts) | `exactExecutionIdentity` / `scopedExecutionRequest`（app.js:3021-3041）：中断必须指名它要停的那一次执行。 |
| [`execution-request.test.ts`](execution-request.test.ts) | Vitest：中断必须指名具体执行；找不到属主时拒绝发送。 |
| [`index.ts`](index.ts) | `bootTimeline`：注册 WS handler 并把契约名字挂到 window。 |
| [`index.test.ts`](index.test.ts) | `installTimeline` 把 `loadWorkbenchState` 挂到后续车道的 `callWindow`。 |
| [`island.ts`](island.ts) | 命令式孤岛：46px ledger、overview SVG、五个侧栏面板、`renderActionTimeline`（外框常驻，各区块只在输入变化时重建；WS 触发的重绘经 `scheduleActionTimelineRender`，按住鼠标或 IME 组字期间暂缓），以及定时的工作台刷新（`scheduleWorkbenchRefresh` 只读事件影响到的那几个端点）。 侧栏用平实的话（NAV-6）：沙盒面板说明是否启用、自检结果，以及单元里的代码能否联网，原始值收在「技术细节」里；模型上下文的 token 分层放在默认收起的「诊断」里；概览坐标轴显示本地时间。 运行条用文字显示状态、谁在使用内核和排队数；分支 / 内核代次 / 状态版本 / 任务 id 收在默认收起的「技术细节」里。 行动台账排在面板最前；运行状态摘要、恢复卡片以及分支、子代理、远程计算、诊断、沙盒几个面板收在一个 `details.timeline-technical` 折叠区里，默认收起，查看者自己的展开/收起记在 `localStorage`（`os-timeline-technical`）；恢复处于 partial 或 failed 时本次渲染会自动展开，但不改写已记住的选择。 激活分支前先确认（内核变量会丢失）；激活后提示哪些变量没有恢复（不作为错误显示），当前分支那一行提供「重启内核并恢复」（M-73）。 内核恢复卡片用文字说明每个操作做什么或为什么不能执行；检查点行和分支当前位置写明检查点何时、因何创建；内部 id 只在提示里（M-64）。 G-55：单元的行以 Notebook 中该单元自己的标题（`timelineCellTitle`）命名，绝不使用代码第一行；其他行和没有标题的单元保留服务器的标题。 分支面板的横幅说明因没有检查点而被拒绝的分支，不再显示“失败：<服务端英文>”（R1-UIA-12）。 R1-UIC-13：对子智能体的帧，`loadWorkbenchState` 不读取 branches、context、security、delegations（`sessions/frameKind.ts`），子帧没有这些视图。 R1-UIA-16：创建检查点、从检查点分叉、切换、回退预览/应用、撤销回退和恢复操作存的是 `actionErrorText(error)`，不再是路由的英文。 R1-UIA-22：在子智能体的帧上（以 `loadWorkbenchState` 的判断为准），分支面板只有一句说明（`.timeline-child-note`）：检查点、分支和内核恢复属于父会话；没有创建检查点、分叉、切换或回退按钮，也不显示恢复卡片；根会话的时间线不变。 |
| [`island.test.ts`](island.test.ts) | 在假 DOM 上跑的 Vitest：排队条、视图销毁、WS 重绘保留的状态，以及远程任务面板的错误/过期/分页状态。 沙盒面板显示平实状态，原始自检信息在收起的详情里；上下文 token 分层在收起的诊断区块里；精确时间是带时区的本地时间。 运行条和 Notebook 徽标一样显示未启动 / 已退出。 词典里是英文的时间线用语，在中文界面下显示中文。 分支面板的横幅说明没有检查点的拒绝，其他拒绝仍说“失败”（R1-UIA-12）。 R1-UIA-16：被拒绝的切换（404 `branch_not_found`、409 `session_busy`、404 `not_a_session_root` / `not_found`、500）用页面语言说明；409 `conflict` 保留服务器原句和无检查点的说法；内核恢复失败也有说明。 R1-UIA-22：子智能体页面用中文显示一次父会话说明，没有分支或恢复按钮，也不说“还没有分支信息”；之后打开的根会话保留检查点、分叉和恢复按钮。 |
| [`model.ts`](model.ts) | span / overview 几何、`actionTimelineEntryKey`、epoch 解析。 `timelineOverviewExactTime` / `timelineLocalClock` 给出带 UTC 偏移的本地时间，而不是不标时区的 UTC。`timelineGroupDurationMs`：单元行的耗时取自执行尝试，工具行取自提出到最后一个结果（VIEW-1）。 G-55：`cellOwnTitle`（单元自己的标题，排除生成的标题）与 `timelineCellTitle`（按 producing id 查得单元自己的标题作为行标签）。 |
| [`queue.ts`](queue.ts) | `#queue-strip`：输入框上方排队的后续消息，显示用户写的内容（不显示分支/执行 id），可「编辑」（撤出队列放回输入框）或 ✕ 撤回，每个执行只发一次 POST。`noteQueuedTurnStarted` 在排队消息开始运行时提示；`queuedFollowUpCount` 告诉「停止」接下来会运行什么。`syncQueuedBubbles`（每次重绘排队条时运行）让对话里的排队气泡与共享队列保持一致：每个排队项在每个标签页都有一个「排队中 · 尚未发送」气泡（发送方自己的那个，在 202 给出执行 id 之前按 request id 认出；否则按队列的预览画一个，带 `data-queue-preview`）；执行没开始就离开队列的气泡（见 `noteExecutionStarted`）标为已撤回，不论是哪个标签页撤回的（M-21、SYNC-1）。上一轮失败时，排队条询问是否继续执行被暂停的消息（「上一轮失败，是否继续执行排队的 1 条消息？」与「继续执行」，`POST …/execution-queue/resume`；M-31），不再显示「停止并立即发送」，对应气泡标为「已暂停」。 G-48：有智能体回合在运行时，每行还提供「在下一步插入」（`requestSteer`，`POST …/execution-queue/{execution_id}/steer`；带文件、标注、计划模式或任务模式的消息显示为不可用并说明原因），已标记的行显示「将在下一步加入」，`noteSteeringDelivered`（`steering_delivered` 事件，见 `ws.ts`）把气泡移到回合接收它的位置并标为「回合进行中发送」；既定规则不变（发送即排队、停止单独一个按钮、保留「停止并立即发送」）。 |
| [`queue.css`](queue.css) | G-48：队列行的「在下一步插入」按钮和「将在下一步加入」标记、加入运行中回合的消息下方的「回合进行中发送」一行，以及窄屏下让该行保持在 375 px 之内的换行。 |
| [`s.ts`](s.ts) | `createSProxy()` 别名，保证 `_timelineView` 嵌套写入保持同一性。 |
| [`sanitize.ts`](sanitize.ts) | `sanitize*` 家族、`mergeActionTimelines`（app.js:2795-3298）与 `mergeComputeTaskPages`（C2 翻页追加）。 |
| [`sanitize.test.ts`](sanitize.test.ts) | sanitize* 与 merge 的 Vitest。 |
| [`types.ts`](types.ts) | 白名单投影形状。 |
| [`ws.ts`](ws.ts) | `action_timeline` / execution / recovery / branch / delegation / sandbox handler。 |
