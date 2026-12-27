# frontend/src/features/ws

[English](README.md)

工作台的 WebSocket 传输层。移植 `openai4s/server/webui/app.js` 的 `connectWS` / `onEvent`（5157-5357）。原 if/else 链改成 Map 注册表：每种事件恰好一个 handler，重复注册 throw。游标（`_seqSeen`）只在 `onEvent` 返回之后推进；带序号且不大于本 root 游标的事件在分发前丢弃（replay 控制帧与重发的待审批卡片除外）。后续 F 系列车道用 `registerWsHandler` 注册自己的类型；不得再注册 `replay_begin` / `replay_end` / `frame_update` / `artifact_created`。

## 文件

| 文件 | 职责 |
| --- | --- |
| [`types.ts`](types.ts) | `WsMessage` / `WsHandler`。 |
| [`registry.ts`](registry.ts) | Map 注册表、`registerWsHandler`、内层 `onEvent`。 |
| [`guards.ts`](guards.ts) | `mine`、`isStaleTurnEvent`、`eventFrameId`、`tryLane`。 |
| [`connect.ts`](connect.ts) | `connectWS`、`sub`/`unsub`、`startOver`（视图被清空、而事件可能还在路上时使用：在下一次 `sub` 得到答复之前不再接收任何事件，答复会把正在运行的回合从头送来）、`subDirectory`/`watchDirectory`（`view_directory` 在连接时和每次切换项目时说明侧栏所在的项目）、带 pong 时限的 ping（`declareSocketDead`：超过 `WS_PONG_TIMEOUT_MS` 无任何帧、或浏览器的 `offline` 事件，立即走关闭路径——横幅与重连；`online` 时不再等待剩余延迟直接重连）、重连、`handleIncomingMessage`（去重闸门 + 游标，原地写入：只被采样，无人订阅；当前会话的事件还会通知 `onSessionEvent` 监听者，由它撤下“正在恢复…”提示）。 |
| [`handlers.ts`](handlers.ts) | `replay_begin`/`replay_end`（`gap` 只标记需重读历史，游标保持不变——它仍代表屏幕上已有的内容，下次重连不会把回合再追加一遍；`setReplayEndSideEffects` 让 F-11 重读仍显示待审批的卡片，Notebook 的 `reconcilePendingRepl` 再检查 REPL 等待的手动单元，P0-2）；`frame_update` 原位 patch + 300ms 尾沿加载；`session_status`（侧栏所在项目中的其他会话发生变化）同样原位 patch 并重载列表；若是当前打开的会话被 `deleted`，则带着提示离开它（`sessions/deleted.ts`，SYNC-17）；`artifact_created` upsert（列表、`_artBust`、`_tbl` 都换成新值，订阅者才能收到）+ 150ms 尾沿加载。 |
| [`index.ts`](index.ts) | `installWs` / `bootWs`（连接并开始跟踪侧栏目录）与对外 re-export。 |
| [`registry.test.ts`](registry.test.ts) | 重复注册 throw；handler 抛异常时游标不推进。 |
| [`handlers.test.ts`](handlers.test.ts) | epoch 失配、gap 重载（游标保留）、未查看会话的 `session_status`、mine / isStaleTurnEvent、会话 patch、产物 upsert、防抖。 |
| [`connect.test.ts`](connect.test.ts) | URL、open 时订阅、open 与切换项目时的侧栏目录、ping、无应答的 ping 显示横幅并重连（迟到的真实关闭不再触发任何操作）、offline/online 事件、重连（以及连接恢复的通知）、onmessage 游标顺序、重复/旧事件丢弃、从头接收的会话、epoch 重置、待审批重发、非有限序号。 |
