# frontend/src/features/attention

[English](README.md)

M-02 仪表盘「需要处理」卡片流。数据来自 `GET /api/v1/attention`（B-05）。导航由客户端按闭集 `target.surface` + `target.dock` 本地生成，忽略服务端 URL 字段。轮询沿用现有 4 秒窗口，且只在仪表盘页面可见时发请求。retry / approve / restore 仍走现有 mutation route——卡片点击只打开已经带安全检查的 dock。

## 文件

| 文件 | 职责 |
| --- | --- |
| [`api.ts`](api.ts) | `GET /attention` 分页拉取；页面不可见时丢弃迟到响应。 只保留 `needsDecision` 接受的卡片。 读取前先等在途的已读标记（H-88）；待决定的卡排在已结束会话的卡之前（`decisionsFirst`，H-89）。 |
| [`boot.ts`](boot.ts) | 挂载 `#dash-attention`；读取搭仪表盘的 4 秒轮询（`sessions/dashboard.ts` 的 `onDashPoll`），随它启动、停止和暂停；切换语言会重新读取一页（卡片标签在读取时生成）。 |
| [`boot.test.ts`](boot.test.ts) | 只有真正切换语言时才会重新读取注意力列表；读取搭仪表盘的轮询。 |
| [`cards.test.ts`](cards.test.ts) | 六类 fixture 各一张卡；idle/completed 为 0；mutation 路由名。 「需要处理」只保留需要决定的事；相对时间跟随界面语言。 |
| [`copy.ts`](copy.ts) | M-02 覆盖文案（不改生成的 i18n 字典）。 |
| [`finished.h89.test.ts`](finished.h89.test.ts) | H-89：`finished` 类型（conversation 停靠位、打开、低严重度）、它的中英文卡片，以及看板的顺序：先是待决定的卡，再是报告回合怎么结束的卡，各组内最新在前。 |
| [`index.ts`](index.ts) | 对外 re-export。 |
| [`mutations.ts`](mutations.ts) | 把 approve/restore/retry hint 映射到现有 POST 路由。 |
| [`navigate.test.ts`](navigate.test.ts) | 闭集 target → 本地 session 路径 + exact dock；忽略 URL 字段；审批打开在卡片上而不是时间线。 |
| [`navigate.ts`](navigate.ts) | `navigationFromTarget` / `applyNavigation` / `localSessionPath`。审批（`security` dock）打开会话并停在对话里的审批卡片上，而不是打开行动时间线面板。 |
| [`parse.ts`](parse.ts) | 闭集 item 解析与 `cardsFromItems` 映射。 `needsDecision`：审批、可恢复的失败、只读会话，以及状态未知的远程任务；运行中或排队中的会话不算需要决定的事。`agoFromMs` 使用共享的本地化相对时间。 |
| [`poll.ts`](poll.ts) | `shouldFetchAttention`：只在仪表盘可见且页面可见时读取。 |
| [`seen.ts`](seen.ts) | H-88：为打开的会话、离开的会话，以及页面隐藏时正开着的会话发 `POST /frames/{id}/seen`（`bootSeenMarks`，由 `boot.ts` 启动）；尽力而为，被拒绝的标记只是让卡留着。`seenSettled` 让看板的读取等在途的标记落定。 |
| [`state.ts`](state.ts) | 车道局部 signal。不上升进 `stores/`。 |
| [`step.ts`](step.ts) | G-34：决策卡片卡在哪一步（`parseStep`、`stepLabel`，来自条目的 `step` 或卡片类型）以及已等多久（`waitedFor`），拼成“卡在：… · 已等 9 分钟”（`stuckLine`）。 R1-UIC-5：`parseStep` 把守护进程的 `asked_by_app` 标记保留为 `askedByApp`（页面解析和卡片解析两次都保留），`cardFromItem` 把它放到问题卡的模型上。 |
| [`step.test.ts`](step.test.ts) | 中英文的卡住说明、没有 step 时的退路、进度卡片不显示、拒绝格式不对的 step、分钟/小时/天的格式。 |
| [`step.h87.test.ts`](step.h87.test.ts) | H-87：等待回答的问题卡说出它问的是什么（“卡在：等你回答：Reference genome · 已等 3 分钟”），没有主题时也说在等你回答。 |
| [`askedByApp.r1.test.ts`](askedByApp.r1.test.ts) | R1-UIC-5：看板上应用自己的问题卡，经过与 `api.ts` 相同的两次解析后带「由应用询问」/「OpenAI4S asks」标记；标题相同的模型问题有同样的「卡在」一行，但没有标记；只有问题上的布尔 `true` 才算标记。 |
| [`types.ts`](types.ts) | B-05 item/target 类型，以及闭集 `SOURCE_KINDS` / `SURFACES` / `DOCKS`。 H-88/H-89：`failed` 和 `finished` 类型、`conversation` 停靠位（打开会话，不切换面板）和 `isUnreadEnding`（只报告回合怎么结束的卡，页头的等待计数不算它们）。 |
| [`unread.h88.test.ts`](unread.h88.test.ts) | H-88：已结束会话的卡用中英文说出回合怎么结束的，按钮是「打开」，留在看板上，打开对话且不切换面板；打开的和离开的会话都会写已读标记，标记在看板下一次读取之前落定，被拒绝的标记不影响别的。 |
| [`interrupted.r3.test.ts`](interrupted.r3.test.ts) | R3-RUN-3：`state` 为 `interrupted` 的 `failed` 卡（被服务重启打断的一轮）显示「已中断（未读）」/ "Interrupted, not seen yet"，仍是一张用「打开」处理的未读结束卡；没有对应文案的状态照旧按失败措辞。 |
