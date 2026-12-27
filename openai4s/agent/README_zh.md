# Agent 外层循环

[English](README.md)

外层循环的状态机放在这里，还有把它组合成本地/CLI 执行路径的那些适配器。状态机本身不认识任何具体的 provider。Web session runner 在 server 包里另有一套组合，但动作路由和 Engine 契约用的都是这里定义的同一套。

## 在架构中的位置

每个模型回复最多被路由为一种动作：

1. 一个有序的 provider 原生 JSON 控制工具调用批次；
2. 一个单独且有效的 Engine 自有 `finalize_response` 动作；或
3. 第一个完整的 fenced Python/R Cell。

原生调用优先于代码。混在其他调用里、或者格式不合法的 finalize_response 都不构成完成。格式合法但主张超出实际执行的同样不构成完成：两套组合都会在分发现场累计执行证据，一个既没跑 Cell 也没跑工具的回合，不能带着「执行过工作」式的 bullet、`artifacts` 列表或 `metrics` 去 finalize——拒绝以可修复的校验错误呈现，绝不当成完成。`host.submit_output(...)` 是唯一能从 Python Cell 内部发出的完成信号；先前执行过 Cell 之后，后续单独且有效的 `finalize_response` 仍然可以关闭 Engine。普通文本、一般工具 observation、R Cell、取消和最大回合耗尽都不算完成。

只有当动作是代码时，外层循环才会去碰前台的内层内核 manager。所以 tool-only 或 finalize-only 的回合根本不会启动 worker。单个控制工具仍然可以作为自身 capability 的一部分，管理一个专属的 worker。

## 文件

| 文件 | 职责 |
| --- | --- |
| [`stream_buffer.py`](stream_buffer.py) | 按 UTF-8 字节限额的文本队列，取消与总期限均可解除背压。 |
| [`recovery.py`](./recovery.py) | 流式中断和无进展停止后的续跑提示；实时上下文与账本重建使用同一逻辑，不重放任何动作。无进展停止时给用户看的内容也在这里生成：重复的是哪个调用、重复了几次，既写进收尾提示，也生成一张步骤卡；只使用原因代码、次数和形如标识符的工具名。 |
| [`__init__.py`](./__init__.py) | 包的对外出口：Engine、本地 `Agent` facade 与 `run_task`、各类结果值，以及完成相关的辅助函数。 |
| [`actions.py`](./actions.py) | 模型回复变成动作的唯一入口。它标准化原生调用，识别 Python/R fence；两者同时出现时，原生调用胜出。只有当 `finalize_response` 是回复里唯一的原生调用时，它才被认成 Engine finalizer。`run_cell(language, code)` 同样归 Engine 所有：在 Engine 撤下其余所有工具的那一次调用里单独提供，会话用过它之后的每次调用、以及声明了 `cell_tool` 的模型从第一次调用起，都与其余工具一并提供；回复里唯一一个合法的 `run_cell` 调用会变成与 fence 单元完全相同的 `CodeCell`，Engine 再用该单元的观察结果回答这个调用 id。两个外层循环都从这里过，因此不会各自跑偏。 |
| [`cell_record.py`](./cell_record.py) | 委托子代理 Cell 的持久 execution_log 记录。`DelegatedCellRecorder` 把子代理执行过的每个 Cell——失败与被中断的也记录，宿主侧崩溃时补一条合成 error 行——以 `frame_id = root_frame_id = <子委托 frame>`、`origin="delegate"` 落库，并盖上子内核的持久 generation id。按子 frame 建键让每个子代理拥有独立的 revision 游标，也从构造上把子 Cell 挡在根 Notebook 投影之外；`frame_detail` 与 lineage 的 `cell_recorded` 因此如实，而投影层零改动。记录器绝不向执行器抛异常(Cell 已经跑完，丢一条记录不该让运行失败)；`ComposedCellHooks` 让它先于可选的 stage-1 Artifact 捕获钩子运行，捕获失败也丢不掉执行记录。 |
| [`child_model.py`](./child_model.py) | 委派子 Agent 的模型请求发往哪里、带哪份凭据。spec 里的 `model` 覆盖(模型 id，或 `provider` / `model` / `base_url` / 生成参数)作用在父级 `LLMConfig` 的副本上；凭据随后跟着目的地 `(provider, 规范化后的端点)` 走，绝不跟着父级走。目的地不变时沿用父级的 key——而且是显式赋值，免得 `LLMConfig.__post_init__` 从环境里给一个无 key 本地父级的子 Agent 补上 key。挪了位置的子 Agent 只能去已配置的目的地，并拿那个目的地自己的凭据，由 `CredentialResolver` 回答(Web 由网关的模型 profile 与成员 key 规则负责，CLI 由 `environment_credential` 负责)；未配置的端点直接拒绝，因为自由填写的端点会让一个 Cell 把父级的 key——连同请求本身——发往任意主机。切换 provider 时重新解析新 provider 的端点和模型，不再继承旧的。 |
| [`compaction.py`](./compaction.py) | 判断上下文什么时候太大、该请谁出去。文本、图像、原生调用、provider wire state 和 system prompt 分开计预算，动作与其结果则始终成对、不拆开。prompt 单独占一档，是因为压缩从来不碰它：常驻上下文——记忆、Skill、specialist、连接器、环境——每一轮都是从头重建的；一旦被算进 `text`，一份很大的 prompt 读起来就成了「你的对话太长了」，于是读者被指向了唯一帮不上忙的那个办法。超大输出移进按摘要寻址的归档，原地只留一段有界预览和 SHA-256 引用；Skill 工具的结果例外：Skill 文档是后续步骤要照着做的说明，在它自己更大的上限以内保持原样留在上下文里，这个上限覆盖所有内置文档。被压掉的那一段整理成结构化交接；同时它原样单独归档一份，带上把它挂回这次运行的 branch、ledger 和 recovery 元数据。 |
| [`control.py`](./control.py) | 执行一个原生工具批次，并保证每一条声明都恰好收到一个结果，取消时也一样。批次开头那一串只读、且资源互不冲突的调用可以并行；第一个会改状态或无法归类的调用就是屏障，结果永远按 provider 的原始顺序写回。`call_reaches_dispatcher` 只是执行证据判定的前一半：编造的工具名或被拒绝的参数根本到不了 dispatcher，因此也不能为后面「执行过工作」式的完成主张背书。它是必要条件而非充分条件——到得了 dispatcher 的调用，还要分发结果报告 ok 才计数，所以被 precheck 拦下、被权限拒绝、返回软失败或分发时抛异常的调用同样不能背书。 |
| [`delegation.py`](./delegation.py) | `host.delegate` 背后的子 Agent 树。树本身持有 fan-out、session、depth 三重预算；每个 runner 只管自己的直接子 Agent、它们的 executor 和收回来的结果。取消一个子 Agent，正好覆盖它的全部后代，被停掉的子 Agent 不可能再迟到地发出输出。引导消息先在内存里排队，到子 Agent 的下一个回合边界才被消费。资源允许名单（`skill_names`、`connectors`）只会被收窄，绝不会被替换，而且合并 spec 的两处都要收窄：一处是把请求项对着 `delegate()` 调用自己的 kwargs 收窄，另一处是在嵌套路径上把子 Agent 对着「父级子 Agent」的 spec 收窄。只有后者能约束到孙子一层；少了它，往下再委派一级就成了绕开上一级已经接受的限制的出口。子 Agent 压缩上下文时，参照的也是**它自己**那个模型声明的窗口，而不是 daemon 的默认值——`overrides["model"]` 把它换到别的模型上时，这两个数字恰好就会分叉。子 Agent 在发起委派的 session 的工作区里运行，属主的读隔离策略逐层原样下传；每个线程池里的子线程都会重新种上父级的执行主体和关联上下文，因为 `ThreadPoolExecutor` 这两样都不会复制。启用 Web 可信 Artifact 捕获时，委派是串行的：同一时刻只有一个同步子 Agent 持有共享工作区快照，并行 fan-out 直接拒绝，而不是错误归属。持久请求身份与 attempt 身份分开：同一 action-group + native-call + digest 复用原 child（预算只扣一次；终态复用零 provider 调用）；digest 不同则 409；restore 从不自动 resume——只有显式 continue 才创建下一个 attempt。 Item 12：带 `output_schema` 的子智能体会在简报里看到这些字段（`output_fields_brief`），它的分发器会把缺字段的结果退回一次；父智能体读到的 `output` 里，`finalize_response` 的 `fields` 已被提升到顶层，然后才做最终的 `output_schema` 检查。子智能体在那次提醒之后、再次完成之前就停下时（例如提醒是在它最后一轮发出的），报告的是被退回的那个结果。 |
| [`delegation_files.py`](./delegation_files.py) | H-76：被委派的子智能体自己的内核写下的文件。`ChildWriteCollector` 是一个 Cell 钩子，在子智能体每个 Cell 之后读取 worker 报告的 `files_written`（即结果里的 `files_written`）；`ChildWriteRegistry` 每棵委派树一个，记住每个文件最后由哪个子帧写入以及当时的文件身份，`producer_for` 回答 Web 父级的产物捕获，让该文件登记在子帧名下。两个子智能体都写过的文件、或之后又被改动的文件仍归父级；子进程、R 和 `host.write_file` 写的文件不做归属。登记表还记着：写出某个文件的那个子智能体单元，它的结果在哪里算出（`remote_for`；这里 `host.write_file` 写的也算，子智能体自己的工具写出的则不算在别处算出），这样文件不会写上只有父级用过的主机。只用标准库。 |
| [`delegation_inputs.py`](./delegation_inputs.py) | H-77：`delegate` 调用附带的文件（`inputs`），按哈希记录。运行器在任何子智能体开始前对工作目录里的每个文件算一次哈希（文件不存在或路径在目录外则拒绝这次调用），任务书列出这些文件和规则（原样使用，偏离写进 `deviations`），每个子智能体的结果带上在它运行处重新计算的哈希和它申报的内容，`compare_inputs` 说明这次调用的所有子智能体是否用的是同一份字节且未改动。只用标准库。 |
| [`delegation_workspace.py`](./delegation_workspace.py) | 默认关闭的 feature flag（`OPENAI4S_DELEGATION_PRIVATE_SCRATCH`）下，给被委派的子 Agent 私有 scratch。父 workspace 只作为只读 snapshot 输入；子 Agent 的写入落在自己的目录，只能发布为带 producer 归属的不可变 Artifact version。父 workspace 在显式 materialize 之前不变；回滚不删除已发布的 version。不解除 trusted-capture 的并发限制。 |
| [`engine.py`](./engine.py) | 状态机本体。它是纯的、与 provider 无关的，只跟一组 port 打交道：model、context、action executor、completion、cancellation、reply interceptor 和 event。 |
| [`events.py`](./events.py) | `AgentEngine` 发出的类型化生命周期事件。 |
| [`finalize.py`](./finalize.py) | 持有 `finalize_response` 的 schema。provider 那边只看到一份纯元数据的 spec，Host 在接受之前会把同一份封闭 schema 再校验一遍，有效的单独调用则转成结构化 completion record。它有意不注册为控制 `Tool`。接受与否背后的执行证据账本也在这里：executor 在分发现场调用 `note_execution_evidence`——只在内核真的跑过、或分发出去的调用报告 ok 之后记，拒绝和权限否决从不记——`reconcile_completion_claims` 则拒掉零执行却主张执行过工作的 payload。CJK bullet 没有时态形态，永远不会被标记。 schema 中可选的 `fields` 对象，是被委派的子智能体放置父智能体所要字段的地方；`execute_finalize_action` 的 `output_fields` 检查只为这样的子智能体绑定，并且最后执行。`reconcile_completion_claims` 和 main_table 检查像读顶层一样读 `fields`，因为父智能体读到的就是被提升到顶层的它。 |
| [`ledger.py`](./ledger.py) | 把类型化的 Engine 事件写进只追加的 Action Ledger，写入时遮蔽声明过的 secret。往回读时，它把 group 归约成 provider 能接受的重启历史，并给崩溃时没拿到结果的工具调用补上收尾。团队模式下它还把模型用量计到 session 属主头上，尽力而为：没有归属记录时只是两次读、零次写，而且计量永远不会让动作失败。即使回复的用量判定里没有计数，也会交给计量，这样回复之前那次没有得到回答就被放弃的发送仍会被记下。 |
| [`loop.py`](./loop.py) | 向后兼容的本地 `Agent` facade，也是本地进程生命周期的归属地。它把 Engine 接到模型、dispatcher、ledger、委派，以及只在某个回合真的要跑代码时才启动的常驻内核上。当 Web gateway 把它作为被委派的子 Agent 嵌入时，它还接受父 session 的工作区、一份 OS 读隔离策略和 Cell 捕获钩子；不设置时各自保持 CLI 契约——进程 cwd、历史读行为、不做捕获。它向模型声明的工具会参照当前授权姿态：一个需要审批、却没有任何已连接通道、常设允许规则、Guardian 允许名单或无人值守策略能批准的工具，不会出现在投影里（Web session 的子 Agent 因为根会话挂着通道，照旧看到全部工具）；而 catalog 和权限闸门仍然看得见它，模型硬要调用时照样拒绝并留审计。 |
| [`models.py`](./models.py) | 在 Engine 里流转、与 provider 无关的那些值：标准化后的模型回复、可变的运行状态、一次执行的 outcome，以及最终结果。 |
| [`ports.py`](./ports.py) | Engine 依赖的一组 protocol，每个都配一个不做任何事的默认实现。正是它们让 `engine.py` 不必 import 具体的模型、存储、内核和 UI 代码。 |
| [`progress_circuit.py`](./progress_circuit.py) | 通用 Agent 无进展熔断。在一个外部用户消息 epoch 内统计相同 tool+canonical args、同一文件被换窗口重读或换内容重写、连续 malformed、归一化同类 tool error、以及保守的长文本近重复。重复的成功调用分两段处理：到阈值时 Engine 先在工具结果后追加一条点名的提醒，继续重复才停止本轮。熔断器还统计上一个已执行单元之后连续的纯工具回复数，它从不触发熔断，只用来给 Engine 的“工具调用不会运行代码”提醒计时，一段连续回复只提醒一次。它还统计连续几条回复的工具结果带有“承诺单元却没发”提醒；连续第二条之后，Engine 的下一次模型调用只提供 `run_cell` 一个工具。会话是否用过 `run_cell` 是唯一不限于本 epoch 的事实，从整条分支恢复。同样的提醒还按“上一个已执行单元之后”累计（中间的纯文字回复不清零），第五次即停止本轮。被拒绝的 `finalize_response` 按单调用原生批次计数；被接受的 finalize 从不被观察。阈值由服务端固定。唯一持久权威是 Action Ledger；`RunState.metadata` 只是本进程缓存。触发后 `stop_reason=no_progress` 并携带闭集 `progress_reason`，绝不推断 completed。 |
| [`task_modes.py`](./task_modes.py) | 这一轮是哪一类任务——`analysis_run`（默认，也是历史行为）、`reusable_pipeline`、`codebase_change`——以及随之注入的 per-turn prompt 片段。显式选择（Web 请求体的 `task_mode`、`openai4s run --mode`）永远优先，无法识别的值直接抛错而不是悄悄退回自动判定，否则这道门就退化成了建议。自动判定刻意保守：一个模式需要同时命中*目标*信号与*动作*信号，中英双语、全部按词边界匹配；只命中一个只是话题词而非工程化请求，仍留在 `analysis_run`——误判成代码类模式会向本来没有源码证据的一轮索要 source/entry-point/test 证据，把诚实的完成挡回去。片段挂在 user message 上（system prompt 每个会话只播种一次），并自带一段作用域限定的覆盖说明来接管“工作目录只放交付物”那条规则，因为在这两个模式里源码文件本身就是交付物。 |
| [`runtime.py`](./runtime.py) | 这些 port 在本地的那一侧。阻塞式 LLM 客户端、上下文压缩、原生工具、Python/R Cell 执行、CLI transcript 投影，以及把完成信号读回来——每样一个适配器，而 Engine 一个都不直接看见。它同时决定一次 Cell 结果最多能花掉模型多少上下文：observation 的每一段都有上限，超限的那一段只留预览，全文溢写到一个工作区**相对**路径的内容引用上，Agent 可以自己去打开。之所以是相对路径：绝对路径会把 `$HOME` 泄进上下文，还会让渲染出来的 observation 长度取决于数据目录恰好落在哪儿。模型适配器还把取消一路交到传输层，于是限流退避重试期间就能停下来，而不是等整个重试预算耗完才停。执行证据也是在这里计数的——只算分发后报告 ok 的调用和真正跑过的 Cell，从不算只是声明、被拒绝或被权限否决的；带 `writes_files` 的原生工具会被 Web 捕获钩子前后包住，让它写的文件在正确的 frame 下变成 Artifact；可选的团队模式配额闸门也在这里，在 provider 请求发出之前就能拒绝它。 |

## 扩展与验证契约

- 新增动作类型必须同时经过 `actions.py`、类型化的 model 与 event，以及本地和 Web 两套组合。路由顺序必须保持确定。
- 保持 `engine.py` 不依赖具体的 provider、内核、Store 和 Gateway。
- ledger 里每一个 provider 工具调用都必须配着它的结果，崩溃后为闭合 group 而合成的结果也算在内。
- 改动路由、完成、压缩或委派之后，重跑 Agent 测试；改动执行协议时，内核测试也要一起跑。
