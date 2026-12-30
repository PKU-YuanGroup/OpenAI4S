# `openai4s` 包

[English](README.md)

这里是 OpenAI4S 的顶层 Python 包。核心已经实现；某个面若仍是 Prototype，或某项操作按设计只能以 Partial 收场，都会在各自的说明里标出。外层 Agent 循环、原生 JSON 控制工具、持久化科学内核、Host RPC 服务、存储、安全层以及 Web/CLI 适配器都挂在这个目录下，把它们组合起来的控制平面只用标准库。

## 在架构中的位置

OpenAI4S 有两个嵌套循环。[`agent/`](./agent/) 里的外层循环在每个模型步骤中最多接受一个经过路由的动作：一个有序的原生工具批次、Engine 自有的 `finalize_response`，或者一个完整的 Python/R Cell。[`kernel/`](./kernel/) 里的内层循环让语言 worker 一直活着，并在 Python Cell 尚未结束时应答同步的 `host.*` 调用。[`host_dispatch.py`](./host_dispatch.py) 是这两个平面之间的兼容与组合边界，边界背后的具体行为放在 [`host/`](./host/) 下的聚焦服务里。

纯控制类的工作可以由 Engine 自有的 finalizer 收尾。在 Python Cell 内部，只有 `host.submit_output(...)` 能发出完成信号；即使前面已经执行过 Cell，之后单独且有效的一次 `finalize_response` 仍然可以关闭 Engine。普通文本、原生工具结果、R Cell、取消和回合耗尽，本身都不是完成信号。

## 文件

| 文件 | 职责 |
| --- | --- |
| [`project_folders.py`](project_folders.py) | 单机本地项目文件夹的显式只读授权、根目录校验，以及不创建目录的安全源文件读取。 |
| [`project_history.py`](project_history.py) | 在项目 `.openai4s/` 保存可迁移对话、不可变文件版本和真实保存状态；历史记录不恢复执行权限。 |
| [`artifact_paths.py`](artifact_paths.py) | 共享产物捕获可见性规则、数据集目标预检，以及远程任务的文件夹在工作区里实际的名字。 |
| [`__init__.py`](./__init__.py) | 声明包名与版本。导入它不会启动任何服务。 |
| [`__main__.py`](./__main__.py) | 让 `python -m openai4s` 可用，转交给 CLI 入口。 |
| [`artifact_restore.py`](./artifact_restore.py) | Artifact 恢复的唯一路径，原生控制平面和 Web 都走这里。它先校验历史快照，再把那些字节复制回工作区。落库的是一个新版本。历史不会被改写。受信任的快照根目录——daemon 自己写入不可变快照的每一个目录，包含会话导入在内——由一处统一推导：两份靠手工维护的清单，正是「某个目录写得进去、读的时候却被拒」的由来。这条边界管的是收容，不是完整性：每次读取时字节仍要与版本行记录的 sha256 和大小逐一比对。版本落库之后补写的那份快照，也在这里命名，由同一个写入器写进 `artifact-versions/`：默认捕获、`protect_latest` 回填和被委派子 Agent 发布的输出都用它，所以导出、删除和恢复用同一种方式找到每一份这样的快照。它的拒绝是带类型的，因此本模块自己写的那句话（「校验和不匹配」）能传到调用方，而从 OS 层逃出来、动辄带着绝对路径的异常文本则不能。 |
| [`bash_capability.py`](./bash_capability.py) | 保存语言无关的版本标记和命令摘要，短时、一次性的 shell capability 靠它们完成绑定。 |
| [`capabilities.py`](./capabilities.py) | 通过仓储接口判定某个 capability 或 specialist profile 在给定作用域下是否启用。 |
| [`config.py`](./config.py) | 零依赖加载 `.env`，并定义 `LLMConfig`、`SecurityConfig`、`ShareConfig` 和全局 `Config` 数据类。只有 LLM 的 key、base URL 和 model id 走分层解析：先按供应商的变量，再看通用的 `OPENAI4S_LLM_*`，再退到供应商的内置默认值；key 还会最后兜底到该供应商惯用的变量（`ANTHROPIC_API_KEY`、`OPENAI_API_KEY` 等）。其余字段各按自己的默认值来：端口和回合上限读一个环境变量，读不到就用字面默认值；`data_dir` 和 `skills_dir` 退回算出来的路径（`~/.openai4s` 和仓库里的 `skills/`）；`egress_allowlist` 根本不读环境变量，它直接复制自 `egress.EGRESS_GROUPS`。`ensure_dirs()` 还会把数据目录以及它创建的每个子目录收紧成仅属主可访问：那里放着凭据数据库、artifact 和日志，而按进程 umask 创建的话，本机每个账号都读得到。 |
| [`credentials_inventory.py`](./credentials_inventory.py) | G-94：这台安装保存的所有凭据的统一列表（模型 key 和配置档、搜索 key、连接器环境变量、BYOC 计算密钥、对象存储、判定服务 key）及各自的管理位置——只有名称和状态，从不包含值——以及凭据页自己经由 SecretBroker（scope `credentials`）保存的条目：GitHub 令牌、Semantic Scholar key、自定义条目。`bound_headers` / `headers_for_fetch` 只在 HTTPS 请求发往对应的那个 API 主机时，才让守护进程带上已保存的 key。 |
| [`datapro.py`](./datapro.py) | 唯一受管的火山方舟 DataPro connector：固定且公开的 transport 元数据、只经 SecretBroker 解析的 Agent Plan Key（只在 Ark 活跃时复用其 key）、严格的 `structuredContent.code` 判定、凭据脱敏，以及供网页与 Agent 共用的查询结果 Artifact payload。 |
| [`doubao_search.py`](./doubao_search.py) | 固定、纯标准库的豆包搜索客户端。每次有界 POST 前才从当前 Store 解析共用 Agent Plan Key，拒绝重定向、清除上游反射的凭据，并把经过验证的 `Result.WebResults` 归一成现有 `web_search` 工具的结果。 |
| [`ollama_web.py`](./ollama_web.py) | 通过固定云端接口提供 Ollama 网页搜索和抓取，限制响应大小、校验凭据作用域、清除反射密钥，并遵守现有网络控制。 |
| [`endpoint_identity.py`](./endpoint_identity.py) | LLM endpoint 的唯一写法，以及剥离其中 secret 的唯一位置。`base_url` 原本按用户输入原样存储、由 `GET /model-profiles` 发布、并冻结进不可变 revision——所以带 userinfo 或 query token 的 URL 会把凭据同时留在这三处，这是 7.2「secret 不进 snapshot」被 endpoint 字段而非 key 字段绕过。在存储处就归一，意味着后续任何界面都不必记得去脱敏。 |
| [`execution_principal.py`](./execution_principal.py) | 一段工作*以谁的身份*在跑，随执行一起用 `ContextVar` 携带，方式与 correlation id 相同。团队模式在 HTTP 边界回答了「这个请求是谁」然后就把答案丢了，于是 `host.frames` 读到了所有租户的行。三条性质让它成为一道边界而不是一个便利：缺失即拒绝（团队模式下 `resolve()` 抛错）、`None` 永远不是管理员（单用户 daemon 与 loopback CLI 各带显式 principal）、并且它不存放在任何被复用的对象上——一个 `HostDispatcher` 服务该会话的每一个 turn，把身份挂在它上面就成了这一个 turn 去回答另一个 turn 的授权问题。 |
| [`egress.py`](./egress.py) | Host 持有的出站域名允许名单。Web 与 shell 的策略边界会查它，但它要显式打开才生效：除非 `OPENAI4S_EGRESS` 被设成生效值（`allowlist`、`on`、`1`、`enforce` 等），模式就是 `off`，出站调用不做任何允许名单检查，一律放行。真正打开时，它是 OS 沙箱的补充，不是替代。没有设这个变量时，模式跟随 设置 → 网络 中的开关（`egress_mode` 设置，经 `attach_settings_store` 每次请求读取；G-88）。G-87：默认模式改为 `ask`，白名单按分类组织（`EGRESS_GROUPS` 每项带 `id`：软件包索引、文献、网页搜索、NCBI / NIH、基因组学、蛋白质组学与结构、临床与药理、专业数据集），每个分类都可在网络页开关（`egress_categories_disabled`）。在 `ask` 模式下，智能体的 `web_fetch` / `web_download` 访问不在已开启分类里的主机时会先弹出域名审批卡（`ask_host_for_call`；调度器先为该主机调用 `request_network_access` 闸门），本机回环地址从不询问，不硬性拦截任何请求，也不改变单元准入。 |
| [`network_prefs.py`](./network_prefs.py) | G-26：设置 → 网络 中保存的代理、conda channel alias 与 PyPI 索引地址。每项都必须是带主机名的 `http`/`https` 地址；带用户名或密码的地址会被拒绝（设置以明文保存）。`install_env_overrides` 把它们转成 pip、uv、conda 读取的环境变量，用于安装软件包（`kernel/preinstall._install_environment`）或构建环境；服务器环境里已设置同类变量时以环境为准。G-96：可选的联系邮箱（`network_contact_email`），只在网络层按确切的 HTTPS 主机和路径（`CONTACT_RECIPIENTS`、`with_contact`）加给 NCBI E-utilities（`email`、`tool`）、Crossref 与 OpenAlex（`mailto`）以及 Europe PMC REST（`email`）；最终 URL 和失败信息里都会去掉它（`strip_contact`、`scrub_exception`），不会进入对话或发给模型服务。H-60：未保存邮箱时，Host 在每次调用外绑定一个询问函数（`contact_prompt_bound`）；本会话第一个会带上邮箱的请求向用户问一次（`prompt_for_contact`，经 `host/contact_ask.py`），且只有网络开关和出网白名单都放行的请求才会触发询问。 |
| [`host_dispatch.py`](./host_dispatch.py) | 内核 `host_call` RPC 的兼容与组合 facade。一次调用要先过权限、审批、审计、回放、筛查和步骤事件策略，才会落到具体的 Host 服务上。 |
| [`http_deadline.py`](./http_deadline.py) | 鉴权 HTTP exchange 共用的纯标准库绝对截止机制。定制 HTTP(S) connection 只把当前 live socket 交给短时 watchdog，使 TCP connect、proxy CONNECT、TLS、响应状态/Header 与 body 读取共用一份墙钟预算；每条退出路径都会取消并 join timer。系统 DNS 解析仍是明确记录的标准库不可取消边界。响应的第一个字节单独等待：读超时前一个字节都没收到时抛出 `ResponseHeaderTimeout`（一种 `TimeoutError`），LLM transport 会为它重发一次；收到第一个字节之后的超时仍是普通的 socket 超时。 |
| [`jobs.py`](./jobs.py) | 在本进程内运行后台计算任务，限制同时活跃的任务数，并按字节、在二进制读取上限制输出缓冲——按字符设上限、又读的是文本管道，那道上限只在 `readline` 已经把任务在下一个换行符之前打印的全部内容分配出来*之后*才做裁剪。终态由唯一一处判定，且判定之后不再被覆盖；停止一个任务走的是与内核 shell 执行器同一套进程组逻辑，因为真正要紧的场景恰恰是 shell 退出了、它拉起的活儿没退。注册表在内存里，但每个任务还会在数据目录下留下一份原子写入的回执：以前重启一次，一个跑了四小时的任务就直接从 Jobs 面板上消失，所以现在未完成的任务会以终态 `abandoned` 被重新收编——不复活，也刻意既不叫 `failed`（那是在指责命令本身）也不叫 `cancelled`（那是在声称有人想停它）。 |
| [`licensing.py`](./licensing.py) | G-97：用途（`use_intent`：非商用、商用或未设置）；在 SKILL.md 中声明 `commercial_use: restricted`、`no` 或 `non-commercial` 的技能（加载时附带提示；用途为商用时，在按技能名和其 SKILL.md 摘要确认许可之前，不加载、不读出文件，内核也不导入，`licensing_confirmed_skill_documents`）；以及从随附内容读取的第三方许可（内置的网页组件、前端运行时依赖、内置技能的 LICENSE / UPSTREAM.json 和 bioSkills 的 MANIFEST.json）。 |
| [`literature_access.py`](./literature_access.py) | G-95：图书馆（EZproxy 类）代理前缀，作为经过校验的普通设置保存，只用来给用户提供经图书馆打开的链接；以及 `prompt_line`：告诉智能体保存了哪些出版商文本挖掘 key（Elsevier、Wiley；从不包含 key 本身）以及如何通过代理给出链接。key 本身是 `credentials_inventory` 的预设条目，只由守护进程发送给出版商的 TDM API 主机。 |
| [`mcp_client.py`](./mcp_client.py) | 纯标准库 MCP 客户端 facade 与进程级 manager。stdio JSON-RPC 仍是默认 transport；显式的受管 connector 可以分派到 Streamable HTTP sibling。连接覆盖工具、资源与 prompt，带绝对截止时间并按 connector id 单飞构建。服务器发起的 sampling 仍不在范围内。 |
| [`mcp_http.py`](./mcp_http.py) | 纯标准库 MCP Streamable HTTP transport：独立 JSON-RPC POST、JSON/SSE 响应、协商后的 session 与协议版本、有界响应体、网络策略/SSRF 检查，并拒绝重定向以免鉴权 Header 被带往另一 origin。 |
| [`parallel_search.py`](./parallel_search.py) | 可选启用、免 key 的 Parallel 搜索，经受策略防护的纯标准库 MCP 客户端发出；来源摘录作为网页搜索摘要返回。 |
| [`mcp_protocol.py`](./mcp_protocol.py) | stdio 与 Streamable HTTP 客户端共用的 MCP 响应大小边界和带类型 transport 错误。 |
| [`onboarding_profile.py`](./onboarding_profile.py) | G-30：首次设置里可选的「关于你的研究」三个回答（研究领域、常用数据、回答语言），都取自固定词表。按人保存在设置存储里（`research_profile`，团队模式下为 `research_profile:<用户 id>`）；单用户安装时还保存为一条标为用户本人所写的记忆（`source="user"`，分块 `profile`，全局范围），新回答会替换它，全部清空时删除它。不会发送到其他任何地方。 |
| [`usage_prices.py`](./usage_prices.py) | G-129：用户按模型填写的价格（`model_prices` 设置：一种货币，每百万新输入 / 缓存输入 / 输出 token 的价格；缓存输入可不填，此时按新输入计价）的校验，以及「用量」页估算使用的 `call_cost`。不内置任何价格表。 |
| [`onboarding.py`](./onboarding.py) | 无界面 CLI 以及 `GET/POST /api/v1/onboarding` 使用的首次模型/供应商配置，做成一个小服务是为了可测试。API key 一律经 secret broker 读写，绝不落成普通设置行：迁移之后那一行存的是一个引用，而无论 keychain 里那个值还在不在，引用本身都是 truthy——直接读原始值的话，一个已被手动吊销的 key 依然会被报成「已配置」。Web 投影脱敏且零出站。 |
| [`permissions.py`](./permissions.py) | 进程级的权限 broker。它解析 allow/deny/ask 规则；需要用户拍板时，持久化一条审批请求并阻塞当前回合，同时处理取消与超时。无人值守的执行默认失败即拒绝，也仅仅是默认：运维把 `OPENAI4S_UNATTENDED_APPROVAL` 设成 `allow`，就等于主动选择了失败即放行，此后每一条无人应答的审批都会被放过。 |
| [`pkgscan.py`](./pkgscan.py) | 扫描 Python、conda 和 R 环境里包的可用性并做名称归一化，全程不把这些包导入核心。 |
| [`questions.py`](./questions.py) | 按会话保存暂停中的 `ask_user` 调用正在等待的问题（G-61）：`ask` 在会话的 UI 通道上发出 `question_request`，阻塞到收到回答、任务被停止或超时（15 分钟，与审批的兜底时长相同），然后发出 `question_resolved`；`answer` 把卡片上的回答送达；`pending_events` 把仍在等待的问题重新发给重连的客户端。它本身不保存回答：回答存在问题的步骤卡片上。只用标准库，CLI 与守护进程共用。 |
| [`platform_support.py`](./platform_support.py) | kernel 可以在哪些平台上启动，一处声明。Windows 在 spawn 路径上被**拒绝**，而不是在 onboarding 时被警告一句——警告后继续和拒绝是两种不同的承诺，而对一个以「结果可信」为立身之本的产品来说，半可用的 kernel 是更糟的结局。 |
| [`process_instance.py`](./process_instance.py) | 这一次 daemon 进程的唯一身份。内核的后台收据和 server 的会话恢复归属导入的是同一个对象，同一次运行不会留下两个身份。 |
| [`prompts.py`](./prompts.py) | 核心自己要发的那批小型单用途 prompt：压缩、审查 gate、溯源、Skill 检索、抽取、编辑和安全。 |
| [`replay.py`](./replay.py) | 把成功的 `host.*` 结果记进离线回放 tape（溯源、凭据读取这类内部管道调用刻意不入 tape）；导出的 notebook 回放这盘 tape 时，它负责发现调用顺序的漂移。 |
| [`review.py`](./review.py) | 对已完成回合的证据做一次有界的审查，并把 JSON verdict 标准化。审查者动不了工作区。H-5/H-6：证据包按预算覆盖整个会话的每个单元：每个单元一行索引（回合、状态、输出的首行和末行），回答引用的单元（`cited_cell_indexes`）最先给出完整详情，然后是最新的单元，每处裁剪都写明确切的字符区间。H-7：拿到只读读取器（`server/review_reader.py`）时，审阅者可以在至多 `max_steps` 个流式步骤或 `deadline_s` 秒内读取证据包裁掉的内容，之后禁用工具给出结论。H-15：证据里带 `recheck`（交给跟进回合的那几条发现）时改用 `RECHECK_SYSTEM_PROMPT`，只查这些发现是否已关闭；结果在 `recheck_of` 里列出它们。 |
| [`scientific_reviewer.py`](./scientific_reviewer.py) | Stage 3 Scientific Reviewer V2：只读冻结 Evidence Snapshot、严格 `pass`/`issues`/`incomplete` schema，以及冻结的 provider/base_url/model 指纹。省略 Artifact 不能判 pass。 |
| [`search_settings.py`](./search_settings.py) | 豆包之后的备用网页搜索引擎及其顺序：Tavily、You.com、内置免 key 引擎，以及需手动开启的 Parallel、SpecStream、TinyFish 和 SearchApi，每个都可开关，并始终保留至少一个可用引擎。也负责这些引擎的 key（经 broker 存储，并同步到 `webtools` 读取的环境变量），以及首次设置和 `openai4s init` 里那一个搜索选项。 |
| [`specialists.py`](./specialists.py) | 内置 specialist 档案——gateway 提供的目录清单与委派解析器实际应用的 persona/capability 策略共用这一个事实来源。可从 host 层导入；绝不导入 server。同名的 agents 表存储行覆盖内置档案。 |
| [`store.py`](./store.py) | 持久化层的兼容 facade。唯一那条 SQLite 连接放在这里，schema 和受保护的只读查询也放在这里。各个聚焦的 storage 仓储拿到的是同一条连接和同一把锁。migration 已经不属于这个 facade：它们带版本、走事务、按 checksum 记录，放在 [`storage/migrations.py`](./storage/migrations.py) 里——每次打开都把所有表重新探一遍、再把失败的 `ALTER` 逐个吞掉，会让「这个数据库是不是最新的」变成代码自己都答不上来的问题。`close()` 是幂等的，并且只逐出恰好是它自己的那个缓存实例，因此之后 `get_store(path)` 可以为同一路径开出新的一代。 |
| [`tls_trust.py`](./tls_trust.py) | Host 侧 HTTPS 校验证书时所用的信任库。所有出站 TLS 客户端（web fetch、LLM/MCP/搜索客户端背后的 deadline transport、endpoint 查询、telemetry、share 隧道）都在这里构造 context。在 macOS 上，它在解释器默认信任库之外再加上 Apple 随系统发布的根证书，因为 uv 安装的 CPython 用的是一份落后于系统的静态证书包；它从不放宽校验，显式设置的 `SSL_CERT_FILE`/`SSL_CERT_DIR` 保持原样，并把校验失败翻译成指明主机和处理办法的提示。 |
| [`webtools.py`](./webtools.py) | Host 侧的 Web 搜索、抓取、探测与下载。transport 优先走标准库。内容转换在这里做，网络开关、SSRF 检查和 egress 强制也都在这里生效——而且是每一跳都生效，这正是重定向要手工跟随、而不是交给 `urllib` 的原因：由 opener 在内部走完的跳转链，只在第一个 URL 上被检查过一次，之后再没有。任何绕开这里触达网络的能力（内置 Skill 用裸 `urllib` 拉一个归档、探测资源是否存在时另起一个函数），就等于同时跳过了允许名单和这道 guard。 |

## 子目录

| 目录 | 职责 |
| --- | --- |
| [`adapters/`](./adapters/) | 位于标准库运行时核心之外的可选生态适配器。 |
| [`agent/`](./agent/) | 供应商中立的外层循环。它路由动作并收尾，在超过 token 阈值时压缩上下文，把活儿分发给子 Agent，也负责组合本地运行时。 |
| [`rl/`](./rl/) | 无第三方依赖的 RL Runtime 合约和 AgentEngine 事件适配器。它导出版本化 Science Trajectory 记录，不在核心中嵌入 Trainer，也不改变 Action Ledger。 |
| [`cli/`](./cli/) | 命令行生命周期与一次性任务入口，以及环境、支持面、benchmark 和分享相关的命令。 |
| [`compute/`](./compute/) | Host 侧的 BYOC/远程计算注册表与任务编排；通用远程计算仍是 Prototype 能力面。 |
| [`execution/`](./execution/) | 科学 Cell 在内核之外要经过的环节：准入、取消、依赖投影、结果值和超时恢复。 |
| [`host/`](./host/) | `HostDispatcher` 组合 facade 背后的聚焦服务。 |
| [`kernel/`](./kernel/) | 常驻 Python/R worker 的所在地。语言无关的 manager 协议也在这里，还有环境选择、沙箱集成和 Cell 内的 Host RPC。 |
| [`llm/`](./llm/) | 供应商中立的 LLM 客户端。capabilities、标准化的消息与工具，以及标准库 transport，都架在每家供应商各自的 wire 适配器之上。 |
| [`mcp_servers/`](./mcp_servers/) | 内置的纯标准库 stdio MCP 服务器：既有用于演示和测试的示例 fixture `example_server.py`，也有可部署的 `protein_design/` 后端适配器——其重型模型依赖始终留在核心之外。 |
| [`mhs_lab/`](./mhs_lab/) | 可选的 OpenMHS 模拟实验室（核心从不导入）：两台以 `mhs.driver` 包编写的模拟仪器、实验室管理进程、设备卡以及实验室面板的数据。需要 OpenMHS SDK。 |
| [`orchestration/`](./orchestration/) | 集群控制平面：被请求的工作是什么、为其中一次尝试授予了什么资源，以及任何资源平面都要呈现的 backend Protocol。它的定义性特征在于它**不**包含什么——一条被检查的规则（INV-2）把调度器的每一个词都挡在核心的源码与 import 图之外，好让做策略的代码长不出带调度器形状的假设。 |
| [`sdk/`](./sdk/) | 注入 Python Cell 的兼容 `host` facade 和远程计算命名空间。 |
| [`security/`](./security/) | 沙箱和子进程环境隔离。它也筛查代码与内容、检查注入，并提供这些层要用的策略辅助模块。每一层都是独立的，其中有几层会失败即放行。 |
| [`server/`](./server/) | 标准库 HTTP/WebSocket workbench：session 服务、投影、恢复和静态 UI。恢复执行、分支 fork/激活/revert/undo 这组控件，以及 Notebook 的四种导出形式，都已端到端接通——每一个都受能力门控：控件会带着理由被禁用，而不是等到路由那里才失败，这也正是只有带可证明检查点映射的记录才提供 Fork 的原因。这里的 `Partial` 说的是一次恢复的**结果**，不是没做完的功能：任意历史命名空间被刻意地从不序列化，因此一次无法重建并验证它的恢复，按设计就以 Partial 收场。 |
| [`share/`](./share/) | Web 分享传输层：隧道线协议、纯标准库 WSS 客户端、daemon 侧出站 `TunnelClient`、无状态公网 relay，以及 SSRF 加固的 bundle 下载。快照本身在 `server/share_projection.py` 服务端构建。 |
| [`skills_loader/`](./skills_loader/) | 发现 Skill，并渐进披露：先只给名称和摘要，正文要等到真正加载。它同时负责 sidecar 校验、版本化安装和回滚。 |
| [`telemetry/`](./telemetry/) | 选择加入的匿名遥测，默认关闭。仅计数与枚举，零自由文本——而且强制是针对**值**的：`{"error_type": "ValueError"}` 和 `{"error_type": "FileNotFoundError: /home/y/unpublished/cohort.csv"}` 过的是同一个键检查。刻意没有可容纳自由文本的取值域，因此新增这类字段必须先新增一个域类。 |
| [`storage/`](./storage/) | 通过 `Store` 使用的聚焦 SQLite 仓储，以及它们背后带版本的 migration runner。 |
| [`benchmark/`](./benchmark/) | 带版本的科学工作流基准的 runner，清单在 [`workflows/`](../workflows/README_zh.md)。每一步都驱动生产代码——真实的 Store、kernel manager、host dispatcher 与 compute manager——只有离线跑不了的才被注入：模型、网络、包管理器。声明的结果是契约的一部分，所以期望 `failure` 的用例在跑出干净成功时判失败。 |
| [`tools/`](./tools/) | 基于类的供应商原生控制工具。每个工具自带 schema。围着它们的是注册表、动态工具生命周期，以及对 fenced 调用的兼容支持。 |
| [`judgment/`](./judgment/) | 实验性、默认关闭的语义判断层：带类型的问题、已注册模板、TypeSafe 与显式选择的 LLM 后端、开关解析、披露、设置，以及只记录的影子判断。Host RPC 通过 `host/judgment.py` 接线。 |
| [`update/`](./update/) | 在线更新器：这是哪一种安装渠道、有没有更新的版本、在替换任何东西之前这份载荷必须满足什么，以及围绕一份独立升级前快照展开的 apply 事务。这里没有任何东西能从一个 turn 到达，这个包在模块层不 import 任何东西，它全部的出站面就是 `webtools`——包里没有任何模块写出出站原语。失败一律报成 `unknown`，绝不报成「已是最新」。 |

## 修改规则

- 核心只能靠 Python 标准库导入；可选的科学依赖必须在每一个使用点上加保护。
- 新的领域行为写进对应的聚焦 service/repository/tool，不要整体重写 `host_dispatch.py` 或 `store.py`。
- 内核协议有几条不变量：只有一方读取 frame、响应按 ID 路由、事务锁、generation 检查。改动时不要破坏它们。
- 安全与持久化标签按字面理解：尽力而为的投影和 Partial 能力面，不能写成保证。

## Trust Foundation 模块

- [`observability.py`](observability.py) —— correlation ID 与按形状脱敏的结构化日志，以及默认开启、有大小上限的事件文件 `<data_dir>/logs/events.log`（G-4：守护进程启停、每次模型调用尝试的耗时/重试/原因、工具错误、审批等待、内核启动/退出；只记录 ID、耗时和原因代码；`OPENAI4S_LOG_FILE=0` 可关闭）。
- [`memory_budget.py`](memory_budget.py) —— 一次系统提示里最多能塞进多少「记住的上下文」。原先的注入就是 `mems[:50]`：只数条数，别的什么都不管。50 条粘贴进来的实验方案大约是 60 万字符——在 262k token 的窗口里，用户还没开口就已经有一半以上被背景信息吃掉了，而且每一轮都如此。现在有三条预算（条数、单条长度、总长度），并且会明确告诉模型「有内容被略去了」，这样它可以说明自己记住的上下文并不完整，而不是当作什么都知道来作答。同一个缺口还有「显示」的一半：Context 面板把系统提示算进了对话的 `text` 里，于是常驻上下文看起来像是对话太长，把用户引向 compaction——而 compaction 根本不会动系统提示。现在 `agent/compaction.py` 把 `system_prompt` 作为独立分量上报（`total` 不变），`server/workbench_state.py` 则会报告预算略去了什么。
- [`memory_prefs.py`](memory_prefs.py) —— G-125：记忆默认开启，除非有人关掉（没有 `memory_enabled` 设置即为开启）；自动记忆有单独的开关，默认开启，个人或 `OPENAI4S_MEMORY_AUTO_CAPTURE=0` 可以关闭。团队模式下，自动记忆开关和每日额度（`DAILY_CALL_CAP` 次模型调用）属于每个人自己。
- [`doctor.py`](doctor.py) —— 一条命令回答「这套安装能不能干活」：模型、运行时、隔离、磁盘、留下的 Skill 副本、连接器、远程计算。不依赖 daemon——需要它的场景往往正是 daemon 起不来的时候。每项检查的句子都按键放在中英文对照表里：JSON 形式始终是英文，CLI 给人看的形式跟随 `OPENAI4S_LANG` 或区域设置。
- [`diagnostics.py`](diagnostics.py) —— 脱敏诊断包与有界的日志保留。
- [`evidence.py`](evidence.py) —— 仅用标准库校验导出的包，服务于尚不信任本机的接收方。
- [`package_diagnosis.py`](package_diagnosis.py) —— 仅用标准库解读导出的会话包：每轮一行、它是怎么结束的，以及不含内容的发现（停止原因、流式中断及失败那次调用自身的计时、工具报错、Cell 与内核失败、子代理、host 调用）。导出时生成 `DIAGNOSTICS.md`，也是 `openai4s inspect-package` 的实现；对 `runtime/` 出现之前导出的旧包同样可用。
