# frontend/src/features/chrome

[English](README.md)

F-20 工作台外壳：团队面、模态焦点陷阱、⌘K palette、上传 / 麦克风、布局密度、列宽拖拽。团队模态走 `openModalEl` / `closeModalEl`（旧 IIFE 绕过了陷阱）。Palette 的 Artifact 命中按 M-03（先开会话，再 exact `version_id`）。

## 文件

| 文件 | 职责 |
| --- | --- |
| [`a11y-copy.ts`](a11y-copy.ts) | `a11yT`：面向辅助技术的全局标签（跳转链接、设置分区列表）的中英文案；`skipToContent` 让跳转链接落到当前屏幕上的视图（`#messages`，否则 `#dashboard`）并把焦点移过去（SYNC-21、SYNC-30）。 |
| [`a11y-copy.test.ts`](a11y-copy.test.ts) | 跳转链接把焦点移到当前显示的视图。 |
| [`api.ts`](api.ts) | 同源 JSON 助手（`/api/v1`、`ApiError`）。 |
| [`attachments.ts`](attachments.ts) | M-10 输入框附件条（`#composer-attachments`）：每个选中的文件是一个 chip，显示文件名、大小或状态，以及撤回用的 ×（本次上传新建的文件从会话中删除；已有文件的新版本只从附件条移除），上方一行说明这些文件随下一条消息发送。发送时取走本会话已上传完的条目，消息被拒绝则放回。 |
| [`attachments.test.ts`](attachments.test.ts) | 各状态的 chip、按输入框归属显示（首次上传的文件跟随新建的会话）、× 只删除本次上传新建的 Artifact、删除被拒时 chip 保留、上传中按 ×、发送时取走与放回。 |
| [`chrome.css`](chrome.css) | 本车道样式：palette / team / resizer / 输入框附件类名。 G-40：`.palette-foot` / `.composer-ac .ac-keys` 键位提示行和快捷键对话框。 |
| [`clipboard.test.ts`](clipboard.test.ts) | 异步 API 以方法形式调用；被拒时退回选区复制；两条路都不可用时返回 false。 |
| [`clipboard.ts`](clipboard.ts) | `copyText()`：所有复制按钮共用的剪贴板写入，只有确认写入成功才返回 `true`。 |
| [`commands.ts`](commands.ts) | G-39：`cycleDockTab`（右侧面板的下一个/上一个可见标签，跳过隐藏的实验室标签）、`mentionInComposer`（⇧↵ 把 `#会话` / `@文件` 引用到输入框，并保留文件版本）、`sessionHref` / `artifactHref` / `openInNewTab`（⌘↵ 在新标签页打开该条目的地址）。 |
| [`commands.test.ts`](commands.test.ts) | 命令面板的算力监视器和切换标签命令、⇧↵ 引用并保留版本、无法引用时退回打开、⌘↵ 在新标签页打开，以及按范围过滤结果。 |
| [`commands-copy.ts`](commands-copy.ts) | 导航命令的本地文案：文档入口（G-43）、键位提示和快捷键列表（G-40）、命令面板的新命令、结果按键和范围（G-39）。 |
| [`dialog.ts`](dialog.ts) | M-45 应用内的 `askConfirm` / `askText` / `showNotice`，取代原生 `confirm()` / `prompt()` / `alert()`：按需建一个小对话框，走共用的焦点陷阱，跟随主题和界面语言；Esc、取消和点遮罩都算“否”，危险操作的确认先聚焦“取消”，提示框和同样会自己弹出来的询问（`unasked`）把焦点放在框上而不是按钮上，没有 document 时按取消返回。 |
| [`docs.ts`](docs.ts) | G-43：`DOCS_URL`（项目文档站）和 `openDocs()`，以 `noopener,noreferrer` 在新标签页打开；侧栏底部的 `#ws-docs` 和命令面板的“文档”命令都用它。 |
| [`docs.test.ts`](docs.test.ts) | 文档在新标签页打开且不带 opener 和 referrer，是命令面板里的命令，也是侧栏底部的链接。 |
| [`dialog.test.ts`](dialog.test.ts) | 每条回答路径（确定、取消、不冒泡的 Esc、遮罩按下）、危险操作的初始焦点、文本提交与输入法回车、提示框、无 document；外加一次源码扫描，证明 `frontend/src` 里除测试外没有任何原生 `prompt()` / `confirm()` / `alert()` 调用。 |
| [`drafts.ts`](drafts.ts) | SYNC-24 输入框草稿按会话保存：切换会话时保存当前草稿（连同 `@` 引用）并换上目标会话的草稿；刷新后从 `localStorage` 的 `os-composer-drafts` 恢复（最多 50 个会话、每条 20,000 字符，所有读写都在 try/catch 中）；发送后清除；从「尚无会话」的输入框新建的会话会带上草稿（`adoptCreatedFrame` 调用 `carryDraftTo`）。当前会话已不存在时，为它输入的内容留在框里，直到打开另一个会话（`holdDraft`）。 |
| [`drafts.test.ts`](drafts.test.ts) | 新建会话不带走 A 的草稿且回到 A 能找回、刷新恢复、发送后内存与存储都清除、草稿随新建会话迁移、为已不存在的会话输入的内容、`@` 引用跟随草稿、存储被禁用、长度上限。 |
| [`dom.ts`](dom.ts) | `$` / `el` / `icon` / `ago` / `localDateTime` / `localClock` / `hint` / `grow`。`icon` 取自共享的 `icons/paths.ts` 表。 `ago` / `agoMs` 按界面语言给出相对时间（刚刚 / 3 分钟前，just now / 3m）。 |
| [`host.ts`](host.ts) | 用 `isReady` 查 window 能力。不 import `window-exports`。 G-39：命令面板引用时调用 `renderComposerRefChips`。 |
| [`index.ts`](index.ts) | `bootChrome()`：window 赋值、快捷键、绑定、`bootTeam`。每一步相互隔离，某一步抛错不会让其余绑定落空。 G-7：启动更新说明和更新提示行。 |
| [`keys.ts`](keys.ts) | G-40：选择器和命令面板能响应的按键（`pickerKeyHints`、`paletteKeyHints`），以 `<kbd>` 行显示在底部（`keyHintRow`），以及快捷键列表使用的修饰键（`modKey`：Mac 上是 ⌘，其他系统是 Ctrl）。 |
| [`keys.test.ts`](keys.test.ts) | 命令面板和输入框选择器底部的键位提示、⌘/Ctrl 判断、快捷键列表的条目，以及从命令面板打开一次、按 Esc 关闭的对话框。 |
| [`layout.test.ts`](layout.test.ts) | `os-layout` 持久化、compact/wide 类、列宽钳制、站点存储被禁用，以及某一步抛错后 `bootChrome()` 仍绑定其后各步，且不再重复绑定归 artifacts 所有的 `#files-btn`。 |
| [`layout.ts`](layout.ts) | `applyLayout` / `setLayout`。键 `os-layout`。 |
| [`mic.ts`](mic.ts) | SpeechRecognition 把口述写进 `#composer`。识别出错时显示发生了什么、该怎么办（`micErrorText`：麦克风被禁止时指向站点设置），不再直接显示原始错误码；用户自己停止（`aborted`）时不提示。为此工作台页面以 `microphone=(self)` 下发。 |
| [`mic.test.ts`](mic.test.ts) | 错误码在两种界面语言下都翻成直白的提示；`aborted` 不提示。 |
| [`modal.test.ts`](modal.test.ts) | 陷阱栈、Tab 循环、Esc、焦点恢复、团队 fallback 选择器、在遮罩上松开的拖选不会关闭弹窗，延后一帧的初始聚焦不会抢走弹窗内已获得焦点的控件，窄窗口里弹窗盖在侧边面板之上，以及本来要输入到文本框的按键不会关掉自己弹出来的提示框或询问。 |
| [`modal.ts`](modal.ts) | 逐字焦点陷阱（栈 / Tab / Esc / 恢复）。初始聚焦延后一帧等内容渲染；若焦点在此之前已进入弹窗内部，则不再改动。只有按下也发生在遮罩上时，点击遮罩才会关闭。 |
| [`palette.test.ts`](palette.test.ts) | M-03 Artifact 命中、M-47 每条结果的项目 / 会话 / 时间、stub 安全的 `isReady`、乱序 `PAL.gen`、技能目录读取失败时不缓存而是下次重试、会话打开失败被处理而不是留下未处理的 rejection、`/search` 未返回时回车作用于当前输入的查询、空查询时先列出最近的会话和本会话的文件、技能放在最后（VIEW-5）。 |
| [`palette.ts`](palette.ts) | ⌘K palette。Artifact 命中先开会话再 exact version。每条会话和文件结果都标出所属项目、会话和时间（M-47）。查询的本地命令立即显示；回车不会作用于上一次查询的列表。没有输入时先列出侧栏里最近的会话（不含当前会话）和当前会话最新的结果文件，然后是命令，最后是技能；这些不发任何请求（VIEW-5）。 G-43/G-40：“文档”和“键盘快捷键”命令；底部有键位提示。 G-39：算力监视器、右侧面板上一个/下一个标签命令；⇧↵ 把会话或文件引用到输入框，⌘↵ / Ctrl+↵ 在新标签页打开（`pickMode`，点击时同样适用）；底部开关可把搜索限定在本项目（`PAL.scope`、`inScope`）。 |
| [`queue-refusal.ts`](queue-refusal.ts) | `queueRefusalText`：用界面语言说明在会话里排队等待的请求为什么没有执行就被拒绝（409 `execution_cancelled`：停止内核或删除会话把它从队列里取消；409 `branch_changed`：会话切换到了另一个分支），其他错误返回 `""`。凡是可能显示这类请求错误的地方都先问它：内核操作、手动单元、分支与恢复操作（包括从单元或消息创建分支）、导出、分享、运行位置、安装软件包。`saysCancelled` 判断状态行上是不是正写着前一种原因；是的话，随后到达的回合结束和“内核已停止”都不会改写它。 |
| [`queue-refusal.test.ts`](queue-refusal.test.ts) | 只看错误码，不管由哪种错误对象带来；中英文案；其他错误留给调用方。 |
| [`resizer.ts`](resizer.ts) | 侧栏 / dock 列宽拖拽。键 `os-side-w` / `os-dock-w`。拖拽柄的提示是静态 `data-i18n-title` 标签，字典加载后和切换语言时随之重绘。H-94：打开文件时面板取窗口宽度的 40%，介于 680–960 px（`fitDockForArtifact`、`artifactDockWidth`），读者拖过的宽度会被记住并优先；窗口变窄时只由样式表收窄显示宽度，一时变窄不再让面板在之后一直保持窄。 |
| [`resizer.h94.test.ts`](resizer.h94.test.ts) | H-94：打开文件时的宽度（40%，680–960 px）、记住的拖拽宽度优先，以及窗口一时变窄或首屏窄时面板不会一直变窄。 |
| [`resizer.i18n.test.ts`](resizer.i18n.test.ts) | 列宽拖拽柄的提示不会是裸键 `resizer.drag`，并随字典加载和语言切换更新。 |
| [`session-busy.ts`](session-busy.ts) | `sessionBusy` 认出会话工作区被一轮对话、单元、后台任务或另一处改动占用时，对修改会话文件的拒绝（409 `trusted_capture_busy`，什么都没有写入）；`sessionBusyText` 用界面语言说明它。编辑器、恢复版本、重命名、删除、上传等文件操作先问它，不是这种拒绝再用各自的错误文案。 |
| [`session-busy.test.ts`](session-busy.test.ts) | 同时看状态码和错误码才认定；中英文案；其他错误留给调用方。 |
| [`shortcuts.ts`](shortcuts.ts) | G-40：`openShortcuts()`，基于共享模态焦点陷阱的对话框，列出工作台绑定的所有按键（`shortcutGroups`）；命令面板的“键盘快捷键”命令打开它。 |
| [`team-account.ts`](team-account.ts) | 当前登录者自己的账号对话框，从用户菜单打开：修改密码（`POST /auth/me/password`，需要当前密码）与我的模型 key（`GET`/`PUT`/`DELETE /auth/me/llm-key`；保存后不再显示 key）。另有 `teamDialog`：带真实关闭图标的团队小模态。 |
| [`team-admin.ts`](team-admin.ts) | 团队管理面板的「用户」小节：添加用户（自动生成的密码只显示一次），以及每行的停用 / 启用 / 重置密码，破坏性操作在原位二次确认而不弹原生对话框；管理员自己的那一行不提供这些操作。另有共享标签：`auditActionLabel`、`userLabel`。 |
| [`team-chip.tsx`](team-chip.tsx) | `TeamChip`：当前登录者（点击打开用户菜单）与「团队文件」入口，由 Shell 渲染在首页顶栏和工作台侧栏底部。单用户模式且没有数据根目录时不渲染任何内容。 |
| [`team-copy.ts`](team-copy.ts) | `teamT`：团队界面的中英文案（用户菜单、角色、账号对话框、团队模式下的「会话不存在」说明）。 |
| [`team-identity.ts`](team-identity.ts) | `teamUser` 信号（当前登录者，来自 `/auth/me`；单用户模式为 `null`）、`teamFilesAvailable`，以及 `isTeamAdmin()` / `isTeamMember()`，供「设置 → 计算」这类视图跳过成员必然被拒绝的请求。 |
| [`team.test.ts`](team.test.ts) | 两处位置的用户芯片、按角色的用户菜单、退出登录不弹原生确认框、除模态外不向 `<body>` 追加任何节点、admin 面板、guest 重定向、团队模态走陷阱、审计时间按毫秒时间戳显示、晚到的目录读取不会覆盖较新的目录列表、admin 分节标题随界面语言显示。 |
| [`team.ts`](team.ts) | `/auth/me` 探测（写入 `teamUser`）、用户菜单（`teamMenuItems`、`openUserMenu`、`signOut`），以及走焦点陷阱的 admin/files 模态；管理面板各小节在 id 旁显示名字，并跟随界面语言。只有最新一次目录读取会渲染，也只有它会改变上传目标。 |
| [`upload.test.ts`](upload.test.ts) | 选择时刻锁定目的地、四条 batch 匹配、单飞、重试覆盖旧失败、失败集 64 上限；UP-3：每次上传先带 `if_exists: "error"`，保留两者 / 替换 / 取消分别重发或跳过，取消不算失败。 |
| [`upload.ts`](upload.ts) | 文件选择 / 粘贴 / 拖放上传（每个文件从选中起就出现在附件条中）、`UPLOAD_STATE`、首个会话的单飞（带 `reuseEmpty` 时向 `POST /frames` 要项目中最新的未使用会话），以及 send 屏障用的 `waitForPendingUploads`。同名文件先被拒绝（`if_exists: "error"`），再按 `upload-conflict.ts` 的回答重发（UP-3）；被取消的文件记为 `skipped`，不算失败。多文件一次选中时逐个上传，每个文件都会等会话空闲（409 `trusted_capture_busy`）再发，期间显示逐个进度，最后给一条汇总（UP-1/UP-2）。 |
| [`upload-conflict.ts`](upload-conflict.ts) | UP-3 同名上传提示：「保留两者」（`name-2.ext`）、「替换为新版本」或「取消」；并发上传的对话框排队逐个显示，「对本批其余同名文件执行相同操作」回答整批，Esc/点遮罩/其它关闭方式一律视为取消；功能内中英文案（`uploadT`）。 |
| [`upload-conflict.test.ts`](upload-conflict.test.ts) | 编号规则与服务端一致、对话框按序逐个显示、按批记忆、无法显示时取消。 |
| [`whats-new.ts`](whats-new.ts) | G-7：升级后（`/health` 的版本与本浏览器记录的不同）显示一次可关闭的更新说明（内置数据），之后在挪了位置的控件旁给一次性提示；全新浏览器只静默记录版本。`paintUpdateBanner` 读取缓存的 `GET /updates/status`，有新版本时给出 `openai4s update --apply`（源码检出或 venv）或该安装方式自己的步骤；网页从不自行更新。 |
| [`whats-new-data.ts`](whats-new-data.ts) | G-7：按发布版本存放的内置更新说明，以及控件挪位置的提示。 |
| [`whats-new.css`](whats-new.css) | G-7：更新说明弹窗、提示气泡和首页的更新提示行。 |
| [`whats-new.test.ts`](whats-new.test.ts) | 版本比较与筛选、`/health`、全新浏览器不显示、升级后只显示一次、一次性提示、更新提示行的命令/复制/按版本关闭、其他安装方式和没有缓存结果的情况。 |
