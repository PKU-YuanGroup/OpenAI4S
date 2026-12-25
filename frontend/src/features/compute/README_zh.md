# frontend/src/features/compute

[English](README.md)

与 Notebook 并列的「计算」停靠面板：内核监视器（G-72）。面板可见时每 5 秒读取一次 `GET /api/v1/kernels/monitor`，列出当前用户可读的会话里每个正在运行的 Python/R 内核，按项目和会话分组：内存与 CPU（带小型趋势线）、运行中或空闲及空闲多久、运行过的单元数、最近一个单元的标题和代码；内存在最近每次采样都上涨时显示「内存持续增长」徽标。每个会话有一个「停止内核」按钮（页面内确认后调用 `POST /kernels/monitor/stop`），通过会话自身的停止路径停掉它的 Python 和 R 内核；不是会话所有者也不是管理员时按钮禁用。守护进程从内核进程外部采样并限制采样频率，轮询不会变成每个请求都扫描一次进程表。

## 文件

| 文件 | 职责 |
| --- | --- |
| [`index.ts`](index.ts) | `mountCompute()` 把面板渲染进 `#dock-compute`，只渲染一次（之后再打开时刷新）；`computeTabLabel()` 给停靠标签命名；`openKernelMonitor()` 通过已发布的 `setActiveTab` 显示它（设置 → 计算 中的「内核监视器」一行）。停靠标签在面板第一次显示后加入标签栏，与「文件」相同。 |
| [`Summary.tsx`](Summary.tsx) | G-73：侧栏的 `#compute-summary` 一行：「计算」加上运行中的内核数和它们占用的内存（或没有运行中的内核），有内核内存持续增长时显示为琥珀色；点击打开内核监视器。页面可见时每 15 秒重读一次，与面板共用 `kernelMonitor` 信号。 |
| [`ComputePanel.tsx`](ComputePanel.tsx) | 面板本身：本机概况（核数、内存、数据目录所在磁盘）、合计、项目与会话分组、带趋势线的内核卡片、「内存持续增长」徽标、最近的单元，以及带确认的停止按钮；确认文字说明排队中的消息和单元也会取消，停止后的提示给出服务端实际取消的项数。 H-93：在会话里时，该会话排在最前并标「当前会话」（没有内核时用一行说明），其他会话折成一行原生 `<details>`：「其他会话：N 个会话 · K 个内核 · 内存」，展开后是它们的项目列表；首页上仍是平铺列表。 |
| [`monitor.ts`](monitor.ts) | 按缺省处理读取接口返回（`parseMonitor`）、面板据以渲染的 `kernelMonitor` 信号、`groupKernels`、`splitCurrentSession`（H-93：取出当前会话，其余汇总）、`formatBytes` / `formatIdle` / `sparklinePoints`，以及本面板与 Notebook 共用的停止流程：`askToStop`（同一会话同时只问一次）、`stopSessionKernels`（同一会话同时只发一个请求，从不重发）、`readStopReceipt`（整份 id 清单可靠时才给出取消项数；证明不了结果的应答算“未确认”）和上一次停止的结果提示（`rememberStopLine`、`recentStopLine`：十秒内，被停止的回合结束、它的历史重读以及 socket 的“内核已停止”都会把这一句放回去，不会清掉；新回合、新内核或单元一启动，`forgetStopLine` 就作废它）。 |
| [`copy.ts`](copy.ts) | `computeT`：面板的中英文文案。`computeCount`（H-61）在数量为 1 时取 `.one` 文案（英文的单数形式，如 "1 kernel"）。 |
| [`compute.css`](compute.css) | 基于工作台变量的面板样式；每一行都换行，不撑宽停靠栏。 |
| [`compute.test.tsx`](compute.test.tsx) | 按缺省处理接口返回并重新计算合计；内核按项目和会话分组；读取失败时保留上一次结果并说明原因；停止只问一次、同一会话只发一个请求，并按回执说明结果：取消的项数、项数未知、没有内核、未确认（应答损坏或属于别的会话、5xx、断网）或被拒绝；内核卡片显示内存、CPU、空闲时长、单元数和最近的单元，内存持续增长和运行中有徽标；无权的用户停止按钮禁用；显示本机信息、合计以及没有内核时的提示；通过 `setActiveTab` 打开，停靠标签在显示后加入标签栏并显示自己的面板；侧栏一行显示内核数和内存，有内核持续增长时变色，点击打开监视器。 |
| [`current.h93.test.tsx`](current.h93.test.tsx) | H-93：取出当前会话并汇总其余会话（只加能读到的内核内存）；当前会话排最前并带标记，其他会话折成一行关闭的汇总，带数量和内存，一个时用单数；没有内核的当前会话会说明；首页保持平铺列表；面板跟随工作台里打开的会话，中文也一样。 |
