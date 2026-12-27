# frontend/src/features/sessions

[English](README.md)

F-13 仪表盘 / 项目 / 会话。分页与排序是纯函数。窗口契约名（`fetchAllMessages`、`fetchOlderMessages`、`fetchRecentMessages`、`openConversation`、`renderMessageRefChips`、`renderComposerRefChips`）由本模块赋值。能力判定走 `compat/stub.ts` 的 `isReady`——本目录不 import `window-exports.ts`。

## 文件

| 文件 | 职责 |
| --- | --- |
| [`actions.ts`](actions.ts) | 会话菜单、导入导出、标题、取消。app.js:7411-7793。会话选项菜单里有运行环境选择（`notebook/envmenu.ts`）。 G-37：会话菜单的“置顶 / 取消置顶”。 R1-UIC-13：对子智能体的帧，上下文用量对话框不读取 `/context`。 当前会话删除成功后立刻离开，不等列表重新读完；别的会话为什么没能删除，用提示框说明，因为状态行属于当前会话。 条目 2：「导出会话包」下面的「导出会话包（含全部记忆）」请求 `?memories=all`。 |
| [`api.ts`](api.ts) | `API`、`ApiError`、`api()`、`apiErrorText`。app.js:84-119。 |
| [`binds.ts`](binds.ts) | 迟绑定，避免 dashboard 与 conversation 互相 import。 |
| [`boot.ts`](boot.ts) | window 导出、`setLoadSessionsImpl`、工作台点击接线。Shell 的事件立即绑定，但首个视图要等语言分块加载完成（或加载失败、或超过 `I18N_ROUTE_WAIT_MS`）才路由：仪表盘列表、侧栏和打开的会话经 `t()` 渲染，字典到达后不会重绘。若等待超时，这些列表（仪表盘、侧栏、空会话）会在字典真正到达时重绘一次。切换语言时（app.js `rerenderI18n`）用已有数据重绘仪表盘列表、项目菜单、侧栏、未命名标题、空会话（会话不存在时的视图由 `messages/open.ts` 重绘）、输入框占位符（运行中的回合保留排队文案）、排队条、转录中的文件条和右侧面板，不发新请求。 断开的连接恢复后，重新读取列表，并询问当前会话是否还在（`leaveIfGone`）、它打开的是哪个分支（`followBranch`）。 G-38：绑定阅读游标（`bindReadCursor`）。 G-42：启动通知（`bootNotifications`）；G-37：读取置顶。 |
| [`boot.i18n-gate.test.ts`](boot.i18n-gate.test.ts) | 字典加载前事件已绑定，首次路由等待字典；语言分块加载失败或卡住时仍会路由；等待超时后才到达的字典会重绘列表（仅此情形）。只有真正切换语言时，才会用已有数据重绘列表；回合运行中切换语言时输入框保留排队占位符；会话不存在的视图不受切换语言时的重绘影响。断开的连接恢复后，会重新读取列表，并询问当前会话和它的分支。 |
| [`branches.test.ts`](branches.test.ts) | 列出所有分支、当前分支有标记且不可点；点其他分支走激活流程；没有检查点的分支不可选；只有主线或投影属于其他会话时不显示。 |
| [`branches.ts`](branches.ts) | M-73：当打开的会话除主线外还有分支时，在侧栏的会话行下列出它们（数据来自工作台已读取的 `branchState`）：标出当前分支，点击其他分支会经过 Timeline 里需确认的 `activateSessionBranch` 切换。既不是当前分支、也不是主线的分支还有一个删除按钮：`deleteSessionBranch` 先用应用内的 `askConfirm` 确认，再发送 `DELETE /frames/{id}/branches/{branch_id}`，然后重新读取分支列表（负责人决定 24）。在 `renderSessions` 之后、以及分支投影或打开的会话变化时重绘（`watchSessionBranches`，由 `boot.ts` 安装）。 |
| [`chrome.test.ts`](chrome.test.ts) | hint 错误前缀（`错误：` / `Error: `），不新增 i18n 键；`reportFailure` 把失败的「发起即不管」操作显示为错误提示；`watchCoveredHint` 在停靠栏里重复状态行，点它的 × 两处一起清掉；断线重连后把状态行原来的内容或停止内核的结果放回去；如果停的是本会话且已确认，而页面仍认为有回合在运行，就先不放回停止的结果：如果那是被停的回合，等它结束时再放回；如果是刚从这里发出的新消息，就不再放回；断线只由横幅播报；没有别的内容时，状态行回到当前会话本身要说的内容；`watchActivateKeys` 只观察右侧标签栏、文件面板和对话里的产物卡片条，而不是整个 body；菜单的 ↑/↓/Home/End，以及 Esc 或选中某项后焦点回到打开它的按钮（SYNC-9/10）。切换分支后的重新读取会保留和不保留状态行上的哪些内容、这样的一行由什么撤掉、说明「正在进行」的一行结束后放回什么、拒绝的原因写在哪里，以及很长的文件名会换行。 |
| [`chrome.ts`](chrome.ts) | `hint`（不带文字时，状态行回到当前会话本身要说的内容：在等你批准或回答、有什么事正在进行、刚才停止内核的结果，或正在运行）、`watchCoveredHint`（窗口宽度不超过 900 px 时停靠栏会盖住状态行，所以在停靠栏底部再显示一次）、`reportFailure`（「发起即不管」操作的失败处理）、断连横幅（`watchDisconnect`，断开的连接恢复时也会通知）、`openMenu` 的 Esc/`role=menu`（↑/↓/Home/End 在菜单项间移动，Esc 或选中后焦点回到打开它的按钮）、键盘激活（只观察会插入可激活节点的容器）。用 `hintThroughReread` 写的一行在切换分支后重新读取对话时会保留（`keepLastingHint`，由 `messages/open.ts` 询问）；状态行一写别的内容、它说的情况不再成立，或同类的下一个操作开始时（`dropHint`），它就结束；`hintMeanwhile` 说明某件事正在进行，直到它结束，中间写过别的内容也会再回来；结束后把被它盖住的、要保留的一行或错误放回去；`hintRefusal` 用这样的一行说明某个操作为什么被拒绝，看不到状态行时（首页，或窄窗口里侧栏打开时）改用提示框。 |
| [`compute.ts`](compute.ts) | 会话在哪里运行（M3b-6）：会话标题栏的徽标（写明尚未满足的就绪条件）、内核状态丢失横幅（INV-11），以及「运行位置」对话框。app.js:8375-8517。 |
| [`compute.test.ts`](compute.test.ts) | 集群会话的徽标写明它在等什么，本地会话没有徽标；内核状态丢失会一直提示到用户确认，再次丢失会再次提示；已切走的会话不会被绘制；「运行位置」列出本机与已配置的规格，并请求所选的那一个。 |
| [`conversation.ts`](conversation.ts) | `newSession`、`routeInitialView`。`openConversation`（F-10）与 `resumeWatch`（F-11）改为 re-export，不再保留本车道的副本。 |
| [`conversation.identity.test.ts`](conversation.identity.test.ts) | 断言这些 re-export 与拥有车道装上的是同一个函数对象。 |
| [`conversation.newsession.test.ts`](conversation.newsession.test.ts) | `newSession` 在发布新 id 之前先释放上一个对话（取消订阅、Notebook 缓存）；共享路径只在对话真正打开后才 resolve；只有 `reuseEmpty` 请求才会让服务器复用未使用的会话。 |
| [`actions.menu.test.ts`](actions.menu.test.ts) | M-9：「+」菜单只负责附加或选择文件；请求审核、另存为技能、上下文用量在当前会话的会话菜单里。菜单项都接到真实实现：「存为技能」以当前对话为种子打开设置里的技能编辑器，「运行位置」打开运行位置对话框，项目研究视图的时间线把各会话的动作组画成卡片，上下文用量卡片用当前语言标注。「另存为技能」读取执行日志，用真正跑过的单元（跳过失败的尝试）生成 Procedure，并附上其中函数的 kernel.py 草稿（M-84）。 |
| [`actions.memories.test.ts`](actions.memories.test.ts) | 条目 2：普通会话的菜单保留「导出会话包」，并紧接着提供「导出会话包（含全部记忆）」，附一行说明它多带了什么；前者导出默认会话包，后者请求全部记忆的文本。 |
| [`actions.r1.test.ts`](actions.r1.test.ts) | R1-UIC-1：在子智能体的只读页面上，顶栏的会话菜单只提供「导出为 Markdown」和「下载产物」；普通会话保留完整菜单。 |
| [`actions.directory.test.ts`](actions.directory.test.ts) | 会话菜单操作让侧栏目录保持真实：「新建文件夹并移入」建的文件夹会被列出，而不是被缓存的文件夹列表挡掉；删除当前会话后不等列表重新读完就离开，即使读取失败也不会重新打开被删的会话，期间打开的页面也不会被换掉。 |
| [`actions.cancel.test.ts`](actions.cancel.test.ts) | 取消回执只有在它命名的执行仍是本客户端正在运行的那个时，才切换到「正在停止…」。 |
| [`dashboard.ts`](dashboard.ts) | 首页列表、项目搜索 / 加载更多 / 重试、示例 CTA 轮询绑视图生命周期，以及仪表盘唯一的 4 秒轮询，其他功能经 `onDashPoll` 搭载。 「运行中」（卡片、页眉计数和项目徽标）有自己的读取：`/frames?running=1`，按每页 50 条最多走 4 页（超出时显示「N+」）；「最近会话」读历史页 `/frames?limit=50`。运行读取成功过一次之后，什么在运行只以它为准（P1-1）。轮询只读运行列表，只有运行集合变化或历史上次读取失败时才重读历史。每次读取都有 10 秒期限、请求令牌和在途保护：失败时保留上次确认的列表，提示确认时间并提供重试；被取代的读取或离开视图后到达的响应会被丢弃；列表只有在读取成功后才会显示为空。等待审批、又没有「需要处理」卡片的运行卡片显示待批准徽标。 每个会话只列一次：等你决定的只在「需要处理」里，运行中的只在「运行中」卡片里，其余在「最近会话」（其他会话都在上方时会说明，而不是显示「还没有会话」）；运行中卡片的副标题是项目名，任务摘要只在比标题多说了内容时才显示。示例分析会保留一条状态提示（运行中，之后是已完成或「6 个单元中有 N 个没有完成」，来自 `/example/session` 的 `result`），带打开会话的按钮；示例按钮是有样式的主按钮。 G-35：页头的 `#dash-waiting-count`（`waitingFrameIds`：每张待处理卡片的会话加上等待批准的运行中会话，各计一次）。 |
| [`dashboard.sessions.test.ts`](dashboard.sessions.test.ts) | 仪表盘轮询用一个定时器驱动「运行中」卡片和所有搭载者，启动时立即读取一次。仪表盘的会话列表与示例 CTA：`/frames` 读取失败时如实提示并提供重试，保留上次读到的行，而不是显示没有会话并推荐示例；无论有多少次重绘与它的首次状态读取竞争，CTA 的状态轮询都只跑一份，离开仪表盘之后也不会再启动。 等待审批的会话只出现在「需要处理」，运行中的只出现在「运行中」；「最近会话」会说明会话都在上方，而不是提供示例；运行中卡片的副标题不重复标题；示例分析的状态提示跟随运行，并说明有几个单元没有完成。 种子示例项目的名称和标签跟随界面语言。 「运行中」有自己的读取（P1-1）：历史页里没有的运行会话也只列一次并计入计数，历史行里过期的运行标记以运行列表为准；轮询只读运行列表，只有运行集合变化时才重读历史；审批去重在两次读取之间依然成立，没有「需要处理」卡片的运行卡片显示待批准徽标；刷新失败时保留上次的列表并提示、提供重试，首次加载失败时如实说明，只有读取成功后才显示为空，格式不对的响应算作失败；分页最多走 4 页并显示「N+」；两次重叠加载以较新的为准；导航或离开之后到达的响应被丢弃；在假定时器下读取到期即失败，在途期间轮询不再发读取。 G-35：等你处理的数量按会话各计一次，为零时隐藏。 |
| [`doc-title.ts`](doc-title.ts) | SYNC-18：打开会话时 `document.title` 为 `<会话> · <项目> — OpenAI4S`，回合运行中前面加 `⏳ `（等待批准时沿用 `messages/approval.ts` 的「（待批准）」前缀），其他时候为 `OpenAI4S`。会话名超过 40 个字符（自动标题到来之前它就是整条首条消息）时截断并加「…」（VIEW-4）。 |
| [`doc-title.test.ts`](doc-title.test.ts) | 各状态下的标题：首页、会话加项目、改名、运行中、待批准。 |
| [`hero.ts`](hero.ts) | G-36：列表确认已有会话后，欢迎区收起为一行操作按钮（`.dash-hero.compact`），首屏留给待处理、项目和最近会话；是否有会话只为让刷新时直接收起，记在有保护的浏览器存储里。 |
| [`hero.test.ts`](hero.test.ts) | 没有会话时欢迎区展开，有会话时收起，刷新后直接收起，读取失败不会重新展开，浏览器存储不可用时照常工作。 |
| [`dom.ts`](dom.ts) | `$` / `el` / `ago` / `navURL` / composer 辅助；`FRAME_ROUTE` / `PROJECT_ROUTE` / `routesToWorkspace` 由 `routeInitialView` 与 Shell 首帧共用。`setTitle` 从静态 `data-i18n-val` 标签手中接管 `#conv-title`，并按 `displayWidth` 设宽度：一个汉字按两个拉丁字符计（VIEW-4）；`clipTitle` 截短浏览器标签页上的会话名。 `ago` 使用共享的、随界面语言变化的相对时间（`chrome/dom.ts`）。 |
| [`icon.ts`](icon.ts) | 本车道菜单、行和 `[data-icon]` 标记用的 `icon` / `iconEl` / `paintIcons`。图形路径取自共享的 `icons/paths.ts` 表。 |
| [`imported.ts`](imported.ts) | M-66：当打开的会话是被隔离的导入副本（读 `/kernel` 状态，再跟随 Recovery 动作）时，在对话上方显示“只读副本”横幅，并可打开 Recovery 面板里需确认的「全新重启」；输入框和发送按钮被禁用并说明原因，切到其他会话时恢复；没有消息的副本显示只读说明，而不是「开始新的分析」的示例卡片。由 `boot.ts` 安装。 |
| [`subagent.ts`](subagent.ts) | H-74：当打开的帧是被委派的子智能体（`GET /frames/{id}/subagent` 返回 200）时，用它自己的只读页面代替空白的“开始新的分析”：横幅写出父会话并带“返回父会话”，下面是任务书、结果、它运行的 Cell、转发给它的步骤和它的文件（点开在查看器里打开）。页面显示期间输入框、发送按钮和标题都不可用，页面标题是子智能体的名字而不是它的角色；其他帧保持原来的视图。R1-UIC-1：附件、会话选项、语音输入、发送菜单和模型选择也都不可用，拖到输入框上的文件会被拒收，顶栏的会话菜单只提供导出（`subagentPageShown`）。由 `boot.ts` 安装；中英文文案在它自己的表里。 R1-UIC-6：不再每打开一个会话就请求子智能体页面（根会话回答 404，每次都在控制台记一条错误）：会话列表里显示为根会话的（`knownRoot`，没有 `parent_frame_id`）不再请求；列表读取期间先等待；其他会话先读一次 `GET /frames/{id}`，只有带父会话的才请求页面，每次打开最多一次。 R1-UIC-8：“返回父会话”（`backToParent`）落在启动这个子智能体的委派卡片上（`delegationCardFor`：屏幕上子任务里含这个会话的委派步骤），在父会话自己滚到末尾的那一帧之后，通过 `revealInTranscript` 定位。 R1-UIC-13：父帧判断改用 `frameKind.ts` 的读取，与工作台共用。 R1-UIC-14：结果部分说明一次子智能体结束时停止了几个后台任务（`result.background_stopped`）。 R1-UIC-17：与页面一起读取一次子会话的 `GET /frames/{id}/execution-log`；每个单元下方（折叠区之外）列出它写出的文件，与 `execution/wrote.ts` 的做法相同（已保存的文件打开对应的版本，未保存的显示为普通文字并加以说明），按 `cell_index` 对应；读不到执行日志时什么也不加。 |
| [`subagent.css`](subagent.css) | 子智能体页面的样式；页面显示期间隐藏 `#messages`（空会话视图）。 |
| [`subagent.test.ts`](subagent.test.ts) | 子帧显示任务书、结果、Cell 和文件，并写出父会话；输入框、发送和标题只读，“返回父会话”打开父会话；普通会话不受影响，从子帧回来后一切恢复；页面有中文文案。 |
| [`subagent.r1.test.ts`](subagent.r1.test.ts) | R1-UIC-1：在子智能体页面上，附件、会话选项、语音输入、发送菜单和模型选择都不可用（有东西把其中一个重新启用时会再锁上），拖到输入框上的文件被拒收；回到普通会话后全部恢复。 |
| [`subagent.probe.r1.test.ts`](subagent.probe.r1.test.ts) | R1-UIC-6：列表里显示为根会话的不发请求；子智能体每次打开只请求一次，列表刷新不会再请求；深链接会等列表读完；列表里还没有的新会话只读会话本身，不请求页面。 |
| [`frameKind.ts`](frameKind.ts) | R1-UIC-13：判断一个帧是子智能体的（子帧）还是会话的根帧：会话列表里列出的是根帧，其他帧读一次 `GET /frames/{id}`，结果保留。`ROOT_ONLY_VIEWS` 列出子帧会返回 `404 not_a_session_root` 的视图（branches、context、security、delegations）。`childFrameIfAsked` 让工作台等待已经开始的读取，而不自己发起读取。 |
| [`frameKind.r1.test.ts`](frameKind.r1.test.ts) | R1-UIC-13：对子帧，工作台不读取这四个只属于根帧的视图（子帧判断仍在进行时也一样），对根帧四个都读取；在子智能体页面上，上下文用量对话框不读取 `/context`。 |
| [`subagent.bgstopped.r1.test.ts`](subagent.bgstopped.r1.test.ts) | R1-UIC-14：子结果的 `background_stopped` 在委派卡片的详情里和子智能体页面上（只出现一次）显示为“已结束，并停止了它启动的 N 个后台任务”（英文同理）；字段缺失、为空或不是列表时什么也不显示。 |
| [`subagent.wrote.r1.test.ts`](subagent.wrote.r1.test.ts) | R1-UIC-17：页面和执行日志各读取一次；“写出：”一行紧跟写出这些文件的单元，已保存的文件打开对应的版本，未保存的是普通文字并加以说明；页面级的文件列表不变；没有执行日志时页面与之前相同。 |
| [`subagent.back.r1.test.ts`](subagent.back.r1.test.ts) | R1-UIC-8：返回按钮打开父会话并落在启动这个子智能体的卡片上（展开回合过程、卡片居中并闪烁、停止跟随末尾）；能找到并行委派中的这个子智能体，不在屏幕上的卡片不算；打开落到别处或没有父会话时不再做别的。 |
| [`imported.test.ts`](imported.test.ts) | 隔离的副本显示横幅并禁用输入框；普通会话不受影响；切到下一个普通会话时恢复输入框；已不在打开状态的会话的迟到结果被忽略。 |
| [`index.ts`](index.ts) | 对外 re-export；import 时挂 window 名字。 |
| [`lane.ts`](lane.ts) | 用 `isReady` 包一层，调用后续车道的 window 名字。 |
| [`load.ts`](load.ts) | `loadSessions` 游标走页；`loadProjects` keyset 分页（不发 `offset`），项目目录与仪表盘搜索各自分页；文件夹、`renderSessions`。 G-37：`renderSessions` 先画“已置顶”分组，文件夹和日期分组不再重复置顶的会话。 `markDeleting`：正在删除的会话，它那一行显示为忙碌并写明正在删除，期间列表重绘也不会丢。 |
| [`dashboard.projects.test.ts`](dashboard.projects.test.ts) | 非整页加载的重绘之后项目卡片显示什么，以及项目目录里存着什么。运行中徽标依据仪表盘最近读到的运行列表（`running=1`）标注，所以历史页里没有的运行会话照样计入，历史行里过期的运行标记则不计——包含 4 秒轮询取到的那批，否则重绘会在刚被该轮询清空的「运行中」卡片旁边画出「1 running」。搜索有自己的结果页，从不替换页眉、切换器和各处标签所读的目录，所以被搜索框筛掉的项目在「最近」里仍显示名称；目录刷新失败时保留原目录；从项目行打开项目失败时会提示。 |
| [`deleted.ts`](deleted.ts) | SYNC-17：离开在另一个标签页或窗口里被删除的会话。收到 `session_status` `deleted` 目录事件时从列表里去掉这一行，并立刻换成「会话不存在」视图（不必再去询问），输入框被禁用但内容保留，提示行说明它已在别处删除。`deletion.ts` 会标记本标签页自己发起的删除（会话，或连同会话一起删除的项目），免得把自己的删除事件说成是别处删的。这时没有打开任何会话。项目可能也已不在，所以服务端确认它还在之后，才显示返回项目的按钮。团队成员只是再也找不到该会话时，不会说它已被删除：可能是所有者把它设为了私有。 |
| [`deleted.test.ts`](deleted.test.ts) | 当前打开的会话在别处被删除时会带着提示离开；别的会话被删、或本标签页自己删除（包括删除整个项目）时不会；用户已切走后不再弹出提示；团队成员只是再也找不到该会话时也不弹出。 |
| [`deletion.ts`](deletion.ts) | 发送会话、分支或项目的删除请求（`sendDeletion`）。删除不会停止远程任务，所以还有任务可能在运行时（`409 remote_jobs_running`），或服务端无法确认时（`503 compute_record_unavailable`），服务端会拒绝删除。这时再问一次：有几个任务、在哪些会话和分支上，它们会继续运行并计费，以及怎样停止它们。只有回答“仍然删除”才发送留下任务的请求。它还负责标记本标签页自己发起的会话或项目删除（见 `deleted.ts`），但提问期间不算；删除期间在该会话的那一行上写明正在删除，如果删的是当前打开的会话且超过一秒，状态行上也会说明；本地历史存不进项目文件夹时说明原因和办法（`deletionRefusalText`）。请求失败但删除事件已经收到，说明删除成功，只是答复丢了。 |
| [`deletion.test.ts`](deletion.test.ts) | 三种删除的第二次询问，中英文都有：选“保留”时一切不变，选“仍然删除”时发送 `?leave_remote_jobs=1`，没有任务或因其他原因被拒绝时不问；提问期间，别的窗口删除同一个会话仍会提示。较慢的删除不接受第二次删除；本地历史存不进去的会话会说明怎样仍然删除。 |
| [`deletion.page.test.ts`](deletion.page.test.ts) | 用真实的列表、状态行和视图检查页面怎样显示删除：每个正在删除的会话的那一行（置顶的、文件夹里的、同时删除几个、列表重绘之后）；当前会话的状态行不受别的会话被删除的影响；拒绝的原因写在哪里、何时撤掉；答复丢失的删除；另一个窗口删除当前会话时：立刻离开，页面上的操作不再作用到它，已输入的内容保留，视图随语言切换，也不给出返回已删除项目的入口；连接中断期间被删除、没有再收到通知时也一样。 |
| [`load.folders.test.ts`](load.folders.test.ts) | 服务端拒绝的文件夹重命名或删除（通常是 `404`，即文件夹已在另一个标签页被删除）会被报告出来，并且两个列表照样重新读取，让过期的那一行从侧栏消失。此前这个拒绝在重新读取之前就被吞掉，于是那一行一直留着，菜单项点了也没有任何反应。 |
| [`load.render.test.ts`](load.render.test.ts) | 一次会话读取只重建侧栏两次（加载状态，以及两个列表都就绪之后），不会再因它带动的文件夹读取多重建一次。打开着一个尚未列出的会话时，空列表说明它会在第一条消息后出现，而不是「还没有会话」（ONB-5）。 |
| [`load.replace.test.ts`](load.replace.test.ts) | 防抖搜索还在等回复时点击「加载更多」会被拒绝：此前它会拿到更新的代号却带着**旧**查询和旧游标发请求，搜索回复因此被当作过期丢弃，旧筛选的第二页落在了新输入的搜索框下面。 |
| [`load.projects.test.ts`](load.projects.test.ts) | 项目列表查询串不含 `offset`；合并/去重；空态 / 重试 / 加载更多的视图状态。 |
| [`messages.ts`](messages.ts) | `fetchRecentMessages` / `fetchOlderMessages` / `fetchAllMessages` / 更早消息条。 |
| [`package.ts`](package.ts) | 会话包导入对话框（文件、校验、校验结果、导入，然后打开会话或给出导入器拒绝的原因；TEAM-20），以及会话包 / 产物 zip 的导出：先取回字节，被拒绝时显示原因，完成时说明保存了什么（TEAM-13）。`flash` 是会自动消失的状态行，到时间时即使被「正在进行」的一行盖住也一样；错误以函数形式交给它，所以那一行随界面语言变化。 条目 2：会话包导出接收 `allMemories`，它会加上 `?memories=all`。 |
| [`package.test.ts`](package.test.ts) | 导入被拒绝时在对话框里显示（而不只写进隐藏的输入框提示），校验失败不会导入，校验通过则打开会话；导出会话包报告大小，409 会被报告而不是被下载；只有要求全部记忆的文本时才发送 `?memories=all`（条目 2）。 |
| [`markdown-export.ts`](markdown-export.ts) | “导出为 Markdown”（TEAM-12）：每个回合一节，按日志行的时间（`started_at`：单元开始的时间，后台任务则是结束的时间）附上每个单元的源码和截断后的输出，每个单元保存的图片以 data URI 内嵌在它下面，站内链接只保留文字。图片取执行日志为该单元和文件记下的确切版本，经 `/artifacts/versions/{id}` 读取，从不取产物的当前文件；版本不确定、副本缺失、暂时读不出来，或超过单张图片或一次导出的上限时，用一句话说明是哪一种。每张图在一个单元里只放一次，用产物现在的名称；标题下有一行说明它可能与代码里的名称不同；代码里的名称日志不认识、而同一单元又有图记在别的名称下时，写明可能就是那一张。没有图片扩展名的已绑定文件，在其产物现在是图片、或既没有类型也没有扩展名（“Fig.1A”里的图号不算扩展名）时才读取，并以该版本自己的字节判断是不是图片；类型不明的文件因大小上限没有读取时，文档里有它的另一个版本就在单元下写明原因，否则只在末尾列出文件名。读取以 15 秒没有新字节为限，不限制总时长。`executionCells` 拒绝没有可读单元列表的日志；没有任何可见单元被确认保存过的图片，`listedArtifacts` 只列出文件名。H-10：审核跟进行（REST 的 `review_followup`）导出为“自动审核”一节，只有标签行和发现，从不导出提示原文。 R1-UIC-7：发现说明的后续各行缩进在它的列表项下，行首的 Markdown 标记（`#`、`-`、`1.`、`---`、代码围栏、`>` 等）被转义，保持为文字（以前一个代码围栏会吞掉导出的剩余部分）；标题合为一行；严重程度用“溯源 → 审核”里的词（高/中/低，英文 High/Medium/Low），不认识的值原样保留。 |
| [`markdown-export.test.ts`](markdown-export.test.ts) | 每个回合一个标题、代码与输出按顺序且不含完成调用、按服务端的 `started_at` 把单元放进自己那一轮、图片内嵌在其单元下且不留 `/api/` 链接、长输出被截断、只内嵌图片，并按文档顺序计入预算，一个单元有很多图时不逐对比较。 |
| [`markdown-export.h10.test.ts`](markdown-export.h10.test.ts) | H-10：审核跟进行在两种界面语言下都导出为自动审核一节（标签行，以及带严重程度、标题和说明的发现），没有协议词，也没有用户标题；H-10 之前存的行只显示标签行；看起来相似的用户消息仍是用户自己的。 |
| [`markdown-export.r1.test.ts`](markdown-export.r1.test.ts) | R1-UIC-7：多行的发现（空行、标题、列表项、有序项、分隔线、代码围栏、引用）留在自己的列表项里，导出只有它自己的标题；两种语言下严重程度都是审核卡片上的词；不认识的严重程度原样保留。 |
| [`paging.test.ts`](paging.test.ts) | 分页常量、会话排序、走页/去重、仪表盘过滤。 |
| [`picker.ts`](picker.ts) | G-41：输入框 `#` 选择器的条目：先列本项目的会话（侧栏列表），再列其他项目的会话（一次 `/frames?limit=50` 读取，缓存一分钟；`otherProjectSessions` 最多等 1.5 秒），每条带项目名、最近活动时间和状态（`sessionStateLabel`）。 |
| [`picker.test.ts`](picker.test.ts) | 按项目分组并带项目、时间和状态；一分钟最多读一次；读取失败或太慢时不列其他项目；分组标题不影响高亮行。 |
| [`paging.ts`](paging.ts) | `MESSAGE_PAGE_SIZE=300`、`SESSION_MAX_PAGES=50`、排序/走页/过滤。 |
| [`pins.ts`](pins.ts) | G-37：置顶会话（`GET/PUT/DELETE /session-pins`）、`pinnedForSidebar`（当前项目有实时行时用实时行）、会话菜单“置顶 / 取消置顶”的文案。 |
| [`pins.test.ts`](pins.test.ts) | 通过守护进程读取和修改、读取失败保留已有行、优先用实时行、“已置顶”分组在侧栏顶部且只出现一次、空项目也显示。 |
| [`navigation.ts`](navigation.ts) | 视图代际与同步的目录清理。刻意不承担列表读取归属：列表读取以所属项目为界。 |
| [`notify.ts`](notify.ts) | G-42：标签页隐藏时，当前会话一轮完成、等待批准或提问（`noteQuestionAsked`，由 send/handlers.ts 调用）会弹出系统通知（Notification API，只在设置里点击时请求权限）、播放 Web Audio 提示音，并在标签页图标上显示圆点直到回到该标签页；三个开关存在有保护的浏览器存储里（角标默认开，其余默认关）。 |
| [`notify.test.ts`](notify.test.ts) | 默认值和存储不可用、只在开关处请求权限且被拒后保持关闭、页面可见时不提醒、隐藏时角标/提示音/通知、一轮完成/等待批准/每个问题一次的触发，以及回到标签页后清除角标。 |
| [`copy.ts`](copy.ts) | 目录读取失败与重试、操作失败提示、输入框菜单标签（上下文用量、审阅中、开/关）、分享对话框、本地项目文件夹和本地历史标签、项目活动记录视图（`projectActivityCopy`）、侧栏删除分支（`branchDeleteCopy`）、正在删除的会话那一行上的字，以及删除时要不要留下远程任务的询问（`jobsLeftCopy`）的双语文案。 `dashCopy` 存放首页示例分析状态提示和「会话都在上方」这一行。 `displayProjectName`：种子示例项目在保持原名「Example project」时按界面语言显示。 |
| [`load.navigation.test.ts`](load.navigation.test.ts) | 会话/文件夹/分页乱序、按项目划分的读取归属、读取失败及自动打开归属。 |
| [`actions.export.test.ts`](actions.export.test.ts) | Markdown 导出要求读取成功及结构有效，并固定会话标题。对下载的文件解码核对：两个单元保存同名文件、同时又写出第三版时，各自显示自己的版本；不请求产物的当前文件；同一版本只请求一次，读取失败时也一样；每种缺图原因都有中英文说明。日志里的名称与代码不同、是没有扩展名的标题（记录为图片或没有类型），或同一版本有两个名称时，图只放一次，也不说成版本不明；以这样的标题另存两次的图，每个版本都会显示或写明原因；这样命名的表格不会被当成图，大到没有读取时也一样。 |
| [`projects.navigation.test.ts`](projects.navigation.test.ts) | 已过期的项目导航不能覆盖当前会话及会话/文件夹列表；菜单筛选会取消待处理的项目打开（包含 A→B→A 重复筛选），该次打开随即把视图交还——重新加载被它在入口处退役了读取的那个会话；若工作区已显示而没有会话，则打开菜单所选的项目；当前导航将所有权交给其会话。列表读取以所属项目为界，而不是视图代际：同一项目的刷新即使被打开会话或回到 Home 抢先，也照样生效。没有列出任何会话的项目会请求复用未使用的会话。 |
| [`share.test.ts`](share.test.ts) | 只有剪贴板确认写入后，复制才提示“已复制”；写入被拒绝时如实报告失败，并选中链接以便手动复制。中转服务器未连接时，在链接上方（以及创建之前）说明并附最近的错误；毫秒时间戳的 `expires_at` 按日期显示；显示快照的条目数；撤销在对话框内确认，不用 `confirm()`。 |
| [`sessionOptions.h59.test.ts`](sessionOptions.h59.test.ts) | H-59：会话选项菜单里的记忆、专家和计算环境各占一行，都只作用于本会话：记忆是开关，修改本会话的 `memory_enabled`；专家打开一个逐个打勾的选择菜单，修改本会话的 `specialists`；计算环境打开本会话的运行位置对话框。三者都不再打开设置页，只有一个齿轮项通往设置；设置里关闭了记忆时，记忆一行会说明并打开设置的记忆页，而不是给出一个打不开记忆的开关。 |
| [`share.ts`](share.ts) | 分享对话框：创建、复制、更新或撤销会话的只读链接。app.js:7560-7697。显示中转隧道是否连接（打开期间每 4 秒重读）、快照发布了什么，更新后对话框保持打开。 |
| [`skill-draft.test.ts`](skill-draft.test.ts) | 步骤说明、哪些尝试算数、函数提取（含装饰器，后定义的覆盖先定义的）、按保留步骤生成的正文、一步不留时的通用回退，以及代码里含有围栏的情形。 |
| [`skill-draft.ts`](skill-draft.ts) | M-84：用会话执行过的单元「另存为技能」。每个单元最新一次成功的尝试成为 Procedure 的一步（一句说明取自第一行注释，否则取它写出的文件，再附上代码）；保留步骤中的顶层 Python 函数放进 SKILL.md 的「kernel.py (draft)」一节——网页编辑器只保存 SKILL.md，不写任何可执行文件。`buildSkillBody` 按用户保留的步骤重建正文。 |
| [`rejections.test.ts`](rejections.test.ts) | 「发起即不管」的操作失败时会提示，而不是留下未处理的 rejection：会话行菜单、项目菜单的导入与下载项，以及会话刷新触发的仪表盘重载。 |
| [`projects.ts`](projects.ts) | 项目菜单/模态与项目活动记录视图（M-48：「项目活动记录」，活动 / 文件两个页签，经 `projectFiles` 每个文件一行并标出版本数；活动卡片：`projectTimelineCard`）、`sanitizeProjectLineage`。`renderProjMenu` 从静态 `data-i18n` 标签手中接管 `#proj-current`。打开没有列出任何会话的项目时进入其最新的未使用会话（`reuseEmpty`），而不是每次进入都再建一个空会话。在对话框的文件夹输入框里输入路径后按 Enter，或编辑后离开输入框，已打开的文件夹选择器会跳到该路径（`browseTypedProjectFolder` 记下「浏览」打开的路径，未改动就离开输入框不会撤销已点进的文件夹；ONB-6）。保存或删除被拒绝时，原因写在对话框里（`#pm-error`），因为对话框会盖住状态行；表单同时滚到它下面的按钮。`deleteProject` 一次只发一个请求；本地历史存不进项目文件夹时，会说明怎样仍然删除；对话框在途中被关掉或改开了别的项目时，用提示框说明。 |
| [`read-cursor.ts`](read-cursor.ts) | G-38：每个会话的阅读游标（页面可见时屏幕上最后一条已保存消息），存在有保护的浏览器存储里，最多 200 个会话，只向前移动；重新打开的会话加载完历史后，`#read-cursor` 显示“你上次离开后有 N 条新消息”，并提供“跳到上次读到的位置”和“跳到我的最后一条消息”。 |
| [`read-cursor.css`](read-cursor.css) | G-38：对话上方的“N 条新消息”提示条；窄屏时换行。 |
| [`read-cursor.test.ts`](read-cursor.test.ts) | 新消息数和两个跳转、首次访问或没有新内容时不显示、游标只向前且页面隐藏时不移动、200 个会话上限和存储不可用、历史加载后显示提示条。 |
| [`run-activity.ts`](run-activity.ts) | H-87：运行卡的第二行，取代固定的“刚刚活跃”：`/frames` 行带的 `current_step`（用界面语言；单元用它自己的标题，或“正在分析 · 单元 N”），正在等待的回合在等什么，或者模型正在考虑下一步。 |
| [`run-activity.h87.test.ts`](run-activity.h87.test.ts) | H-87：步骤、有标题和只有编号的单元、还没有步骤、带步骤和不带步骤的批准、问题各自的那一行；中英文；从不显示“active now”。 |
| [`project-files.ts`](project-files.ts) | 本地源文件夹选择器与只读项目文件浏览器：子文件夹浏览、“显示隐藏文件夹”开关、限长文本预览、重试，以及避免过期读取覆盖界面的请求序号。`projectFolderErrorText` 按错误码把被拒绝的文件夹（保存或选择器）以界面语言说明。项目文件弹窗有自己的带内边距的面板，可直接在某个文件夹或文件处打开（UP-5）。 |
| [`project-history.ts`](project-history.ts) | 本地 `.openai4s/` 保存状态、立即保存、历史对话与版本、纯文本对话/代码/设置视图、文件版本下载和遗漏文件提示。继续对话前重新检查当前数据库归属，不恢复内核内存。 |
| [`project-history.test.ts`](project-history.test.ts) | 真实保存状态与失败、重试、仅有存档的对话、继续前重新检查、版本切换、安全文本/下载链接，以及过期或已关闭视图的响应。 |
| [`project-files.test.ts`](project-files.test.ts) | 显式选择文件夹、输入的路径让已打开的选择器跳转（Enter，不受输入法确认影响；编辑后离开输入框；不存在的文件夹在选择器里说明；关闭的选择器保持关闭）、新建/编辑/解除绑定持久化、嵌套文件导航、安全文本预览、读取失败与过期响应。项目切换同时打开该项目的会话；目录读取或首个会话 POST 失败时恢复原项目、源文件夹和侧栏范围，也覆盖连续切换多个项目的情况。删除项目被拒绝时，原因写在它自己的对话框里，不重复发送，保留键盘焦点，也不动别的项目的对话框。 |
| [`static-i18n-ownership.test.ts`](static-i18n-ownership.test.ts) | 代码写入会话标题或当前项目名之后，迟到的语言分块重绘和切换语言都不会把它改回“会话”/“项目”；标题输入框失焦即提交，那次重绘曾把服务端的会话名改掉。 |
| [`transcript.ts`](transcript.ts) | 输入框的 @ 引用芯片：通过 `@` 菜单钉选的文件（`autocomplete/mentions.ts`）显示为已解析并带版本号，来自其他会话也一样；其余 `@name` 按本会话的文件匹配。已存消息行的名字（`renderStored`、`addMsgActions`、`insertMessageByTime`、`renderEmptySession`、`renderMessageRefChips`）从唯一实现 `messages/list.ts` 转导出。 |
| [`transcript.test.ts`](transcript.test.ts) | 输入框引用芯片：`@` 钉选显示为已解析并给出版本号（以及来源的其他会话）；含空格的文件名只算一个芯片；钉选只在版本一致时才显示本会话那一行的校验和；未钉选的 `@name` 按本会话文件解析，解析不到则标为未解析；token 被删掉后不再显示芯片。 |
