# 标准库条目的中文说明

每一节对应手册里的一个条目，标题是条目的 id。标题下的 `<!-- en: … -->` 记录这段中文写成时所依据的英文说明的摘要：源码里的英文一改，摘要就对不上，`scripts/build_std_book.py --check` 会指出是哪一条。改完中文后运行 `scripts/build_std_book.py --restamp <id>` 更新摘要。

正文只用段落、`- ` 列表、行内代码和围栏代码块，不写标题。

## host.llm
<!-- en: 8abeaccfe7 -->

发起子 LLM 调用。支持三种输入形态，返回类型与输入形态对应：

- `str` → 单个提示词，返回 `str`
- `dict` → 单个请求 `{"prompt"|"messages",...}`，返回 `str`
- `list` → 并行扇出，返回 `list[str]`（并发数由 Host 设上限）

系统提示词由 Host 控制；在这里传入 `system` 角色会被立即拒绝。

## host.judge
<!-- en: 79159bdf69 -->

通过已注册的模板做类型化判断。

四种状态（`ok` / `uncertain` / `unavailable` / `disabled`）都是正常的返回值。传入问题列表会被拒绝；只有已注册的模板才能构造对外发送的内容。

## host.current_model
<!-- en: 7475b0bb90 -->

在运行时解析当前（高成本、强推理）模型的 id。

## host.list_models
<!-- en: bad7e0496e -->

列出可用的模型 id。不要硬编码模型 id，应在这里解析。

## host.read_file
<!-- en: 9ae5c9046a -->

读取工作区中的一个文件（可选只读取一个行窗口）。返回 `{content,...}`。

## host.write_file
<!-- en: 7216c44c9f -->

写入（创建或覆盖）工作区中的一个文件。该文件会被捕获为产物。

## host.edit_file
<!-- en: c6dc9d6f80 -->

在工作区文件中做精确字符串替换（对应 opencode 的 `edit`）。

## host.list_dir
<!-- en: 884926b811 -->

列出工作区中的一个目录。

## host.glob
<!-- en: d5a319313e -->

在工作区内按文件名做 glob 匹配，例如 `glob('**/*.csv')`。

## host.grep
<!-- en: babdcca3a9 -->

在工作区内按正则表达式搜索文件内容（对应 opencode 的 `grep`）。

## host.bash
<!-- en: 9d3dd62b80 -->

在内核进程内部运行一条 shell 命令。返回 `{exit_code, stdout, stderr, workdir}`。可以使用网络。

Host 只执行 Python/R Cell，shell 工作在这里的 worker 中进行：worker 的 cwd 是会话工作区，`PATH` 已包含当前启用的预构建环境的 `bin/`（因此 `pip`/`mafft`/`iqtree` 都能找到）。静态 shell 预检和出站防护仍然生效。

## host.project_list_dir
<!-- en: d58225efb1 -->

列出项目所挂载的只读源文件夹中的一个目录。

## host.project_read_file
<!-- en: a6acd82111 -->

按项目相对路径读取一个有上限的文本窗口。

## host.project_glob
<!-- en: 32f6328978 -->

在项目中递归查找输入文件，例如 `project_glob('**/*.csv')`。

## host.project_grep
<!-- en: 3a21b82cc5 -->

在挂载的项目文件夹内递归搜索文本。

## host.project_import_file
<!-- en: e7f4ea304a -->

复制一个项目输入文件以供分析；返回它的本地路径和 SHA-256。

目标路径默认为 `project-inputs/<source_path>`。源文件保持不变。请在前台 Cell 中调用，或作为原生动作调用，这样导入的字节才能获得对应的产物溯源记录。

## host.save_artifact
<!-- en: 7bfaa3d689 -->

将工作区中的一个文件登记为版本化产物。返回 `{version_id,...}`。

`description` 是一行说明，描述该文件包含什么，显示在回答中和 Files 中该文件的旁边。

`input_version_ids` 记录从这些输入指向本输出的数据血缘边。

`source` 记录产物由检索所得内容派生时，数据来自哪里。请传入 `host.science.search(...)` 结果所携带的 `provenance` 信封：它写明了数据库、确切的请求、获取时间，以及返回字节的哈希。没有它，保存的结果只能回答“这是什么”，却不能回答“它在何时成立，是否与我正在看的是同一份数据”——这正是文件与证据的区别。

## host.artifacts
<!-- en: 2a8716e830 -->

列出版本化产物（跨会话的 Store）。返回 `{count, artifacts:[...]}`。

## host.artifact_path
<!-- en: 81d617caf6 -->

将 `version_id` / `artifact_id` 解析为本地文件系统路径。

## host.artifact_marker
<!-- en: 22680fcbec -->

为一个版本 id 构造 `{{artifact:VID}}` 标记字面量。

用它把数据产物嵌入交给子智能体的消息或提示词中；该标记会在下游被解析为产物内容。标记在运行时构造，这样标记前缀永远不会原样出现在源码中（以避开内核的静态标记扫描器）。

## host.materialise_artifact
<!-- en: e3cab46da9 -->

将另一个会话的产物版本引入当前会话。

请用它代替按路径打开另一个会话的文件。文件会作为当前会话自己的产物到达，并带有一条指回来源的血缘边，因此即使源会话之后被删除或回退，基于它的分析仍保有可解析的溯源。

仅限同一项目。另一个项目中的版本会抛出与不存在的版本相同的 `KeyError`。

## host.view_image
<!-- en: 44f98a54b9 -->

显示一张图片（某个产物版本或工作区文件）。

它会在 Host 界面中渲染一张卡片。当会话的模型接受图片时，图片还会附加到本 Cell 的结果中，模型会在 Cell 结束时看到它；`crop=[x0, y0, x1, y1]` 把附加的内容限定为其中一个区域（四个值都不大于 1 时按宽度和高度的比例计，否则按保存文件的像素计，即 `panel_crops` 返回的值）。结果中的 `model_sees` 说明像素是否发送给模型，`note` 说明为何没有发送（纯文本模型、每个 Cell 的数量上限）。

以位置参数传入的文件名会被当作 `path`。

## host.submit_output
<!-- en: 4eed8a69f6 -->

提交任务的结构化结果以及面向用户的完成要点。

`completion_bullets` 必须是 1 到 4 条描述已完成动作的字符串，使用对话所用的语言。英文要点用过去时、动词开头的措辞；其他语言（中文、日文、带重音符号的拉丁文字……）的要点按原样接受。如果给出了 `output_schema`，会按它校验 `output`。`task_status` 可选，用于声明一个如实的、机器可读的状态（`completed|partial|blocked|failed`；省略即为 `completed`）——委派方的父智能体读取这个字段，而不是解析文字。校验失败会在 Cell 内抛出 `RuntimeError`（此时该 Cell 中更早的语句已经执行），以便模型修正提交后重试。

`source_files`（`[{path, sha256?}]`）、`entry_points`（`[path]`）、`architecture_summary`（`str`）和 `test_evidence`（`[{command, producing_cell_id}]`）描述一个代码交付物。对普通的分析运行它们是可选的；当轮次以 `reusable_pipeline` 或 `codebase_change` 模式运行时它们是必填的，并会对照文件系统、产物 Store 和记录的 Cell 输出进行核验。这里有意不提供填写测试输出文本的字段：通过与否从你指定的 Cell 所存储的 stdout 中读取，而不是看你声称它打印了什么。

## host.web_search
<!-- en: d15dc8c577 -->

实时搜索：配置了 Agent Plan 时使用 Doubao，否则使用后备搜索引擎。

返回 `{results: [{title, url, snippet}], source, count}`。

## host.web_fetch
<!-- en: 292b85658f -->

获取一个 URL，并以 markdown/text/html/json 形式返回其内容。

`fields` 按路径从 JSON 响应中取值，例如 `["message.items[].DOI"]`；取到的值放在 `result["fields"]` 下返回。

`method="HEAD"` 只询问资源是否存在，返回不含内容的 `{"exists": True, ...}`。`user_agent` 覆盖默认的 User-Agent；Crossref 和 OpenAlex 要求设置它，才会通过各自的 polite pool 提供服务。这两个参数之所以存在，是因为没有它们时，需要其中任一功能的 Skill 只能直接使用 `urllib`，而这样的请求既不受出站白名单约束，也不受 SSRF 防护约束。

在 `max_chars` 处被截断的结果带有 `truncated: True`、`total_chars`、`next_offset` 和一条 `note`；传入 `offset=result["next_offset"]` 可继续读取。

JSON 响应会被完整解析后放在 `result["json"]` 下（响应体最多 2 MB）；否则由 `result["json_error"]` 说明原因。`content` 则是按原样发送的响应体，不会被重新缩进。

## host.web_fetch_many
<!-- en: b5a63a185c -->

在一个 Cell 中按顺序获取多个 URL。

每个 URL 都是一次普通的 `host.web_fetch` 调用，因此各自经过相同的权限、出站和 SSRF 检查，并各有一张活动卡片。某个 URL 失败不会中断其余 URL：它的条目为 `{"requested_url": url, "error": "..."}`。每个条目都带有 `requested_url`。每次调用最多 `WEB_FETCH_MANY_MAX` 个 URL。

## host.web_download
<!-- en: 76fe68cc45 -->

将一个 URL 下载为工作区文件。返回 `path`/`bytes`/`sha256`。

用于 `web_fetch` 无法表示为文本的内容：归档、压缩数据集、二进制结构文件。`path` 相对于会话工作区解析，越出工作区的路径会在发出请求之前被拒绝，因此被拒绝的路径甚至不会透露该 URL 是否可达。

## host.resolve_doi
<!-- en: a70d8edcd4 -->

查询一个 DOI 指向哪里：向 doi.org 发送一次 HEAD 请求，不跟随重定向。

返回 `{"doi", "registered", "status", "target_url", "target_host", "target_access", "note"}`。doi.org 返回重定向（或 2xx）时 `registered` 为 `True`，返回 404 时为 `False`，无法询问时为 `None`。`target_access`（`allowed` / `needs approval` / `blocked`）是本会话对出版商主机的网络访问权限：出版商被阻止并不代表 DOI 无效。自己跟随重定向（`requests.head(..., allow_redirects=True)`）正是因为这个原因会在出站边界失败。要查询多个 DOI，请用 `verify_dois`。

## host.verify_dois
<!-- en: 36dd75810c -->

在一次调用中对照注册记录核查多个 DOI。

先查 Crossref（每个请求最多二十个 DOI），对 Crossref 中没有的 DOI 再查 DataCite（每个 DOI 一个请求；提供标题、作者和年份，不提供撤稿状态）和 doi.org（一次 HEAD，不跟随重定向）。返回 `{"results": [...], "count", "registered", "not_registered", "unverified", "retracted", ...}`，每个 DOI 一行，按输入顺序排列：`registered`（`True` / `False` / `None` = 无法核查）、`title`、`year`、`journal`、`type`、`first_author`、`retraction`（`none` / `retracted` / `withdrawn` / `reinstated` / `expression_of_concern` / `corrected` / `unknown`）、其背后带日期的 `updates`，以及 `verified_by`。无法核查的 DOI 带有 `error`；它不会让整批失败。最多 100 个。

已注册的 DOI 仍可能属于另一篇论文。把引用写成 `{"doi", "title", "first_author", "year"}`（后三项任意提供即可）传入，即可与记录比对：它所在的行会得到 `citation`（`matches` / `mismatch` / `not compared`）和 `citation_mismatch`（`[{field, cited, record}]`，即可用于更正的记录值）；结果中会统计 `mismatched`。结果的 `note` 用一句话说明有多少已注册、其中多少读取到了撤稿状态，以及状态是什么。

## host.fetch_fulltext
<!-- en: 752253d0bc -->

获取最多 20 篇论文的开放获取文本，每篇一行。

与带 `dois` 参数的原生 `web_fetch_many` 工具是同一个调用：对每个 DOI，优先取 Europe PMC / PMC 全文，其次取 bioRxiv / medRxiv 的 JATS，再次取摘要。`result["results"]` 的每一行包含 `doi`、`text_level`（`full_text` / `abstract` / `none`）、`source`、`title`、`year`、`journal`、`sections`、`chars`、`excerpt`、针对 `find` 词项的 `matches`（计数和简短引文），以及在 `summary=False` 时带小节标题的纯文本 `text`（最多 `max_chars`；被截断的文本带有 `truncated`、`total_chars` 和 `returned_chars`，并以一句说明截断的话结尾，而 `find` 读取的是完整文本）。没有开放获取版本的 DOI 也有一行，说明尝试过哪些来源。

## host.request_network_access
<!-- en: bb7bad2efd -->

请求用户放宽出站域名白名单。

当 `OPENAI4S_EGRESS=allowlist` 时，`host.web_fetch` / `host.bash` 访问科学数据 / 包索引 / 数据仓库白名单之外的域名，会收到代理返回的 403。调用本函数为 `domain` 申请审批；请求经由权限代理转发，因此由用户决定，你无法自行放宽。审批通过后该域名会加入白名单，可以重试 fetch/bash。请传入简短的 `reason`，让审批提示有上下文。

## host.search_skills
<!-- en: cf816eb28d -->

检索与 `query` 匹配的 Skill 的完整用法说明（按关键词重合度匹配）。

系统提示词只列出 Skill 名称和一行摘要；调用本函数可按需拉取相关 Skill 的完整文档。每条结果包含 `{name, origin, description, import, score, doc, sidecar_gate}`。不要使用未在这里检索过的 Skill。

## host.load_skill
<!-- en: f6d053ebaf -->

按名称（模糊匹配）加载一个 Skill 的完整 `SKILL.md` 指南。会显示一个 `Loading <skill> skill guidance` 步骤。返回 `{name, description, content, ...}`；带有 `kernel.py` 辅助函数的 Skill 还会带上 `import`（导入这些辅助函数的那一行代码，它们不会自动为你导入）和 `helpers`（它们的签名）。先阅读 `content`，再在分析过程中遵循它。对结果切片（`loaded[:3000]`）得到的就是 `content` 的相应切片。

## host.skill
<!-- en: 0beabccc8d -->

按精确名称返回一个 Skill 的元数据，不含其用法正文。

## host.exec_background
<!-- en: b9d3b64dfd -->

以非阻塞方式启动一个长时间运行的 Cell；返回 `{exec_id}`。

## host.exec_peek
<!-- en: 286cebb36b -->

非阻塞地读取后台 Cell 已累积的 stdout。

## host.exec_wait
<!-- en: 3b348840dc -->

阻塞等待，直到后台 Cell 结束或经过 `timeout` 秒。

返回它的状态和输出末尾部分；`ended_by` 说明等待为何结束。优先使用原生的 `exec_wait` 工具：本调用会占住当前 Cell。

## host.exec_interrupt
<!-- en: ef4134e975 -->

停止一个后台 Cell（只发送一次 SIGINT；内核保持存活）。

## host.exec_list
<!-- en: 25f5e0bbdb -->

列出最近的后台 Cell，包括运行中和已结束的，最新的在前。

## host.delegate
<!-- en: 0c79ca95fc -->

派生子智能体。传入 `str`/`dict` 时为单个；传入 `list` 时返回结果列表。

按四个部分向子智能体交代任务：`context`（已知和已完成的内容，确切的文件路径）、`task`（要做的那一件事，确切的命令）、`output_format`（要返回的字段/文件，以及证明它们的检查）和 `constraints`（不要做什么）。它们会以固定标题送达子智能体；自由文本的 `request` 仍然可用，扇出中的单项（`dict`）也可以带有自己的这些字段。`title` 为用户给该子智能体命名。

`wait=True`（默认）阻塞等待结果；`wait=False` 立即返回子智能体句柄，供之后用 `host.collect` 收集。`output_schema`（`{"type": "object", "required": [...]}`，可选的 `"properties"` 为每个字段给出类型和说明）指定每个子智能体的结果必须包含的字段：子智能体的任务说明会列出这些字段，缺少字段的结果会被退回给子智能体一次，之后由 `result["output"]` 保存这些字段；仍然缺少字段的子智能体判为失败。`require_artifacts` 指定子智能体必须产出的产物文件（精确文件名或末尾带星号的 glob），缺少的会把它的 `task_status` 降为最多 `partial`。`retries`（0 到 2，超出会被截断到该范围；仅限 `wait=True`）会重新运行处于 partial/blocked/failed 状态的子智能体，并把它之前的局限附加到请求中。`inputs` 指定每个子智能体都必须原样使用的工作目录文件（脚本、数据）：在任何子智能体启动之前记录它们的 sha256，并在每个子智能体结束时核对；每个结果都带有 `inputs`（是否未变）、子智能体声明的 `deviations`，以及整个调用范围内的 `inputs_check.same_bytes`。

返回值是结果字典（扇出时为字典列表），打印它会为每个子智能体显示一行紧凑摘要；按键读取字段，`.raw` 是完整结构。

## host.collect
<!-- en: ff0f4fd6cc -->

等待异步子智能体，并返回它们最新的状态快照。

`child_ids` 指定要收集哪些子智能体。省略它或传 `None` 时收集全部直接子智能体，即 `host.collect()`。传空列表时一个都不收集：立即返回空结果，不等待。

`timeout` 是整个调用的时间预算，而不是每个子智能体的：取值为 0 到 3600 秒之间的有限数（布尔值无效）。为 0 时立即返回。为 `None` 时不设截止时间地等待，但仍会响应父级的取消。超时不会停止子智能体。

## host.children
<!-- en: b8e1f18158 -->

列出本智能体当前跟踪的子智能体。

## host.send_message
<!-- en: 8ad87fd7c7 -->

向运行中的子智能体发送消息以引导它（父到子直接发送）。

## host.stop_child
<!-- en: ec54d4cf0f -->

通知一个运行中的子智能体停止。

## host.delegation_stats
<!-- en: 78f06830b5 -->

汇总本智能体整个委派子树的统计信息。

## host.frames
<!-- en: 7019364979 -->

检查轮次/委派树。有三种模式：

- `frame_id=...` → 详情视图（Cell 按从旧到新排列；最新的在最后一页）
- `pattern=...` → 对 frame 名称以及 Cell 代码/stdout 做正则搜索
- 两者都不传 → 浏览（默认只看根节点；`project_id='all'` 覆盖所有项目）

## host.todo_write
<!-- en: e9fae4ef12 -->

设置会话任务列表。每个 todo 为 `{content, status, priority, id}`，其中 `status` 取 `pending|in_progress|completed|cancelled` 之一。

## host.todo_read
<!-- en: dec143af06 -->

读取当前会话的任务列表。

## host.plan_update
<!-- en: 706d398d26 -->

在审查卡片上实时勾选已批准计划中的一个步骤。在自动执行期间调用：开始一个步骤时调用 `host.plan_update("s1", "in_progress")`，该步骤的交付物产出后调用 `host.plan_update("s1", "completed", result="...")`，并附一行结果（关键数字或发现），显示在该步骤下方。`status` 取 `pending|in_progress|completed|failed|skipped` 之一。

## host.plan_read
<!-- en: a03c024180 -->

读取当前会话已批准的计划（步骤及实时状态）。

## host.segment
<!-- en: fbfc7d4d7b -->

开启一个持久的分段，可跨越一次或多次 Host 调用。

`parent_segment_id` 是一条显式的层级边。Host 不会根据调用顺序推断父子关系，因此回放时能够区分嵌套的科学阶段与两个相邻的阶段。

## host.begin_segment
<!-- en: e6688fde8b -->

开始一个显式阶段，该阶段跨越多次策略决策保持活动。

## host.resume_segment
<!-- en: 97c68f1614 -->

校验并接入一个已存在的未关闭阶段；绝不重放其中已做的工作。

## host.accelerator_status
<!-- en: 659c40d16f -->

分别检查本地 GPU 和通过 SSH 注册的远程 GPU。

硬件可见并不意味着模型仓库、环境、检查点或 canary 已获准入。

## host.remote_gpu_status
<!-- en: 36d859631a -->

检查已配置的远程 GPU 主机及已注册的服务。

在只能用 GPU 的工作流之前先调用它。如果主机存在，但缺少 `fold` 或 `score_mutations` 这类服务，应委派去部署该服务，而不是报告任务无法完成。

## host.register_remote_capability
<!-- en: a8616b7094 -->

在一台 SSH 主机上注册一个经过验证的远程 GPU 服务。

优先使用结构化的探测：

```text
{"kind": "path_exists", "path": "/opt/service/run.sh"}
{"kind": "executable_exists", "binary": "service-cli"}
```

路径按字面探测（加引号；远端不展开 `~`/`$VAR`），因此请传绝对路径。同时提供 `probe` 和旧式的 `verify_command` 会报错。两者都不提供时，`script` 会成为一个 `path_exists` 探测；`verify_command` 只接受恰好为 `test -e <path>` 或 `which <binary>` 的形式，用于验证时它优先于 `script`。只有在探测以退出码 0 结束后才会更新注册表。

## host.stage_model_asset
<!-- en: af6da61e84 -->

导入用户提供的本地检查点，但不对其做准入。

## host.fold
<!-- en: 2ed987a953 -->

使用已注册的远程折叠服务预测蛋白质结构。

序列只能包含 20 种标准氨基酸，最多 1200 个残基。只对大小写和空白做规范化；无效残基和 FASTA 标题行会在联系远程主机之前被拒绝。`gpu` 为非负整数；`cycle` 和 `step` 为正整数。可无损解析为整数的字符串会被接受；布尔值、小数和非有限值会被拒绝。

只有在远程退出码为零且输出通过校验之后，才返回 `{ok, pdb, plddt_csv, confidence, mean_plddt, ptm, length, engine, host, remote_dir, ...}`。响应或注册表中缺失的元数据保持为 `None`。用 `host.write_file(...)` 保存 `result["pdb"]`，以便在结构查看器中查看。服务包装脚本输出的 pLDDT CSV 使用 `chain,resid,resname,plddt` 这几列。

服务出错时会经由 Host RPC 抛出 `RuntimeError`。请如实报告失败；不要用合成的几何结构替代失败的预测。结构校验并不能证明预测准确。

## host.score_mutations
<!-- en: bb4a14f492 -->

使用已注册的远程模型服务为单点替换打分。

接受最多 1024 个标准氨基酸，只对大小写和空白做规范化。`positions` 可以是整数列表、元组或以逗号分隔的整数字符串；位置从 1 开始计数，且必须落在序列范围内。为 `None` 时保留服务对全部位置打分的行为。`gpu` 必须为非负整数。可无损解析为整数的字符串会被接受；布尔值、小数和非有限数值会被拒绝。

在校验远程退出码和结果之后返回 `{ok, scores_csv, summary, mean_score, top5, model, host}`。`scores_csv` 保留 `mutation,score` 或 `position,wt,mut,mutation,esm_score` 两种格式之一。每个突变都必须与输入的野生型残基和所请求的位置相符，并带有有限的分数。每个请求的位置至少需要一行；可选的 `top5` 条目必须与 CSV 一致。没有声明聚合统计规则时，`mean_score` 为 `None`；`summary.mean_score` 存在时为 `None`，不存在时保持缺省。请按服务实际使用的方法解读分数；缺失的元数据不会被推断。

服务失败会经由 Host RPC 抛出 `RuntimeError`。请如实报告；不要编造分数，也不要换用不相关的方法。

## host.capabilities
<!-- en: 9eb93cf71b -->

探测 Host 的各项能力。

## host.get_user_email
<!-- en: b6fc83c786 -->

返回用户的联系邮箱，否则抛出异常（失败即拒绝）。

## host.remember
<!-- en: 811c2f66d7 -->

持久保存一条长期事实，守护进程会在之后的会话中重新注入它（在 Settings → Memory 中启用 Memory 后生效）。

## host.review_status
<!-- en: c249e6c29a -->

读取证据评审的配置以及最近的、有上限的评审结论。

## host.skills
<!-- en: 2eea05df69 -->

`host.skills.*` 管理 `SKILL.md` 的生命周期（`list`/`get`/`read`/`edit`/`publish`/`delete`）。

与 openai4s 的 `skills.py` 草稿编写流程一致。`edit` 在 `old_string=None` 时新建或覆盖文件，否则执行一次 `str_replace`。写入 `kernel.py` 时会运行 sidecar 结构检查，并返回其 `{ok, error?}` 结果。

## host.skills.list
<!-- en: 9b252f45a6 -->

返回轻量目录，每项含 `name`、`description`、`origin`、`has_kernel`。

## host.skills.get
<!-- en: b12c429abd -->

返回单个 Skill 的元数据（不含文件内容）。

## host.skills.read
<!-- en: 2f0ee921f1 -->

读取 Skill 目录中的一个文件（`SKILL.md` 或 `kernel.py`）。

## host.skills.edit
<!-- en: 579fbc59c7 -->

新建或覆盖 Skill 文件（`old_string=None`），或在 Skill 文件中执行 `str_replace`。

返回 `{"ok", ...}`；当 `path` 为 `kernel.py` 时，结果还带有 `"sidecar_gate": {ok, error?}`。只读来源（`openai4s`）的 Skill 会被拒绝。

## host.skills.publish
<!-- en: cbd746cf18 -->

把草稿 Skill 提升为 `personal` 来源（使其可被检索）。

## host.skills.delete
<!-- en: b19a22f607 -->

删除一个 Skill 目录。只读来源（`openai4s`）的 Skill 会被拒绝。

## host.skills.status
<!-- en: 402887e23a -->

查看个人或当前项目 Skill 的生效版本。

## host.skills.history
<!-- en: 09c9c5c5f9 -->

列出不可变的清单（manifest）和生命周期事件，不含源文件内容。

## host.skills.rollback
<!-- en: 5f7a6e15a1 -->

先请求审批，再激活一个精确指定、仍被保留的可写版本。

## host.query
<!-- en: 6e9dbeb92b -->

`host.query` 在 SQLite 数据模型上执行只读 SQL。

可直接调用：`host.query("SELECT...", params=[...], limit=100, df=False)`。拒绝名单中的表（`memories`/`host_call_log`）会被拒绝访问；超时为 5 秒。

## host.query.__call__
<!-- en: ef0718e7a6 -->

执行一条只读 SQL 语句，返回由行 dict 组成的列表。

`params` 绑定语句中的占位符，`limit` 限制返回的行数。`df=True` 时，若当前内核能导入 pandas 则返回 pandas DataFrame，否则返回 `{"columns": [...], "rows": [...]}`。本会话可读取的范围由 Host 根据会话本身推导；`scope` 仅为兼容而发送，不会扩大这一范围。

## host.query.schema
<!-- en: 04446db979 -->

返回可读表的结构，形如 `{table: [col,...]}`。

## host.mcp
<!-- en: 9848a4a5d3 -->

`host.mcp.*` 是模型上下文协议（MCP）连接器的命名空间。

## host.mcp.list
<!-- en: c7afd1e94c -->

列出已启用的连接器：`[{id, name, description}, ...]`。

## host.mcp.tools
<!-- en: 0926609055 -->

发现某个连接器提供的工具：`{tools: [{name, description, inputSchema}]}`。

## host.mcp.resources
<!-- en: 9d2e405f89 -->

发现以 URI 寻址的资源，以及可选的 `nextCursor`。

## host.mcp.read_resource
<!-- en: 6ade5ea64e -->

读取一个 MCP 资源，以标准的 `contents` 块返回。

## host.mcp.prompts
<!-- en: 9e95c5d294 -->

发现可复用的提示词（prompt），以及可选的 `nextCursor`。

## host.mcp.get_prompt
<!-- en: 560feabbc7 -->

将一个 MCP 提示词渲染为标准的消息块。

## host.mcp.call
<!-- en: 8284453702 -->

调用连接器上的一个工具，返回 `{is_error, text, raw}`。

## host.compute
<!-- en: 83d2365a6d -->

`host.compute` 负责远程计算的分派，`host.compute.create(target)` 返回 `ComputeInstance`。

生命周期（都在 Python Cell 里）：准备输入文件 → `c = host.compute.create("<provider>")`（例如 `"ssh:myhost"`、`"byoc:nvidia"`）→ `c.submit_job(command=..., intent=..., inputs=[{src, dst_filename}, ...])` 或 `c.call_command(cmd, intent=...)`。`submit_job` 只接受关键字参数，且 `command` 必填。作业在远程运行，Cell 会立即返回；要在之后的 Cell 中轮询 `.result()`，才会把输出收取到你的工作区。输出不会自动收取。

## host.compute.create
<!-- en: 05ae0cf7e8 -->

为一个已注册的提供方目标创建 Compute 句柄。

- `provider` —— 目标字符串，例如 `"ssh:<alias>"` 或 `"byoc:nvidia"`。
- `provider_params` —— 可选，提供方特定的 dict（`image`、`gpu`、`model`、`volumes` 等）。

返回一个 `ComputeInstance`，带有 `submit_job` / `call_command` / `download` / `upload` / `attach_job` 方法。

## host.compute.set_concurrency_limit
<!-- en: 8b0f8a4681 -->

为整个会话（以编排者为根的 frame 树）设置运行中（live）计算作业数量的上限。

任何 frame 都可以调低它；只有编排者（根 frame）可以调高它。子智能体自动继承。超出上限的提交会以 `error_kind="session_concurrency_full"` 被拒绝；`submit_job` 默认（`on_full="wait"`）会以带抖动的退避方式重试。

## host.compute.status
<!-- en: bf753ca410 -->

返回本会话根 frame 的 `{live, limit, daemon_live, provider_caps}`。

未设置上限时 `limit` 为 `None`。`provider_caps` 是每个已启用提供方自身的最大并发上限。

## host.compute.reconcile
<!-- en: 4a6208a648 -->

返回守护进程上次停止时仍在运行的作业。

远程作业比守护进程活得更久，因此重启后可能发现并非由它启动的作业仍在运行。返回 `{recovered: [{job_id, provider, status, receipt, hint}], count}`。

不会重新提交任何作业：一个作业可能仍在运行，也可能已经结束，猜错的代价要么是重复计费，要么是丢失结果。请用 `.result()` 轮询恢复出来的作业——它可能在守护进程停机期间已经完成。

## host.compute.job_history
<!-- en: 788890fe3e -->

返回单个作业只追加、带序号的事件流。

形如 `{job_id, events: [{seq, kind, at, payload?}]}`。状态说明作业现在处于哪里；事件流说明它是如何走到那里的。

## host.lineage
<!-- en: c221f04e2d -->

`host.lineage` 提供 `host.lineage[version_id]` 访问器和血缘图遍历。

## host.lineage.__getitem__
<!-- en: 247e761792 -->

返回单个版本的血缘记录：`host.lineage[version_id]`。

包含 `artifact_id`、`filename`、`checksum`、`frame_id`、`producing_cell_id`、生成该版本的 Cell 的 `code`，以及该 Cell 读取的 `inputs`；这些键也可以作为属性读取。

## host.lineage.graph
<!-- en: 79ccc14023 -->

从一个版本出发遍历血缘图，返回 `{root, nodes, edges}`。

`direction="up"` 沿输入方向遍历，`"down"` 沿由它派生出的内容遍历。遍历始终有上限：省略时 `max_depth` 为 32，`max_nodes` 为 500。提前停止时结果中会出现 `truncated: True`。

## host.endpoints
<!-- en: 742ff6af5b -->

`host.endpoints.*` 是受管推理端点的命名空间。

## host.endpoints.list
<!-- en: 17ceba4dea -->

返回所有已注册端点的记录。

## host.endpoints.free_port
<!-- en: 7008557bab -->

从 20000–29999 区间预留一个空闲端口（端口即互斥锁）。

## host.endpoints.register
<!-- en: 813506d29e -->

注册或更新一个端点，返回 `{name, url, port, status}`。

以 `https://` 开头的 `url` 记为远程端点。其余情况都是本地端点：它会获得一个 `port`（沿用已有记录中的端口，否则分配一个空闲端口）、`start`/`stop` 脚本和一个 `live` 路由（默认 `/health`）。以未改变的配置重新注册时返回 `changed: False`；配置有改动时，会以 `awaiting_approval` 状态并附带 `approval` 块存储，直到获得批准。

## host.endpoints.status
<!-- en: b5d3ed995f -->

返回单个端点的存储记录；名称未知时报错。

## host.endpoints.probe
<!-- en: 61b128f725 -->

轮询 `live` 路由是否返回 HTTP 200，得到 200 时将状态切换为 `'live'`。

## host.credentials
<!-- en: 00e42285a3 -->

`host.credentials.*` 是密钥保险库，内容从不持久化。

## host.credentials.set
<!-- en: 9250cefd02 -->

把一个密钥存入会话的内存保险库。

覆盖同名密钥会使它所有未兑现的租约失效。

## host.credentials.get
<!-- en: 052426bc4a -->

返回密钥的值：相当于执行一次 `issue` 并立即兑现。

## host.credentials.issue
<!-- en: 123f6333eb -->

为一个密钥签发一次性租约：`{token, expires_in, ...}`。

租约绑定到申请它的那个动作，并在 `ttl_seconds`（最多 300）秒后过期。只有 `redeem` 才会交出密钥的值。

## host.credentials.redeem
<!-- en: e24b67bc77 -->

消耗一个租约并返回 `{name, value, purpose}`。

令牌只能使用一次，且只能由它被签发给的那个动作使用；未知、已过期或已使用的令牌会报错。

## host.credentials.list
<!-- en: 9dba327168 -->

返回已存储密钥的名称，从不返回它们的值。

## host.app
<!-- en: c1cce76d61 -->

`host.app.*` 负责在界面上渲染卡片。

## host.app.render
<!-- en: c1c731d679 -->

向会话的应用界面添加一张卡片，返回 `{ok, tile_id}`。

超过 256,000 个字符的 payload 会被拒绝，而不是截断。会话保留最近的 200 张卡片；一旦有较早的卡片被丢弃，结果中会带有 `dropped` 计数。

## host.app.tiles
<!-- en: fdc991c48a -->

返回本会话当前保留的卡片，按从旧到新排列。

## host.env
<!-- en: 7d18d108f7 -->

`host.env.*` 用于查看和选择预构建的运行环境。

有几个环境开箱即用（通用数据科学、结构生物学、系统发育学、R）。用 `host.env.use("struct")` 选一个已经包含所需内容的环境，而不是每个任务都往某个内核里 pip 安装。

## host.env.list
<!-- en: 45ed7a51c2 -->

返回预构建环境列表（名称、语言、`python_version`、主要包、描述），以及当前内核正在使用哪一个。

传入 `packages` 时，还会给出每个环境已有和缺少哪些包，以及推荐的环境（`recommend`）。返回 `{environments:[…], current, recommend, missing}`。

## host.env.use
<!-- en: ce10a9ce2b -->

将 notebook 内核切换到某个预构建环境，供之后的 Cell 使用。

请在单独的 Cell 中调用它，然后在新的 Cell 中导入（切换在下一个 Cell 之前生效）。`reason`（可选，一句话）会在切换需要审批时展示给用户。返回 `{ok, env, note}`。

## host.env.list_dependencies
<!-- en: 8b7d766ffd -->

返回 `packages` 中的哪些包在各个环境中缺失。它是 `list(packages)` 的别名，为兼容而保留。

## host.env.create
<!-- en: 23aa361c8b -->

当没有任何预构建环境包含所需包时，用 pip 把额外的包安装到当前内核中。

应优先使用 `host.env.use()`。返回 `{name, installed, ok}`。

## host.science
<!-- en: ddce3b0786 -->

对公共数据库进行结构化的发现与检索。

所有结果共用稳定的 `{id,title,url,type,attributes}` 记录结构，因此代码 Cell 无需抓取各提供方特有的页面就能关联不同来源。

## host.science.list_databases
<!-- en: fc8a237ce9 -->

返回可检索的数据库：`{domain, count, databases}`。

`domain` 取 `all`、`biology`、`chemistry`、`literature`、`ml` 或 `physics`。在设置中关闭的数据库不会列出。

## host.science.search
<!-- en: 87af780a03 -->

检索一个数据库，返回 `{results, next_cursor, provenance}`。

`database` 是 `list_databases` 给出的 id。`limit` 取 1–50，查询最多 500 个字符，`timeout` 取 1–120 秒。把 `next_cursor` 作为 `cursor` 传回即可获取下一页。数据库不支持的过滤条件会报错，而不是被忽略。`provenance` 记录来源、请求 URL 和检索时间。有 `note` 时，它说明数据源漏掉了什么或没有找到什么：没有拿到详情的论文、检索时没有用上的词，或它没有记录的标识符。

## host.Segment
<!-- en: c58268a792 -->

用于标记一个显式的、具有科学意义的分段的上下文管理器。

## host.Segment.observe
<!-- en: 04b72a177b -->

向这个处于打开状态的分段的记录追加一条观测。

## host.Segment.set_output
<!-- en: 550f390f05 -->

记录该分段的输出值。

## host.Segment.segment_id
<!-- en: f8044e4e56 -->

分段的 id；分段开始之前读取会抛出异常。

## host.Segment.episode_id
<!-- en: 2752535f0a -->

该分段所属 episode 的 id。

## host.Segment.close
<!-- en: 06d0318d53 -->

以一个最终的 `status` 关闭该分段。

离开 `with` 块时会以 `completed` 关闭它；若有异常逸出，则以 `failed` 关闭。`open` 不能作为关闭状态。

## host.SkillGuidance
<!-- en: ee86edeae4 -->

`host.load_skill` 的返回值：结果 dict，可以像其文本一样切片。

模型会写出 `print(host.load_skill(name)[:3000])` 来取指导内容的前 3,000 个字符，而普通 dict 对此会抛出 `KeyError: slice(None, 3000, None)`。对它切片得到的是 `content` 的对应切片；所有键以及 dict 的其他行为都保持不变。

## host.SkillGuidance.__getitem__
<!-- en: 7c799f374d -->

传入切片时，返回 `content` 的对应切片；其他键按普通字典查找。

## host.LineageEntry
<!-- en: 1500c58a0c -->

`host.lineage[vid]` 的返回类型：一个支持属性访问的 dict。

## host.ComputeInstance
<!-- en: d1c77a0911 -->

面向单个提供方的分派句柄。

用 `create()` 绑定一次即可。只有 `submit_job()` 自带审批弹窗；`call_command()`、`upload()` 和 `download()` 都没有。对 `byoc:*` 提供方，请向 `create()` 传入 `provider_params`，例如 `create('byoc:nvidia', provider_params={'nvidia': {'model': 'boltz2', 'gpu': 'A100'}})`。`timeout`（容器存活时间，单位秒）可选；省略时取该提供方在设置中的默认值。

## host.ComputeInstance.submit_job
<!-- en: 488d306cac -->

暂存输入、写出作业脚本并分派作业。

需要审批。分派后立即返回。当会话设置了 `set_concurrency_limit` 且上限已满时，Host 会以 `error_kind="session_concurrency_full"` 拒绝，此时由本次调用的 `on_full` 决定如何处理：`"wait"`（默认）以带抖动的指数退避重试，直到有空位；`"raise"` 立即抛出 `SessionConcurrencyFull(live, limit)`。

打印返回的 Job（它的 repr 就是恢复用的句柄），然后结束该 Cell。在之后的 Cell 中调用 `.result()` 轮询；正是这次调用去探查远端并收取输出。Host 不会在后台代为执行任何操作，所以从未被轮询的作业永远不会被收取。

对 byoc 提供方，第一次 `submit_job()` 会创建容器，之后的调用复用该容器（权重和缓存保持预热），换一个句柄也一样。每个作业都从容器里自己的新目录开始，只收取其中的 `./out/` 和日志。同时运行的作业共用 GPU 和内存，所以作业 N+1 如果需要独占，就等 `.result()` 报告作业 N 已到终态后再提交。要留给后面作业用的东西放在 `/work/cache`。

- `intent` —— 必填，审批弹窗中的一行标题；写明工具、目标和规模，例如 `intent='run boltz2 on 3 seqs (A100, ~8min)'`。
- `command` —— 作业脚本，由 bash 运行。不会经过调度器：`#SBATCH` 之类的指令只是注释。当前目录是为每个作业新建的工作目录；用 `'./<dst_filename>'` 引用输入。
- `inputs` —— 仅限 byoc。ssh 会拒绝它：请先用 `upload()` 逐个上传文件，再按它在主机上的路径读取。列表，元素可以是 `{src, dst_filename}`（工作区相对路径）或 `{version_id, dst_filename}`（按版本 id 指定的产物），都从本机暂存。裸字符串元素 `'path/to/file'` 会被转换为 `{'src': 'path/to/file'}`。`dst_filename` 是纯文件名（不含 `'/'`）；输入以平铺方式暂存到工作目录根下。
- `outputs` —— glob 列表。裸字符串表示重点文件（featured）；`{glob, visibility: 'hidden'}` 表示诊断文件；`{glob, residency:'remote'}` 表示留在远程主机上（仅限 SSH 提供方）。
- `harvest` —— `{exclude:['work/**'], max_file_mb, max_total_mb}`。
- `timeout_seconds` —— 可选，单个作业的失控保护（别名：`timeout=`、`timeout_s=`）。
- `environment` —— 远程环境名（别名：`env=`）。
- `credentials` —— 凭据名称列表（例如 `['HF_TOKEN']`），从 Host 的凭据存储转发到远程作业的环境变量中。由 Host 解析；智能体永远看不到这些值。仅限 byoc。
- `on_full` —— `"wait"`（默认）或 `"raise"`。
- `idempotency_key` —— 调用方为这项逻辑工作选定的 id。以相同的键再次提交会被拒绝，返回 `error_kind="duplicate_request"` 并指明原作业，守护进程重启后也是如此。只要有可能重试，就应传入它：没有它就无从区分一次重试和一个真正的新作业，重试会变成第二次远程运行。
- `resource_request` —— 可选，与提供方无关的准入请求，包含 `cpu_cores`、`gpu_count`、`gpu_memory_gb`、`max_wall_time_ms`、`priority` 和 `budget_group`。当会话提供了持久化的资源准入控制器时，放不下的请求会在提交给提供方之前被拒绝。

## host.ComputeInstance.call_command
<!-- en: 7e438dc7a7 -->

在远程主机上同步执行一条命令（60 秒，64KB 上限）。

本身没有审批弹窗。用于查看远程主机的情况，而不是分派作业（分派请用 `.submit_job()`）。需要 `module`/`conda` 出现在 `PATH` 上时，设置 `login_shell=True`。返回 `{stdout, stderr, exit_code}`；当远程主机产生的输出超过读取端保留的量时，还会附带 `stdout_truncated=True` 和一条 `hint`——被截断的是输出，而不是命令本身；请把输出写到文件里再收取。

## host.ComputeInstance.download
<!-- en: 869ced59cb -->

把远程主机上的一个文件复制到你的工作区（仅限 ssh，上限 512MB）。

`remote` 可以是远程主机上任意可读的绝对路径。不论是什么路径，下载本身都没有审批卡片。`local=None` 时以文件的 basename 保存。

## host.ComputeInstance.upload
<!-- en: 5a6722c95d -->

把工作区中的一个文件复制到远程主机上的某个路径（仅限 ssh，上限 512MB）。

ssh 主机上的作业就是这样得到输入的；对 byoc，由 `submit_job(inputs=[...])` 暂存。

## host.ComputeInstance.close
<!-- en: b434fc7903 -->

终止该句柄的容器（byoc），取消仍在运行的作业。它们在 ssh 主机上的工作目录会留下。

每个句柄都应以 `close()` 结束，并在其最后一个作业之后调用。对 byoc，容器由各个句柄共用，别的句柄仍在里面运行的作业也会随之结束。容器不论空闲多久都会一直计费，直到 `close()`；只有 Modal 会在它的寿命结束时自行终止它。请在 `.result()` 报告作业已到终态、确认已收取输出，并且保存了 glob 未覆盖的内容之后再关闭。已经结束却没有被轮询过的作业会先收取输出，再列在 `already_terminal` 下。沙箱已停止、或提供方不认识它，因而无从询问的作业，不会由此结束：只有 `job.cancel()` 才会放弃它。

## host.ComputeInstance.attach_job
<!-- en: ef925a6b14 -->

恢复在之前某个 Cell 中提交的作业。

该作业会由本实例跟踪，因此 `.close()` 也会清理它；之后的 `submit_job()` 会复用它的容器。

## host.ComputeJob
<!-- en: 270a060428 -->

表示一个已提交的作业。

由 `ComputeInstance.submit_job()` 返回；之后可通过 `host.compute.create(provider).attach_job(job_id)` 恢复。

## host.ComputeJob.job_id
<!-- en: 262ad0f99f -->

提供方为该作业分配的 id；之后可把它传给 `attach_job`。

## host.ComputeJob.exit_code
<!-- en: 3b2f125b8b -->

返回作业到达终态后的退出码；尚不可用时只警告一次。

## host.ComputeJob.status
<!-- en: 68ce823809 -->

最近一次 `result()` 调用得到的状态；在第一次调用之前为 `submitted`。

## host.ComputeJob.workdir
<!-- en: 208e286241 -->

作业在远程主机上的工作目录绝对路径（位于 scratch 下）。

取自提交或 `result()` 的响应；对通过 `attach_job` 恢复的作业，在调用 `result()` 之前为 `None`。

## host.ComputeJob.result
<!-- en: 94b6d7902e -->

轮询作业一次，适用于所有提供方类型（`ssh:*`、`byoc:*`）。

推动作业向前的正是这次调用。它会探查远端，并在作业到达终态后把输出收取到 `hpc/<job_id>/`。后台不会发生任何事：没有守护进程轮询器，也没有通知。要等待长时间运行的作业，请在之后的 Cell 中再次调用 `.result()`，直到 `status` 到达终态。

作业仍在运行时返回 `{'status': 'running', ...}`。到达终态后返回 `{status, exit_code, output_files, featured_files, left_on_remote, left_on_remote_files?, remote_workdir, stdout_tail?, stderr_tail?, job_wall_s?, ...}`。在 `status='failed'` 或 `status='timed_out'` 时不会抛出异常——请读取 `exit_code` / `error_kind`。

## host.ComputeJob.cancel
<!-- en: 489298ca20 -->

终止正在运行的作业（在 ssh 主机上，先向它的进程发 `SIGTERM`，再发 `SIGKILL`；对 byoc，是销毁它的沙箱）。

这是唯一能杀掉作业的操作——用户的 Stop 按钮、内核崩溃或 Cell 结束都不会自动取消作业；远程工作会继续运行并持续计费，直到你轮询到它的终态或取消它。当你确实想停止远程工作时，调用它（或 `c.close()`）。

已经结束的作业不会被取消，而是先收取它的输出：`status` 是它的真实结局，并带有 `conflict`，之后 `.result()` 会返回这些文件。没有留下退出码的作业记为 `failed`，结局未知。

对 byoc，取消会销毁沙箱，其中的作业全部随之结束：`released` 列出一起停止的其他作业，`already_terminal` 列出此前已经结束、先收取了输出的作业。下一次 `submit_job()` 会在新的沙箱里运行。

如果那个沙箱已停止，或提供方不认识它，就无从询问里面的作业，`reason` 会说明这一点。只有在这之后的取消才会放弃它们，而且是一次全部放弃。

抛出的错误若带有 `.indeterminate is True`（或其 `error_kind` 属于封闭的“取消结果不确定”集合），表示远端没有确认已停止。不要把这种情况当作已取消。

## host.SessionConcurrencyFull
<!-- en: 5a0ac08f38 -->

在本会话的 `set_concurrency_limit` 上限已满时，由 `submit_job(on_full="raise")` 抛出。

带有 `.live` 和 `.limit` 属性。

## host.DelegationResult
<!-- en: 638cc818b9 -->

单个子智能体的结果信封；打印时显示为一行的表格。

## host.DelegationResult.raw
<!-- en: 853a15f86b -->

以普通 dict 形式返回完整的结果信封。

## host.DelegationResults
<!-- en: 3170064ac0 -->

一次扇出委派的全部结果，按调用顺序排列；打印时显示为表格。

## host.DelegationResults.raw
<!-- en: fea7326df5 -->

以普通 dict 列表形式返回全部完整的结果信封。

## tools.list_dir
<!-- en: dbd192cde8 -->

只列出工作区中某一个目录的条目。要查看 Skill 清单，请使用 `list_skills`。

## tools.read_text_file
<!-- en: a8593c4dd9 -->

读取工作区中的一个 UTF-8 文本文件，可以只读其中一段行范围。

## tools.write_file
<!-- en: 0734516615 -->

用给定内容创建或覆盖一个工作区文件。

## tools.glob_files
<!-- en: 07aa478c2d -->

按 glob 模式查找工作区文件，例如 `**/*.csv`。

## tools.content_search
<!-- en: f7415d05d5 -->

用正则表达式搜索工作区文件的内容。

## tools.edit_file
<!-- en: 8a2f43e968 -->

替换工作区文件中一段精确匹配的字符串（除非使用 `replace_all`，否则该字符串必须唯一）。

## tools.project_list_dir
<!-- en: a91905656b -->

列出关联到本会话的本地项目文件夹中的一个目录。路径相对于项目文件夹；源文件是只读的。

## tools.project_read_file
<!-- en: c5f1d6f888 -->

读取关联项目文件夹中的一个 UTF-8 文件，或其中有界的一段行范围，路径相对于项目文件夹。二进制文件或数据文件应先用 `project_import_file` 导入，再做分析。

## tools.project_glob
<!-- en: 4f346914f8 -->

按 glob 模式在关联的项目文件夹中递归查找文件，例如 `**/*.csv`。路径相对于该文件夹。

## tools.project_grep
<!-- en: 92d2c60d18 -->

在关联的项目文件夹中递归搜索 UTF-8 文件的内容。使用正则表达式，可选按文件名 glob 过滤。

## tools.project_import_file
<!-- en: 8703f62226 -->

把关联项目文件夹中的一个文件复制到本会话，供 Python/R 分析使用，保留源文件的原始字节，并记录 SHA-256 来源信息。`source_path` 相对于项目文件夹；`path` 默认为 `project-inputs/<source_path>`。从不修改源文件。

## tools.env_list
<!-- en: f4466e678b -->

列出预构建的运行环境（可选：检查包的覆盖情况）。

## tools.env_use
<!-- en: 27440b28d0 -->

排队将内核切换到一个指定名称的预构建环境。

## tools.env_create
<!-- en: f249d2efc9 -->

向内核当前运行所在的环境安装额外的包。需要用户审批；从不改变已安装包的版本。

## tools.env_create_task
<!-- en: 0e9c4d6a60 -->

根据一份明确的 conda-forge 包列表，在 OpenAI4S 的数据目录中为当前任务新建一个环境，并从下一个 Cell 起把会话的 Python 内核切换到它。仅当 `env_list` 列出的环境都不具备任务所需时才使用；每次创建都需要用户审批，构建可能需要几分钟。

## tools.web_search
<!-- en: 1f5074ef47 -->

实时网络搜索：配置了 Ollama 云端密钥时使用 Ollama，其次在有 Agent Plan Key 时使用豆包搜索（Doubao Search），否则使用内置搜索引擎。返回 `{title, url, snippet}`。

## tools.web_download
<!-- en: 1eeeb52e26 -->

把一个 URL 下载为工作区中的文件。用于 `web_fetch` 无法表示为文本的二进制或归档内容。

## tools.web_fetch
<!-- en: 9dd6c78b18 -->

抓取一个 URL，并以 `markdown`、`text`、`html` 或 `json` 形式返回其内容。JSON 响应只显示其结构和前几项；要取得具体的值，请传入 `fields`。

## tools.verify_dois
<!-- en: e291c5dc25 -->

一次调用对照注册记录核验最多 100 个 DOI（依次查询 Crossref、DataCite、doi.org）：逐个给出该 DOI 是否已注册，它的标题、年份、期刊和类型，以及是否已被撤稿、更正或带有关注声明（expression of concern）。

核验他人引用的文献时，应把它以 `{doi, title, first_author, year}` 的形式放入 `references`，而不是放入 `dois`；这样当某个 DOI 的记录中标题、第一作者或年份与之不同时，会报告为 `MISMATCH`。结果行按顺序返回：先是 `dois`，然后是 `references`。

## tools.web_fetch_many
<!-- en: 050130ccc7 -->

一次调用最多读取 20 篇论文或网页，每份文档返回一行。

- `dois`：取开放获取全文（Europe PMC、PMC、bioRxiv/medRxiv），没有全文则取摘要，并附带章节标题。
- `urls`：每个页面都经由 `web_fetch` 读取。
- `find`：在每份文本中计数并摘录的词语，用于比较论文（例如每篇各用了哪些方法）。

## tools.science_list_dbs
<!-- en: ae57f8a73e -->

列出结构化的公共科学数据库，以及它们的查询提示和过滤条件。

## tools.science_search
<!-- en: 980d3b9652 -->

在一个受支持的科学数据库中搜索，返回规范化的、带类型的记录。

## tools.science_import_dataset
<!-- en: 9304b13ecc -->

在分析之前，把一个明确选定的开放 Zenodo 数据集文件导入为不可变的产物。需要提供来自 `science_search` 的确切记录 ID、文件键（file key）、声明的大小和校验和，以及工作区路径和字节预算。导入时会重新获取声明信息并校验字节。仅在 Web 原生动作中可用。

## tools.search_capabilities
<!-- en: b245f51d42 -->

搜索隐藏的控制工具能力组，并为本会话激活匹配的工具。

## tools.list_skills
<!-- en: 39aae4e749 -->

返回一份概览：精确的 Skill 总数、精选 Skill 的名称，以及每个内置合集一条 id 与规模摘要。要列举某个合集，用 `collection=<id>` 和 `offset=0` 再次调用；对返回的每个名称调用 `load_skill`，然后只要返回结果中仍有 `next_offset` 字段，就从该位置继续。不要使用工作区文件工具。

## tools.search_skills
<!-- en: c3f01d525c -->

查找相关的 Skill，并按需加载它们完整的做法说明。

## tools.load_skill
<!-- en: b6ad111ef6 -->

按名称加载一个 Skill 完整的 `SKILL.md` 指南。

## tools.read_skill_file
<!-- en: f875f11759 -->

按相对路径读取某个 Skill 目录中的一个文件（例如 `references/data_contracts.md`、`examples/config.yaml`）。用于读取已加载的 `SKILL.md` 要求阅读的参考文档；`SKILL.md` 本身请用 `load_skill` 加载。不要使用工作区文件工具：Skill 目录不在工作区中。

## tools.skill_status
<!-- en: c345a5a02e -->

查看某个 Skill 在一个作用域中当前生效的版本和安全清单（manifest）。

## tools.skill_history
<!-- en: 7145baebfb -->

列出不可变的版本，以及安装、发布和回滚事件。

## tools.rollback_skill_version
<!-- en: 486322ff88 -->

把一个可写的个人或项目 Skill 回滚到某个保留的版本。内置 Skill 不可变。

## tools.memory_search
<!-- en: a21424090e -->

按主题搜索用户的长期记忆（偏好、关于其工作的事实、项目约定），例如 `plot style` 或 `survival analysis`。如果用户以前可能说明过某项任务的约定，应在该任务开始时、再次询问用户之前先调用它。最多返回 10 条来自本项目和全局层的简短条目，每条都带有 `memory_update` 和 `memory_forget` 所需的 `memory_id`。

## tools.memory_update
<!-- en: 065b6114f6 -->

更正本项目或全局层中一条有误或过时的已保存记忆（由审阅者或用户指出，或本次任务证明并非如此）。先用 `memory_search` 找到它，再传入它的 `memory_id`，以及更正后的 `content`（一句简短的话）和/或 `block`。用户会在对话中看到这次修改，并可以撤销。

## tools.memory_forget
<!-- en: 5c4c1f0184 -->

遗忘本项目或全局层中一条已保存的记忆：它有误、不再成立，或用户要求忘掉它。先用 `memory_search` 找到它，再传入它的 `memory_id`。此后所有会话都不再使用它；用户会在对话中看到这一操作，并可以撤销。若只是修正措辞，请改用 `memory_update`。

## tools.list_artifacts
<!-- en: 6b13f57e22 -->

列出或搜索带版本的产物及其元数据。

## tools.get_artifact_metadata
<!-- en: d74e618883 -->

读取一个会话产物及其最新版本或指定的不可变版本的精确元数据。

## tools.list_artifact_versions
<!-- en: 9ccf6f95e9 -->

列出一个归本会话所有的产物的不可变版本。

## tools.save_artifact
<!-- en: 9f2dae625e -->

把一个已有的工作区文件登记为带版本的产物。

## tools.restore_artifact_version
<!-- en: e7f9e155ba -->

把一个历史上的不可变产物快照恢复到工作区，作为新版本，并保留之前的所有版本和血缘。

## tools.query_schema
<!-- en: 332c988c3e -->

列出可读的 Store 表及其列。

## tools.query
<!-- en: 23a6df7214 -->

在白名单内的 Store 表上运行有界的只读 SQL `SELECT` 或 CTE 查询。

## tools.frames
<!-- en: ee182f54ff -->

浏览、搜索或查看已持久化的智能体或会话 frame。

## tools.lineage_get
<!-- en: e96263b5da -->

获取一个产物版本的来源信息及其直接输入。

## tools.lineage_graph
<!-- en: 0f4df256f2 -->

沿上游或下游方向遍历产物版本的血缘。

## tools.read_todos
<!-- en: d607370b36 -->

读取当前会话的轻量待办列表。

## tools.write_todos
<!-- en: a9e724116b -->

用带有明确进度状态的列表替换会话的待办列表。

## tools.read_plan
<!-- en: 11d00c54b4 -->

读取已批准的计划及其各步骤的实时状态。

## tools.review_status
<!-- en: 2594577736 -->

读取当前会话的证据审查配置，以及有界的审查结论历史。

## tools.update_plan_step
<!-- en: bf4883fa5f -->

用观察到的进展更新已批准计划中的一个步骤。步骤结束时，给出它的一行结果（关键数字或发现），该结果显示在步骤下方。

## tools.ask_user
<!-- en: 8096583275 -->

在行动之前向用户提出最多 4 个问题，每个问题带 2 到 4 个选项（标签、可选的描述、优点、缺点；最多把一个选项标为推荐）。用户也可以用自己的话回答，或交给智能体决定。

适用于两种情况：某个设计选择会改变结论，而请求本身没有确定它；或者被某个约束阻塞（例如请求的导出格式缺少所需的库、某个主机或下载被拦截），而仍有几条可行路线。此时应把这些路线作为选项提出，而不是以一段文字提问来结束本轮次。其他情况下直接作出决定并说明。在计划模式下，这是唯一可以调用的工具。

## tools.session_status
<!-- en: 7176050792 -->

查看当前会话的分支、检查点和恢复状态。

## tools.create_checkpoint
<!-- en: a23a455945 -->

为当前的科研会话创建一个不可变的检查点。

## tools.fork_session
<!-- en: e231d699a0 -->

从恰好一个检查点、Cell 或消息游标处分叉当前会话，生成一个隔离的、仅供查看的分支。

## tools.revert_preview
<!-- en: 5a856ce467 -->

预览回退到某个检查点时，工作区、Notebook、产物和状态会发生的确切变化；此工具从不实际执行回退。

## tools.pending_permissions
<!-- en: 56bb173c2c -->

列出当前会话中尚未处理的人工审批请求。

## tools.delegate_task
<!-- en: 4506302a38 -->

把一个自包含的任务委派给子智能体或专家智能体。交代任务时分四部分：`context`（已知和已完成的内容、确切的文件路径）、`task`（要做的那一件事、确切的命令）、`output_format`（要返回的字段或文件，并附上行数之类的检查）和 `constraints`（不要做什么）；并给它起一个简短、彼此可区分的标题。

## tools.list_children
<!-- en: 9bd44bcce3 -->

列出直接子智能体及其当前状态。

## tools.collect_children
<!-- en: b223a4c079 -->

在一个总的等待预算内收集子智能体的结果；超时不会停止子智能体。省略 `child_ids` 时收集全部直接子智能体；传空列表时一个都不收集，立即返回。

## tools.stop_child
<!-- en: 4df9132450 -->

按确切的 ID 取消一个正在运行的直接子智能体。

## tools.send_child_message
<!-- en: de3f9769af -->

向一个正在运行的直接子智能体发送引导上下文。

## tools.exec_background
<!-- en: df1632cefe -->

把一个长时间运行（数分钟或更久）的 Python 作业提交给独立的后台工作进程。不用于普通代码：要立即运行 Python，应回复一个标注为 `python` 的围栏代码 Cell，且不调用任何工具；它会在持久的前台内核中运行。

Web 会话在工作进程启动前写入一条持久回执（记录代码的 SHA-256，而非源码），并报告 `persistent` 为 `true`。CLI 或子智能体的作业报告 `persistent` 为 `false`，只保存在内存中。守护进程重启后，未完成的 Web 作业显示为 `outcome_unknown`，且不会被重放。

## tools.exec_list
<!-- en: b9882f4359 -->

列出后台执行作业及其当前状态。Web 会话会把内存中的作业与本会话的持久回执合并。`outcome_unknown` 表示没有任何存活的作业持有一条未完成的回执：守护进程已重启，或当前进程已不再持有该作业。该作业没有被重新运行。

## tools.exec_peek
<!-- en: 611dabff2d -->

读取一个后台作业累积的标准输出和状态。`persistent` 为 `true` 时是会话回执，包括没有存活作业持有它时的 `outcome_unknown`。`persistent` 为 `false` 时是进程内作业（CLI 或子智能体）。

## tools.exec_wait
<!-- en: ecd91ea88c -->

等待一个后台作业结束，而不是用 sleep Cell 轮询它。等待期间不占用内核。作业结束或超过 `timeout_s`（默认 600，最多 3600）时返回；用户发送消息或停止本轮次时提前返回。`ended_by` 说明是哪一种情况。返回内容包括状态、`duration_s` 和输出的最后几行（`output_tail`）；完整输出请用 `exec_peek` 获取。

## tools.exec_interrupt
<!-- en: a5bb580c85 -->

按确切的执行 ID 中断一个正在运行的后台作业。若某条回执没有对应的存活进程，返回 `interrupt_undelivered`，也不会声称停止请求已送达。

## tools.list_mcp_servers
<!-- en: bbec455051 -->

列出已启用的 MCP 连接器服务器。

## tools.list_mcp_tools
<!-- en: 7785e100fd -->

列出一个已启用的 MCP 服务器暴露的工具。

## tools.list_mcp_resources
<!-- en: f0c6cd919d -->

列出一个已配置的 MCP 服务器暴露的资源。

## tools.read_mcp_resource
<!-- en: 704f47d849 -->

从一个已启用的 MCP 服务器读取一个以 URI 寻址的资源。

## tools.list_mcp_prompts
<!-- en: 558c723576 -->

列出一个已配置的 MCP 服务器暴露的可复用提示词。

## tools.get_mcp_prompt
<!-- en: 69eb8b24ae -->

从一个已启用的 MCP 服务器渲染一个指定名称的提示词。

## tools.call_mcp_tool
<!-- en: a676c89b59 -->

在一个已启用的 MCP 连接器服务器上调用一个指定名称的工具。

## tools.request_network_access
<!-- en: 5a2fdc81b7 -->

请求人工审批对某一个域名的出站访问。

## tools.stage_model_asset
<!-- en: 3383f45342 -->

在启动模型后端之前，把一个已有的本地检查点或模型资产导入会话工作区，并计算其 SHA-256。

## tools.accelerator_status
<!-- en: b74274b06c -->

查看本地 GPU，并将其与已配置的 SSH GPU 主机、模型后端就绪状态区分开。

## tools.remote_gpu_status
<!-- en: fd1a7738d7 -->

查看已配置的远程 GPU 主机及其经过验证的能力。

## tools.register_remote_capability
<!-- en: feaf9c6a35 -->

仅在结构化探测成功之后，才登记一个远程服务。

## tools.compute_submit
<!-- en: f52df73d00 -->

向一个已有的提供方提交一个有界的远程计算作业。用返回的 `job_id` 调用 `compute_result` 或 `compute_cancel`。

## tools.compute_status
<!-- en: dc9c3f4148 -->

查看本会话的远程计算容量和存活作业数。

## tools.compute_result
<!-- en: 569a71cfb2 -->

读取一个远程作业当前或最终的结果，并收取已就绪的输出。

## tools.compute_cancel
<!-- en: beded124f1 -->

取消一个指定的、正在运行的远程计算作业。对沙箱类提供方（`byoc:*`），这会销毁沙箱，其中的其他作业也全部随之结束。

## tools.compute_close
<!-- en: 66bb92d6cf -->

释放一个远程计算提供方句柄，并关闭所列出的、属于它的作业句柄。

## tools.define_dynamic_tool
<!-- en: 4f6021f340 -->

为本会话定义一个在沙箱中运行的工具，并对它做冒烟测试。

## tools.list_dynamic_tools
<!-- en: c9d17d2988 -->

列出本会话当前生效的动态工具清单（manifest），不含源代码。

## tools.promote_dynamic_tool
<!-- en: 09fbfb4864 -->

经人工明确审批后，提升一个会话动态工具。

## tools.list_dynamic_tool_versions
<!-- en: 17a4a0c991 -->

列出项目级或全局动态工具的版本、当前生效指针和审计事件。

## tools.activate_dynamic_tool_version
<!-- en: 65cef01093 -->

激活一个不可变的项目级或全局动态工具版本。

## tools.rollback_dynamic_tool_version
<!-- en: 7b664be02b -->

回滚到先前生效的项目级或全局动态工具版本。

## cli.service.install
<!-- en: 7f923e6faf -->

写入服务单元并加载它。

## cli.service.uninstall
<!-- en: c58ecaabc0 -->

卸载服务单元并删除它。

## cli.service.status
<!-- en: 2d31fed7ec -->

显示服务单元是否已安装，以及服务管理器报告的状态。

## cli.service.print
<!-- en: e0b865d8f9 -->

显示服务单元及其命令，不做任何改动。

## cli.env.plan
<!-- en: 849bbdd84b -->

显示将会发生哪些变更，不做任何改动。

## cli.env.apply
<!-- en: 3944cc1545 -->

构建新的一代，验证通过后切换到它。

## cli.env.list
<!-- en: 5e3a0b1a56 -->

列出各代，以及哪一代是当前代。

## cli.env.rollback
<!-- en: d992ec48a8 -->

指向磁盘上已有的某一代。

## cli.env.recover
<!-- en: 566aaee076 -->

崩溃后使用：列出被中断的 `apply` 遗留下来的代，以及是否仍有某次 `apply` 持有锁。

## cli.jupyter.describe
<!-- en: ccaa7ea250 -->

显示适配器的能力和限制。

## cli.jupyter.export
<!-- en: 4a307b7241 -->

导出标准的内核规格（KernelSpec）目录。

## cli.jupyter.install
<!-- en: 392ea3c889 -->

安装供 Jupyter 客户端使用的内核规格（KernelSpec）。

## cli.share.create
<!-- en: 986e4a1b60 -->

把一个会话发布为分享。

## cli.share.update
<!-- en: 1584a6b039 -->

刷新一个分享的快照。

## cli.share.list
<!-- en: 56529879cb -->

列出所有分享。

## cli.share.revoke
<!-- en: 945b25e2ae -->

撤销一个分享。

## cli.share.enable
<!-- en: a05b784526 -->

启用分享功能。

## cli.share.disable
<!-- en: 93094e03ec -->

关闭分享功能（已有分享保持离线）。

## cli.share.status
<!-- en: 38939b49d5 -->

显示隧道状态。

## cli.share.import
<!-- en: 06f448c9c2 -->

通过 URL 导入一个分享的会话。

## cli.cluster.submit
<!-- en: 786d7b8010 -->

提交一个批处理作业。

## cli.cluster.list
<!-- en: cf1b10a0fe -->

列出批处理作业。

## cli.cluster.cancel
<!-- en: 42abacfdc5 -->

请求取消一个作业。

## cli.cluster.logs
<!-- en: e030f05caf -->

显示一个作业输出的末尾部分。

## cli.cluster.profiles
<!-- en: 8b7e890ac6 -->

显示已配置的集群配置。

## cli.user.add
<!-- en: 1b2d76d447 -->

创建一个账户。

## cli.user.list
<!-- en: 37f7d8da85 -->

列出所有账户。

## cli.user.disable
<!-- en: e4b6c69f16 -->

停用一个账户，撤销它在线的登录会话，并删除它的个人 LLM 密钥（可用 `user enable` 撤销停用，但密钥不会恢复）。

## cli.user.enable
<!-- en: 67f0b5779f -->

重新启用一个已停用的账户。

## cli.user.reset-password
<!-- en: 7c27537cd2 -->

设置新密码，并撤销在线的登录会话。

## cli.relay.serve
<!-- en: 7351dd9bcd -->

运行中继服务（需在其前面部署 TLS）。

## cli.relay.gen-token
<!-- en: b6ead751f2 -->

打印一个新的发布者令牌。
