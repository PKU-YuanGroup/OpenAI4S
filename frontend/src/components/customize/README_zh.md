# frontend/src/components/customize

[English](README.md)

F-19 Customize 模态。十二个 tab、嵌套编辑层，以及 `vendors/` 卡。类名（`#cust`、`.cust-tab`、`.prof-row`、`.cust-row`、`.toggle`）与 E2E 契约一致。Tab unmount 会 dispose 定时器租约。

## 文件

| 文件 | 职责 |
| --- | --- |
| [`CloudStorageSettings.tsx`](CloudStorageSettings.tsx) | G-84：设置 → 存储 底部的「云存储（S3 兼容）」（`GET`/`PUT /object-storage/settings`）：服务地址、区域、存储桶、路径前缀、路径式地址，以及 Access key ID 和 Secret access key 两个密码框——只有输入了才发送，之后不再显示；是否可以导出；对象如何命名。 |
| [`ClusterProfilesForm.tsx`](ClusterProfilesForm.tsx) | G-83：「其他远程算力」下的集群配置表单（`GET`/`PUT /cluster/config`），默认折叠：集群名称、作业名前缀，每个配置一组字段（名称、分区、QoS、CPU、内存 MB、GPU、最长运行时间（小时）、节点数、说明），可添加和删除，然后保存。它说明写入哪个文件、原文件会保留、重启后正在运行的服务才会使用，以及这里没有存放密钥的字段。 |
| [`ClusterProfilesForm.test.tsx`](ClusterProfilesForm.test.tsx) | 按缺省处理读取管理员视图；运行时间按小时输入、按秒保存；文件位置和无密钥说明有中英文。 |
| [`cluster-profiles.css`](cluster-profiles.css) | 表单字段按可用宽度分列并换行。 |
| [`ComputeTab.h55.test.tsx`](ComputeTab.h55.test.tsx) | H-55：常用包这一行写明它读自哪个环境及其 Python 版本（新会话默认运行的环境）；「本机」一行不再显示守护进程的 Python，改由「诊断」页作为服务自身的版本显示。 |
| [`ComputeTab.h61.test.tsx`](ComputeTab.h61.test.tsx) | H-61：本机与 GPU 信息读到之前，「计算」页显示「读取中…」而不是一排问号；读取失败时如实说明，缺的字段显示破折号。 |
| [`ComputeTab.test.tsx`](ComputeTab.test.tsx)读取失败：首次 503、运行中 503 后返回终态、形状不对的 200、真实空列表、2 秒 / 4 秒 / 手动的重试时序、离开后返回、连续点击重试，以及故障期间只有 GET。 | Python 和 R 两行给出环境名、来源和版本，并说明哪些 R 包可用；常用包一行带版本；安装结果（含版本）和安装失败的原因留在页面上。提交和取消任务都会重读任务列表，但不会再开第二条轮询链；晚到的旧读取结果被丢弃。安装与取消的结果显示在页面里，不经过 `hint`（SCI-04）。GPU 一行不再提 Modal，NIM / Slurm 一行链接算力文档；团队成员两者都看不到（SCI-18）。G-81：Modal 一行只用一句话介绍，在「了解更多」里说明它需要什么、尚未在真实服务上测试过（中英文都有），在 NVIDIA 之后带一个 `modal` 的 `ProviderCredentials`，团队成员看不到。「添加」说明它的检查、等待选择主机，不可达的结果显示在表单旁（SCI-19）。输入框为空时「添加」「安装」「运行」保持禁用（SCI-05）。 |
| [`ComputeTab.tsx`](ComputeTab.tsx) | Compute、远程 GPU、jobs。显示当前会话（没有会话时为默认）的 Python 和 R 实际运行在哪里：环境名、来源（内置 / 托管 / 本机）和版本，以及 R 的关键包能否加载，数据来自环境列表接口的 `runtimes`。常用包一行列出已安装的版本和缺少的包。安装结果留在页面上：装上的版本、装到哪个环境、运行中的内核需要做什么。添加或移除远程主机、提交或取消作业的结果显示在各自的表单下，不再打到弹窗后面的状态行（SCI-04）。本机没有 GPU 时，GPU 一行说明哪些会失败、不会用近似结果代替；「其他远程算力」一行介绍 NVIDIA NIM（G-82：密钥可在这里通过凭据存储保存（`ProviderCredentials`），并可测试连接；守护进程环境变量中已设置的优先）和用于 Slurm 的 `openai4s cluster`，并链接 docs/compute.md；团队成员看不到这些指引（SCI-18）。G-81：同一行还介绍 Modal（`byoc:modal`）：先一句话，「了解更多」里说明需要在守护进程所在环境装 `modal` 包和一对令牌（由第二个 `ProviderCredentials`（`provider="modal"`）保存），以及它还没有在真实的 Modal 服务上测试过。主机下拉框下面在点击之前就说明「添加」会做什么——确切的只读 `ssh … nvidia-smi` 检查（`remoteProbeCommand`）、主机需要满足的条件、服务要等之后通过受权限规则约束的 ssh 步骤部署、列表保存在哪里，以及「移除」不会改动主机；没选主机时「添加」保持禁用，检查没找到 GPU 时会说明（SCI-19）。输入框为空时「安装」和「运行」保持禁用（SCI-05）。「计算任务」标题下说明作业在哪里运行（本机、守护进程的用户、数据目录下的 `compute-jobs`），以及它不属于任何项目：输出不是项目文件，守护进程停止时会丢失（M-27）。Job 轮询只有一条链，1500ms 绑在租约上；新的读取取代旧的。任务列表读取失败或返回形状不对时，保留上次确认的记录和输出按钮，标出「上次确认 HH:MM:SS」，在读取确认之前不显示取消；从未读取成功时显示列表暂不可用。只有成功响应里的 `jobs` 是空数组才显示无任务。上次确认有运行中或排队的任务时，读取失败后只用 GET 在 2 秒、再 4 秒后重读，连续第三次失败改为手动重试；重试点击并入正在进行的读取。就绪卡片用 onboarding 的 `EnvironmentCard`；状态来自 send 的 `refreshEnvironmentStatus`。G-72：「内核监视器」一行可在停靠栏打开内核监视器（`features/compute` 的 `openKernelMonitor`）。G-86：每一节（GPU、远程 GPU 主机及「添加」做什么、NVIDIA NIM、后台作业）只显示一句话，其余放在「了解更多」里（`NetworkSettings.tsx` 的 `LearnMore`）。H-61：本机和 GPU 信息读到之前，这两行显示「读取中…」；本机信息读取失败时如实说明，缺的字段显示破折号（`hostLine`）。 |
| [`ConnectorsCatalog.test.tsx`](ConnectorsCatalog.test.tsx) | 设置 → 连接器 在 MCP 条目之外列出什么（VM 车道）。G-115：科学数据源接口的返回被读成各行和服务器开关的变量名；守护进程提供的每个数据源都有中文说明，英文界面保留守护进程的原文。 G-117：目录同步状态的一句话说明，中英文均有。 |
| [`ConnectorsTab.tsx`](ConnectorsTab.tsx) | Connector 列表；DataPro 卡隔离在 `vendors/`。测试连接器、删除、从目录添加与添加自定义服务器的结果都显示在控件旁（`ActionStatus`）；两个输入框都填好之前，自定义「添加」保持禁用（SCI-04）。 G-115：“内置科学数据源”一节列出 `science_search` 背后的每个数据源及说明，开关保存在服务器上（`ScienceSourceRow`，`PUT /connectors/science-sources/{id}`）；被服务器关闭的数据源会注明，且开关不可用。已配置的 MCP 条目放在单独的“MCP 连接器”标题下。 G-117：目录一节有可选的目录地址输入框，并显示上次同步的结果（`directoryStatusText`）；同步来的条目带“你的目录”标记，并在“添加”之前显示它会运行的命令。 |
| [`credentials-page.css`](credentials-page.css) | G-94：凭据页的行和链接行；手机宽度下输入框会换行。 |
| [`CredentialsTab.tsx`](CredentialsTab.tsx) | G-94：设置 → 凭据（运维者的标签页）：这台安装保存的所有凭据，分组列出（模型、联网搜索、连接器、远程计算、云存储、实验功能、代码托管、学术 API、文献获取、自定义），各自标明已设置 / 由环境变量设置 / 未设置。在其他页面管理的凭据有一个按钮打开那一页；在这里保存的凭据有只写的密码框、「保存」和「移除」，并写明只会发送到哪个主机。可添加自定义条目。`CredentialsLink` 是模型、网络、连接器和计算页显示的那一行链接（团队成员看不到）。 |
| [`Customize.tsx`](Customize.tsx) | `#cust` 外壳、tablist、Esc / 背景关闭，以及 tab 内容下方的状态行：重复显示上一个操作报告的结果（`customizeNotice`；单靠 `hint()` 只会写到输入框下方，被弹窗挡住）。 G-131：关闭按钮旁的 `SettingsNav`；弹窗框可加 `.maximized`。 |
| [`Customize.test.tsx`](Customize.test.tsx) | 在输入框里拖选文字、到 Customize 或嵌套编辑器的遮罩上才松开，弹窗保持打开；在遮罩上按下仍会关闭。加载状态变化或嵌套编辑器开关不会让模态重新渲染；Skills 与 Memory tab 只在项目变化时重新渲染，不随每次会话列表更新重新渲染。 |
| [`NotebookReplSetting.tsx`](NotebookReplSetting.tsx) | 「通用」页上的「Notebook 手动单元」开关（`GET`/`PUT /notebook/settings`）：默认关闭；`OPENAI4S_NOTEBOOK_REPL` 强制开启时、或团队模式下非管理员时锁定；改动后让已打开的 Notebook 重新读取。 |
| [`GeneralTab.tsx`](GeneralTab.tsx) | 主题、布局、语言、实验室标签和 Notebook 手动单元开关；不向服务端读取任何东西。模型 key 在「模型」页，更新和诊断在「诊断与更新」页，语义判断层在「实验功能」页（M-22）。选主题、布局或语言只在原处更新对应的分段控件；语言控件还提供「跟随系统」（按浏览器语言顺序），在用户选定语言之前显示的就是它。 `LabTabSetting` 显示或隐藏实验室标签。 Notebook 开关放在「这台服务器」分组下，并写明它对所有窗口和用户生效（SYNC-27）。 G-42：`NotificationSettings`，三个开关（系统通知、提示音、标签页图标角标）；系统通知只在点击开关时向浏览器请求权限，被拒绝时会说明。 |
| [`model-defaults.css`](model-defaults.css) | G-52：模型区块中的取值、下拉框和标题输入框，在手机宽度内换行。 G-53：配置行的备用模型下拉框。 |
| [`ModelDefaultsSection.test.tsx`](ModelDefaultsSection.test.tsx) | G-52：五项默认值集中显示、各自以独立的 PUT 请求体保存、「打开模型页」打开模型标签，以及该区块位于通用标签内。 |
| [`ModelDefaultsSection.tsx`](ModelDefaultsSection.tsx) | G-52：设置 → 通用 → 模型，位于服务器设置区：默认模型（附「打开模型页」）、推理强度（`Seg`）、子智能体模型和审阅模型（基于模型列表的下拉框）以及标题模型（文本框，点「保存」保存；设置了 `OPENAI4S_TITLE_MODEL` 时一并显示），经 `GET`/`PUT /settings/model-defaults` 读取和保存。 |
| [`ProfileFallback.test.tsx`](ProfileFallback.test.tsx) | G-53：可选项（不含自身和实时条目）、PATCH 请求体，以及保存失败后保留原值。 |
| [`ProfileFallback.tsx`](ProfileFallback.tsx) | G-53：模型页上已保存配置行的「拒答或失败时」下拉框（`fallbackCandidates`：其他所有已保存配置），用 `PATCH /model-profiles/{id}` 保存，失败时恢复原值。 |
| [`GeneralTab.test.tsx`](GeneralTab.test.tsx) | 选主题或布局只移动它自己的分段控件，不重新挂载，也不读取任何东西；「通用」页没有更新、实验功能或诊断区块；语言控件提供「跟随系统」，未保存选择时显示它，并把每次选择交给 `setLang`。 |
| [`UpdateCheck.tsx`](UpdateCheck.tsx) | U2「版本与更新」一行（附录 B.2）：挂载只读本地 `GET /updates/status`；「检查更新」发 `{refresh:false}`、「强制重新检查」发 `{refresh:true}`。显示运行/最新版本、安装渠道、缓存年龄、检查时间、两词信任摘要（作者身份始终「未验证」），`unknown` 时显示原因码与上次已知答案及时间；只有 `up_to_date` 才显示「已是最新版本」。渠道的 refusal 命令仅作可复制文本、绝不执行——无下载、安装、重启、一键升级或轮询。 |
| [`UpdateCheck.test.tsx`](UpdateCheck.test.tsx) | Vitest（HTTP 替身）：挂载只发一次本地 GET、无 POST；两个按钮分别恰发一次 `{refresh:false}` / `{refresh:true}`；双击只发一次 POST；429 显示有界等待；`unknown` 显示原因与上次答案；`admin_only` 拒绝后隐藏按钮；畸形载荷降级为「无法读取」；refusal 命令可复制且不存在安装/下载/重启动作；卸载后到达的答复被丢弃。 |
| [`DiagnosticsTab.tsx`](DiagnosticsTab.tsx) | 被动安全姿态、显式检查、脱敏支持包下载。位于「诊断与更新」页，在更新一行上方。安全姿态按 `security.resolved` 用文字说明（沙箱模式、后端与自检、网络出口模式怎样处理应用请求或「应用联网」已关闭、新启动的本地内核预计怎样联网及原因、服务还没有见过沙箱自检结果时自检不通过会有什么不同、凭证存储）；服务端没有返回的网络字段，或本页没有对应文字的值，显示“信息不足”。原始环境变量放在次要的一行（SET-3）。 |
| [`DiagnosticsTab.test.tsx`](DiagnosticsTab.test.tsx) | 页面加载只发一次 status GET；检查与下载包要等点击；请求 id 在纯 http 下也能复制，没复制成功时如实提示。中英文的已解析安全姿态行（包括内核联网的每种状态和原因），以及其下的环境变量行。保存网络设置后上次结果标为过期；保存失败或只是读取则不会，被这次保存赶超的检查结果也不会被采用。 |
| [`MemoryTab.tsx`](MemoryTab.tsx) | Memory 开关 / 添加 / 编辑 / 删除，作用域显式发送。团队成员看到的开关是锁定的并写明原因，也没有「所有项目」作用域。 类型按名称列出并附一句用途说明，上下文一行说明新会话会带上什么（M-81）。 G-125：自动记忆开关及每日额度说明、对已加载记忆的搜索框、每行的来源标签（你 / 智能体 / 自动），以及带页面内确认的“全部清空”——确认里写明删除多少条且无法撤销。 H-47：左栏分组，“关于你”（全局层）和每个项目各一组，各带条数和待确认条数；选中的组把提议单独列出，每行有“保留”“不保留”，另有“全部保留 / 全部不保留”，已保存的条目按类别排列，每条都能移到别的项目或类别。 R1-UIC-16：待确认列表里的更正以文本形式显示 旧 → 新，并带“更正”标签；保留之后，提示行说出确认回复里 `replaced` 指明被替换的每条记忆。 R1-UIC-18：在自动记忆下方，`refusedTodayText` 按原因、用页面语言说明今天没有保存的内容（`GET /memory/auto` 的 `refused_today`）；未知原因保留其存储名；没有时什么也不显示。 |
| [`LicensingTab.tsx`](LicensingTab.tsx) | G-97：设置 → 许可（`GET/PUT /licensing`）：三个单选项表示用途，受限技能（`commercial_use: restricted`、`no` 或 `non-commercial`）每份文档一个「我持有许可」确认（技能名加上它 SKILL.md 的 `digest`），以及第三方许可表。每个读者都能查看，团队成员不可修改。`LicensingBody` 为测试而导出。 |
| [`MemoryTab.test.tsx`](MemoryTab.test.tsx) | 首次读取同时请求四项数据；写入进行中无论按几次保存，只添加一条记忆。 G-125：首次读取时也会请求自动记忆开关。 H-47：还会请求待确认队列；分组带计数、提议单独列出，“全部保留 / 全部不保留”按各行自己的范围发送（只含 pending 的行），“移动”只发一个请求。 |
| [`MemoryTab.fix.r1.test.tsx`](MemoryTab.fix.r1.test.tsx) | R1-UIC-16：带 `replaces` 的待确认行以文本形式显示 旧 → 新并带“更正”标签（普通的行没有）；全部保留之后，提示行根据确认回复显示“已替换：…”。 |
| [`MemoryTab.refused.r1.test.tsx`](MemoryTab.refused.r1.test.tsx) | R1-UIC-18：今天被拒绝的记忆行按原因显示在自动记忆下方（`data-memory-refused`）；没有、计数为零或旧版守护进程时什么也不显示；未知原因保留其存储名；英文同理。 |
| [`ModelsTab.tsx`](ModelsTab.tsx) | 添加表单的「模型」输入框可以用「获取模型列表」（`POST /model-profiles/discover`，与向导同一个列表）给出候选，也仍可填写任意 id。配置档、本机扫描、probe、capability-receipt badge。没有激活的配置档时，把 `GET /config/llm` 的在用模型（环境变量或已保存设置）显示为当前行。团队成员只能查看列表（没有添加表单、key 输入框、服务商面板、本机扫描和行内操作，也不显示接口地址），并会看到自己的 key 该放在哪里。 |
| [`ModelPrices.tsx`](ModelPrices.tsx) | G-129：「设置 → 模型」末尾的价格编辑器（团队成员看不到）：一个货币，然后每个模型 id 一行（候选来自该读者调用过的模型），填写每百万新输入、缓存输入和输出 token 的价格；缓存输入可留空（按新输入价格）。不预先填入任何价格。用 `PUT /usage/prices` 保存，只用于「用量」页的估算。 |
| [`ModelsTab.test.tsx`](ModelsTab.test.tsx) | 只靠 `.env` 配置、没有配置档的安装会显示在用模型，而不是「还没有配置模型」；已有激活配置档时不重复加行；读不到配置也不遮住配置档列表；靠环境变量密钥运行的配置档标成「密钥来自环境变量」，而不是「无密钥」；写入进行中无论按几次添加，本机模型只添加一次；新增、删除配置档或添加本机模型后，重新读取输入框旁 `#model-select` 的列表。NV-05：从失败轮次的「打开模型设置」进入时，这一页只读取本机设置（只发 GET，不 probe，不获取模型列表）。 |
| [`NestedEditor.tsx`](NestedEditor.tsx) | Skill / specialist / connector / job 输出覆盖层。编辑表单要等第一次读取成功后才能保存。由「另存为技能」预填的 Skill 会把会话执行过的步骤列成复选框，勾选会重建正文，直到正文被手动修改（M-84）。 |
| [`NestedEditor.test.tsx`](NestedEditor.test.tsx) | Skill 或 specialist 读取失败时显示错误和重试并禁止保存，空白字段不会覆盖服务端内容。 |
| [`SkillImport.test.tsx`](SkillImport.test.tsx) | 导入审阅在启用前展示 requirements、网络模式与 readiness；导入一落地，背后的 Skills 列表就重新读取，不管审阅面板用哪种方式关闭。 |
| [`SkillGitHubImport.tsx`](SkillGitHubImport.tsx) | G-121：从技能页“你的技能”一行打开的“从 GitHub 导入”面板：仓库输入框、带复选框的已找到技能（标出含辅助代码的）、“导入所选”，以及未能导入的技能各一行原因（`githubImportSummary`）；文案中英文齐备（`ghT`）。 |
| [`NetworkTab.tsx`](NetworkTab.tsx) | 豆包卡、allowlist、Tavily 备份、telemetry drain。白名单部分说明这些域名分组是什么，列出已批准的域名，按界面语言显示分组名（`allowlistGroupName`），超过 12 个域名时给出剩余数量而不是悄悄截掉。 页头和开关区分应用联网（智能体的网页搜索、读取网页、科学数据库和下载；不影响模型服务）与内核联网（单元里的代码，默认被沙盒阻止，这一页的设置不会放开它）。团队成员只能查看：没有 Ollama / 豆包 key 卡片，开关锁定并写明原因。分组是否生效由 `NetworkSettings.tsx` 中的运行时模式控件决定（G-88；原来的重启命令已移除）。 R1-UIC-15：在出网模式之后显示 `NetworkGrants`。 |
| [`NetworkSettings.tsx`](NetworkSettings.tsx) | 服务运行中即可修改的网络设置（`GET`/`PUT /network/settings`），功能内文案 `netT`。G-88：`EgressModeSetting` 用分段控件切换出网模式，下一个请求就生效；由 `OPENAI4S_EGRESS` 决定模式时控件锁定并写明原因，团队成员只能查看。响应里没有 egress 对象（旧版服务）时 `readNetworkSettings` 返回 `null`，这一节不显示。G-26：`InstallSourcesSetting` 编辑代理地址、conda channel alias 与 PyPI 索引（带标签的地址输入框，一次 PUT 一起保存），写明哪个服务器环境变量会覆盖某一项，地址里带凭据时说明凭据该放在哪里，团队成员只能查看。G-96：`ContactEmailSetting` 编辑可选的联系邮箱，并在输入框旁写明它只发给哪些服务、不会发往其他地方。G-87：`CategoryToggle` 是每个白名单分类行上的开关（只为该分类发一次 PUT，团队成员锁定），模式控件提供 `ask`（默认：读取网页或下载时域名不在已开启分类里就先询问）。G-86：`LearnMore` 是网络页使用的默认折叠的“了解更多”，让每一节只说一句话（页头、白名单标题、每种出网模式）。 R1-UIC-15：`NetworkGrants` 按范围用平实的话列出当前生效的 `grants`；可撤销的行只发送一次它自己的 `revoke` 路由，然后重新读取设置；`once` 行说明它随单元结束；403 显示为一句话；列表为空时说明除已保存的设置外没有额外放行。R3-NET-2：为所有工具写的规则在它那一行写明这一点。 |
| [`network-settings.css`](network-settings.css) | 网络页 `LearnMore` 折叠块的功能内样式（G-86）：可用键盘访问的摘要行，带可见的焦点框。 R1-UIC-15：放行分组和行的样式（`.net-grant-*`）。 |
| [`skills-tab.css`](skills-tab.css) | 技能页的功能内样式（VM 车道）：技能显示名旁边的 id（G-122）。 G-119/G-120：带数量的分组标题，以及可见的焦点框。 G-121：GitHub 导入面板中已找到技能的列表。 |
| [`connectors-tab.css`](connectors-tab.css) | 连接器页的功能内样式（VM 车道）：同步来的目录条目将运行的命令，用等宽字并允许换行，长命令不会撑宽页面（G-117）。 |
| [`memory-tab.css`](memory-tab.css) | 记忆页的功能内样式（VM 车道）：搜索框和页面内的“全部清空”确认（G-125）；分组栏、待确认区和移动行，窄于 640px 时分组折成一行可换行的标签（H-47）。 R1-UIC-16：提出的更正中被替换的旧文本加删除线（`.mem-review-old`）。 |
| [`specialists-tab.css`](specialists-tab.css) | 专家页的功能内样式（VM 车道）：内置角色的“详情”折叠块（G-127），可用键盘访问，带可见焦点框。 |
| [`NetworkSettings.test.tsx`](NetworkSettings.test.tsx) | G-26：三个输入框及其已存值、标签和优先的服务器变量；一次 PUT 发送去掉首尾空白的值；带凭据的地址得到“凭据该放哪里”的提示；团队成员只读；响应里没有 `install` 时按空值处理。G-96：联系邮箱输入框旁写明发送范围，保存去掉首尾空白的地址，团队成员只读。G-87：读取分类及其主机；一个开关只写自己的分类；团队成员锁定；`ask` 模式有名称和说明。G-86：每种模式只说一句话，其余放在默认折叠的 `LearnMore` 里。 |
| [`NetworkGrants.r1.test.tsx`](NetworkGrants.r1.test.tsx) | R1-UIC-15：当前生效的放行按范围分组并用平实的话显示；撤销只发送一次该行自己的路由（再按一次不会重发），显示进行中的标签，然后重新读取设置；403 显示为一句话；`once` 行没有撤销；列表为空时如实说明，旧版守护进程则什么也不显示。 |
| [`NetworkGrants.r2.test.tsx`](NetworkGrants.r2.test.tsx) | R2-14：给某个会话的批准如果没有保存规则（范围 `session`，没有 `rule_scope`），列在“为一个会话批准，服务器停止前有效”下面，而不是“为一个会话保存的规则”；每一行保留自己的撤销路由；没有这类批准时不显示这一组。R2-16：通配规则（`effect: "auto_approve"`）列在“不经询问就批准联网申请的规则”下面并注明每条规则的适用范围，不出现在主机分组里；主机分组的文字与以前相同；没有 `effect` 的行（旧版守护进程）仍按主机显示。 |
| [`NetworkGrants.r3.test.tsx`](NetworkGrants.r3.test.tsx) | R3-NET-2：为所有工具写的规则（`tool: "*"`、`effect: "auto_approve"`）列在“不经询问就批准联网申请的规则”下面，这一行写明它是为所有工具写的规则，撤销后其他工具也会重新询问；只为 `request_network_access` 写的规则不显示这句。 |
| [`NetworkGrants.closed.r3.test.tsx`](NetworkGrants.closed.r3.test.tsx) | R3-NET-8：列为放行、但主机已被一条拒绝规则关掉的行（`closed_by_deny: true`）写明这个主机现在访问不到，仍保留“撤销”；没被关掉的行不变。只有值为 true 才标记，旧版守护进程返回的列表照原样显示。R3-NET-9：撤销被 `owner_only` 拒绝时（会话行，由会话控制权拒绝），提示只有这个会话的所有者或管理员可以撤销；`admin_only` 的拒绝仍然提示联系管理员。 |
| [`NetworkGrants.focus.r4.test.tsx`](NetworkGrants.focus.r4.test.tsx) | R4-LEAD-3：点“撤销”之后键盘焦点留在列表里。`refocusAfterRevoke` 把焦点放到顶替被撤销那一行位置的行上（没有下一行就放到最后一行，被拒绝时回到原来那一行），一个按钮都不剩时放到“没有额外放行”的那句话或列表名称上；用户已经把焦点移到别处时不动。组件传入的是被点那一行在“撤销”按钮里的位置（按绘制顺序），并在列表重新读取之后才移焦点；按住按键产生的重复 keydown 不会再按下一行的按钮。R5-REV-8：组件测试按浏览器的方式绘制列表——状态改变后要到下一个微任务才重新绘制，处于禁用状态的“撤销”按钮拿不到焦点——所以不经定时器、立即移焦点的写法会让这些测试失败。 |
| [`NotificationSettings.test.tsx`](NotificationSettings.test.tsx) | G-42：设置 -> 通用里有三个带标签的通知开关，点击时各自调用对应的设置函数。 |
| [`PermissionsTab.tsx`](PermissionsTab.tsx) | 按作用域的审批规则。没有打开会话时读取 `GET /permissions`，只列出全局规则。每条规则写明工具的用途，标题下的摘要从全局规则读出。规则的决定是乐观更新，服务端拒绝时回到原值。团队成员看到全局规则被锁定、「恢复默认」不可用，并各自写明原因。PERM-3：每个作用域的规则按类别（读文件、写文件、联网、装包与环境……）分成可折叠的组，组标题写明这些规则的实际效果（全部允许 / 需要批准 / 全部拒绝 / 混合），工具名和模式在组内。PERM-1：装包规则不能设为允许，添加规则的表单会说明原因。 |
| [`SearchEngines.tsx`](SearchEngines.tsx) | 「网络」页的搜索引擎顺序：豆包固定置顶，备用引擎可拖动或用箭头排序、可开关，并可保存或移除 Tavily / You.com / SpecStream / TinyFish / SearchApi key（与关闭开关一样，移除不能让可用引擎归零）；`readOnly` 时只显示列表，没有 key 输入框，也不能修改。 |
| [`SettingsNav.tsx`](SettingsNav.tsx) | G-131：在关闭按钮旁提供前进 / 后退（设置打开期间访问过的分区，`sectionHistory`，关闭即清空，最多 50 个）和最大化（`settingsMaximized`，存在有保护的浏览器存储里）。 |
| [`SettingsNav.test.tsx`](SettingsNav.test.tsx) | 历史的记录、截断和上限；前进/后退与关闭；弹窗头部的三个按钮；最大化及其记忆和存储不可用。 |
| [`settings-nav.css`](settings-nav.css) | G-131：头部导航按钮和最大化后的弹窗。 |
| [`PermissionsTab.test.tsx`](PermissionsTab.test.tsx) | 服务端接受的决定保持显示；被拒绝的决定回到规则原来的值（会触发重新渲染，下拉框随之复位）。没有会话时读取并列出全局规则及其说明和摘要；有会话时列出三个作用域。 |
| [`refresh.test.tsx`](refresh.test.tsx) | 写入返回前用户已切到别的 tab 或打开了另一个嵌套编辑器，返回后不把用户拉回去；写入时 tab 仍在显示的，原地重读，不重新挂载。 |
| [`credentials.css`](credentials.css) | 密钥输入区的布局；在手机宽度下换行。 |
| [`ProviderCredentials.test.tsx`](ProviderCredentials.test.tsx) | 读取结果时不含任何值；输入框是密码框并有「保存」，只有已保存的密钥才有「清除」（环境变量里的不能在这里清除）；连接测试结果转成文字。 |
| [`ProviderCredentials.tsx`](ProviderCredentials.tsx) | G-82：设置 → 计算 中 BYOC 提供方声明的密钥（`/compute/providers/{id}/credentials`）：每个密钥一个密码输入框，显示状态（已保存、已在守护进程环境变量中设置、未设置），提供「保存」、对已保存的提供「清除」，以及「测试连接」并用文字说明结果。保存后不再显示值。用于 NVIDIA NIM。 |
| [`SkillsTab.tsx`](SkillsTab.tsx) | 个人 / 项目 / collection Skills。搜索框按与 `/` 选择器相同的方式给全部技能（含合集成员）排序（名称、说明、中文关键词、声明的域名），也能按合集自己的名字（「bioskills」「bio skills」）找到合集：合集行显示在结果上方、可以展开，计数行会说明其中多少个结果属于某个合集（`searchSkillCatalog`，SCI-09）；`host_only` 技能会标出它把会话联网限定到几个域名，展开后说明加载它对本会话余下时间的影响：只能访问列出的域名，或者——没有声明任何域名时——关闭联网，以及新开会话才能恢复（SCI-07）。无法在本机运行的技能用人话说明原因；需要远程 GPU 或安装包时提供「打开「计算」」（SCI-08）。点击名称展开该行：完整说明（来自 `GET /skills/{name}` 的 `full_description`）、用人话写的需求与联网方式，以及渲染后的 SKILL.md（`renderMd`，不加载外部资源）；「在对话中使用」是带文字的按钮（SCI-06）。 G-122：每行显示服务器给的 `displayName`（声明的标题，否则由 id 生成的名称），与之不同时在旁边用小号等宽字显示 id（`skillRowNames`）；id 仍是唯一键。 G-119：本机无法运行的技能（`cannotRunHere`：缺少某项要求，例如 NVIDIA GPU，或加载被拒绝；仅“无法检查”不算）移出主列表，放进末尾一个默认收起的分组；分组标题带数量，说明里每个共同原因只列一次（`unrunnableReasons`），需要时提供「打开「计算」」；组内各行不再逐行显示红字。 G-120：各行按“精选 / 导入 / 我的”分组（取目录行的 `group`，没有时内置为精选、其余为我的），每组标题带数量，空组不显示（`groupSkills`）；合集在所属分组里仍是一行，导入的技能注明来源（`importedFrom`）。 G-121：“导入 SKILL.md”旁边的“从 GitHub 导入”按钮打开 `SkillGitHubImport`。 |
| [`storage.css`](storage.css) | 存储页的路径、占比条、大小和页面内确认的样式，基于工作台变量。 |
| [`StorageTab.h56.test.tsx`](StorageTab.h56.test.tsx) | H-56：第一行按它实际统计的内容命名（上传与导入），并指向「产物版本」；「产物版本」说明它包含每个产物的全部版本（最新版本也在内）。 |
| [`StorageTab.test.tsx`](StorageTab.test.tsx) | 按缺省处理读取用量；类别行显示名称、大小、文件数和占比；只在缓存一行、且缓存非空时提供清除；每个类别都有中英文名称和说明。 |
| [`StorageTab.tsx`](StorageTab.tsx) | G-85：设置 → 存储（`GET /storage/usage`）：数据目录路径（「了解更多」里说明如何搬移：在启动前用 `OPENAI4S_DATA_DIR` / `--data-dir` 决定，这里不能修改）、总量及统计时间、「重新统计」（`?refresh=1`），以及每个类别一行（产物、产物版本、工作区、运行环境、缓存、日志、对话存档、数据库、其他），显示大小、文件数和占比条。只有缓存一行提供「清除缓存」，需在页面内确认（`POST /storage/cache/clear`），并在旁边报告释放的大小。属于运维页面：不向团队成员提供。 |
| [`SkillsTab.test.tsx`](SkillsTab.test.tsx) | 技能页搜索能按名称、说明里的词、中文关键词或声明的域名找到技能，能找到合集成员，未命中时为空；只有 `host_only` 技能带联网限制标记，0 个域名时说明为关闭联网，1 个域名时英文用单数（SCI-07）。展开的行在文档返回后显示完整说明，并用人话写出需求和联网方式（SCI-06）。按名字能找到合集，计数行说明多少个结果是合集成员（SCI-09）。 |
| [`SkillsCatalog.test.tsx`](SkillsCatalog.test.tsx) | 设置 → 技能 如何命名和分组各行（VM 车道）。G-122：显示名旁边显示 id；id 本身已经可读时只显示一次。 G-119：缺少要求或加载被拒的技能折叠进“本机暂时用不了”分组，仅无法检查的不会；该分组每个共同原因只说一次。 G-120：“精选 / 导入 / 我的”的数量包含合集成员，合集是一行，空组不显示；不带 `group` 的旧守护进程按作用域回退。 G-121：GitHub 导入的结果汇总统计导入了多少，并逐条说明其余为何未导入。 |
| [`SpecialistsTab.tsx`](SpecialistsTab.tsx) | 自定义 specialist 与内置角色。 G-127：内置角色显示面向用户的名称和一句话说明（`specialistTitle` / `specialistSummary`）；智能体使用的角色名和工具说明收在默认收起的“详情”里。 |
| [`switches.test.tsx`](switches.test.tsx) | Notebook 手动单元开关写入 `repl_enabled`，被环境变量强制开启或对团队成员时锁定。网络出站与记忆开关在第一次读取落地前保持禁用；写入进行中再次点击不生效；写入失败时回到服务端确认过的值。Skill、specialist 与连接器行上的开关显示之后读取带来的值，服务端已接受的写入不会被更早的读取覆盖。 |
| [`customize.css`](customize.css) | 车道本地模态样式，直到 F-21 移植 `style.css`。窄屏（SYNC-22）：开关保持胶囊形状且点击区域为 40px，标签条在还有更多标签的一侧显示阴影，≤480px 时行内控件和添加行会换行，不再超出屏幕。嵌套编辑框滚动时保存按钮固定在底部可见，以及「另存为技能」的步骤列表（M-84）。`.cust-action-status`：操作结果显示在控件旁（SCI-04）。 |
| [`icons.tsx`](icons.tsx) | `Icon`：只从共享的 `features/icons/paths.ts` 表取图形，自己不再保留任何图形。 |
| [`icons.test.tsx`](icons.test.tsx) | 模态用到的每个图标名都能画出；共享表里有的名字取自共享表；未知名字不画任何东西。 |
| [`hooks.ts`](hooks.ts) | `useTabRead`：tab 的读取，挂载时读一次，写入后经 `refreshCustTab` 原地重读；只有最新一次读取生效，第一次读取结算面板的加载状态。`useOptimistic` / `useOptimisticToggle`：绑定某项服务端设置的控件，在 tab 第一次读取落地前（`null`）保持禁用；点击后立即变化，同一时间只允许一次写入，写入失败时回到服务端确认过的值；调用方没有提供失败处理时会说明失败（`toast.failed`）。 |
| [`ui.tsx`](ui.tsx) | 共用的 `Hdr` / `CustRow` / `Seg` / `Toggle`（`role="switch"` 并带 `aria-checked`）/ `Pill`，以及 `ActionStatus`：始终挂载的 live region，把操作结果显示在控件旁，而不是弹窗后面的会话状态行（SCI-04）。 |
| [`usage.css`](usage.css) | G-128：用量页的时间范围切换、合计和表格；较宽的表只在自己的框里横向滚动，页面本身不会。 G-97：也包括许可页的用途选项组和受限技能列表。 |
| [`UsageTab.tsx`](UsageTab.tsx) | G-128：设置 → 用量（`GET /usage`）：7 天 / 30 天切换、合计，以及按天、按会话（点会话名可打开仍存在的会话）、按模型各一张表，每张都有调用次数、新输入、缓存输入和输出。数据来自服务器已存的每次调用用量；团队模式下只含读者自己的会话。每个读者都能看到。`UsageBody` 为测试而导出。 G-130：合计中加入「来自缓存的输入」（`cacheShare`，缓存部分占全部输入的比例），并用脚注说明缓存输入如何计数和计费。 G-129：填了价格后，合计和每张表都增加「估算费用」（按所选货币），并注明这是估算、有多少次调用无法定价；没有价格时用一句话说明在哪里填写。 |
| [`use-timer-lease.ts`](use-timer-lease.ts) | 绑 unmount 的 `useTimerLease` / `useAlive`。 |
| [`ExperimentsTab.tsx`](ExperimentsTab.tsx) | 「实验功能」页的语义判断区块：披露确认、能力开关、TypeSafe key、连接测试。 |
| [`ExperimentsTab.test.tsx`](ExperimentsTab.test.tsx) | 未确认披露不能打开；`env_off` 置灰开关；key 不回显；连接测试覆盖 ok / unavailable / disabled。 |

## 子目录

| 目录 | 职责 |
| --- | --- |
| [`vendors/`](vendors/) | 火山 / DataPro / 豆包卡，与 tab 外壳隔离。 |
