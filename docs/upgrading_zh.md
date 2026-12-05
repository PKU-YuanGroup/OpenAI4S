# 升级

[English](upgrading.md)

已经装了 1.0.2、要升到其后版本的，首次启动该版本前读「升级到 1.0.2 之后的版本」。已经装了 1.0.1、要升到 1.0.2 的，读「升级到 1.0.2」。已经装了 1.0.0、要升到 1.0.1 的，读「升级到 1.0.1」；从 1.0.0 直接升到 1.0.2 的，「升级到 1.0.1」和「升级到 1.0.2」两节都要读，第一次打开数据库时会把 schema 从 36 一次迁到 45。已经装了 0.3.1、要升到 1.0.0 的，读「升级到 1.0.0」；从 0.3.1 直接升到 1.0.1 的，「升级到 1.0.0」和「升级到 1.0.1」两节都要读，第一次打开数据库时会把 schema 从 35 一次迁到 43。已经装了 0.3.0、要升到 0.3.1 的，读「升级到 0.3.1」。数据库仍在 0.2.x 的，0.3.1 会在一次打开里把它一直迁到 schema 35：到 schema 32 为止的步骤读「从 0.2.x 升级到 0.3.0」，33 到 35 读「升级到 0.3.1」。跨多个版本升级也是一样：第一次打开会跑完中间所有的迁移，所以要从你所装版本的下一个版本那一节读起，一直读到要安装的版本。从 0.3.0 直接升到 1.0.1 的，也会经过改写已落盘 judge 行的 schema 33（见「升级到 0.3.1」）。1.0.1 之后的每个版本发布前都会实测一条升级路径；实测了哪些数据、哪个通道，以及如何回退，见本页末尾的「发版前如何实测升级」。

## 升级到 1.0.2 之后的版本（schema 45 → 51）

先停守护进程（`openai4s stop`，再用 `openai4s status` 确认），在没有任何进程运行时复制整个数据目录，包括 `openai4s.db-wal` 或 `openai4s.db-journal`：

```bash
cp -a ~/.openai4s ~/.openai4s-before-upgrade-from-1.0.2
```

数据目录在哪里、容器要备份什么，与下面「升级到 1.0.1」一节相同。

第一个打开数据库的命令会把它从 schema 45 迁到 51。这六步迁移各自新增表、列或索引，并在 `schema_migrations` 里记一行。新表一开始是空的，不回填任何数据；1.0.2 存下的任何行都不会被改写或删除：

| 版本 | 新增内容 |
| --- | --- |
| 46 | `repl_admissions`：Notebook 手动单元的提交回执。`POST /frames/{fid}/kernel/execute` 的应答丢失时，浏览器据此查询结果，而不是把这个单元再运行一次 |
| 47 | `memory_review_state`：`memories` 表新增 `status` 和 `evidence` 两列及一个索引。1.0.2 存下的每条记忆都读作 `confirmed`，继续生效；升级后由自动提取提出的记忆是 `pending`，要有人保留或忽略才定下来 |
| 48 | `session_seen_marks`：每个人上次打开每个会话的时间，以及可为空的 `frames.ended_at`。升级前已经结束的会话没有 `ended_at`，所以不会被列为未读 |
| 49 | `usage_purpose`：`llm_usage_calls` 和 `llm_turn_purposes` 两张表，记录每次计量的模型调用用在了哪里。升级前的 agent 调用读作 `unattributed` |
| 50 | `execution_log_egress_blocked`：可为空的 `execution_log.egress_blocked`，即一个单元有多少请求被网络策略拒绝。升级前记录的单元保持 NULL |
| 51 | `memory_replaces`：可为空的 `memories.replaces`，即一条更正提议要替换的那条记忆。只有自动提取从一次更正里提出的提议才带它；升级前存下的记忆都保持 NULL |

和每次升级一样，迁移会先把数据库复制成一个以旧 schema 命名的文件（1.0.2 的数据库是 `openai4s.db.v45.bak`）。到 1.0.2 为止，升级成功后会删除这份副本；从这个版本起会保留它。升级成功后，这份副本改名为 `openai4s.db.pre-upgrade.bak`，放在数据目录里 `openai4s.db` 的旁边（默认是 `~/.openai4s/openai4s.db.pre-upgrade.bak`），下一次升级成功时会被替换，所以最多只有一份。它就是 1.0.2 留下的数据库：占用和数据库一样大的磁盘空间，也带着数据库里的全部内容，包括存在其中的凭据。它保存的是升级之前数据库里的内容，所以升级之后你删除或撤销的东西仍留在这份副本里，直到下一次成功升级替换它或你把它删掉：会话、记忆、以明文存储的凭据，以及遥测同意记录和其中的 `install_id`。恢复这份副本会把它们带回来，包括遥测同意。和数据库一样，只有你的账户能读它，单元读不到；「设置 → 存储」把它计在「其他」里。不再需要时请删除它。它只是数据库，不含数据目录里的其他内容，所以不能代替你在上面复制的那份。升级失败时和以前一样保留 `openai4s.db.v45.bak`，`openai4s.db.pre-upgrade.bak` 保持原样。从 schema 32 或更早（0.3.0 及更早）升级时不保留副本，并会删除已保留的那份，因为这次升级会改写已落盘的 `judge` 行，而副本里仍是原文（见「升级到 0.3.1」）。

不支持降级：1.0.2 遇到 schema 51 的数据库会在写入任何内容之前以 `future_schema` 拒绝打开。要回到 1.0.2：先停掉新版守护进程，把升级后的数据目录挪到一边（请保留它：升级之后新建的内容只在这里），再恢复你复制的那份：

```bash
mv ~/.openai4s ~/.openai4s-after-upgrade
cp -a ~/.openai4s-before-upgrade-from-1.0.2 ~/.openai4s
```

在任何程序打开恢复出来的副本之前，先装回 1.0.2：PyPI 用 `python -m pip install "openai4s[science]==1.0.2"`。

API 客户端能看到的变化：

- `POST /frames/{fid}/kernel/execute` 可选接收 `client_request_id`（32 位小写十六进制；不能与 `execution_id` 同时出现，也不能带 `wait:true`）。此时执行 ID 由服务端分配，202 还会带上 `admission_state`、`client_request_id` 和 `branch_id`；`GET /frames/{fid}/kernel/admissions/{client_request_id}` 回答它后来怎样了。不带这个字段的请求得到与 1.0.2 完全相同的响应。
- 工作台的 Notebook 改为发送 `client_request_id`，不再自己提供 `execution_id`。
- 记忆要先经人确认才生效。每条记忆都带 `status`。人或 agent 写入的记忆和以前一样是 `confirmed`；自动提取得到的、以及完成结果在 `project_facts` 里列出的是 `pending`，如果是只有一个会话提出过的、关于用户本人的说法，则是 `held`，在有人保留之前不会放进提示词；`GET /memory` 和 `GET /memory/search` 只列出已生效的记忆。`GET /memory/pending` 列出等待决定的条目。`POST /memory/{id}/confirm` 和 `POST /memory/{id}/dismiss` 做出决定，对不在等待审阅的条目回答 409 `memory_not_pending`。`POST /memory/{id}/restore` 让一条被遗忘的记忆重新生效（其他条目回答 409 `memory_not_forgotten`），`POST /memory/{id}/move` 把一条记忆移到另一个范围或类别下（没有任何变化时回答 400 `memory_no_change`）。某一轮提出了记忆时，会话的事件流里会有一个 `memory_proposed` 事件。
- `GET /frames/{fid}/review-settings` 及其 `PATCH` 带上 `memory_enabled`（本会话的记忆开关）、`memory_global`（设置里是否整体开启了记忆；`PATCH` 不能改它）和 `specialists`（每个专家，以及本会话能否委派给它）。
- `GET /frames` 的每一行带上 `awaiting_answer` 和 `current_step`：正在运行的那一轮当前所处的步骤，形如 `{kind, title}`；模型正在选择下一步动作时，以及会话没有在运行时，它是 null。`GET /frames/{fid}/status` 同样带上 `awaiting_answer`。
- `GET /attention` 的 `source_kind` 多了三种卡片：`question` 表示某一轮在等回答，`failed` 和 `finished` 表示会话的最后一轮已经结束、而调用者此后还没有打开过它。它们的 `action_hint` 是 `answer` 或 `open`，后两种的 `target.dock` 是新值 `conversation`。`POST /frames/{fid}/seen` 记录调用者正打开着这个会话，这样的卡片随之从列表里消失；它回答 `{frame_id, seen_at}`。
- `POST /frames/{fid}/continuation` 带 `{"message"}`，会在同一个项目里用本会话的摘要开一个新会话，并把这条消息作为它的第一轮。本会话已经在被续接时回答 409 `continuation_busy`；摘要调用失败时回答 502 `continuation_failed`，不会创建会话。新会话里有一行消息带 `continuation`，指回它的来源会话。
- `GET /frames/{fid}/subagent` 按子帧回答某个子代理自己的记录（任务说明、结果、单元、步骤、文件和 token 用量）；其他帧回答 404 `not_a_subagent_frame`。
- 记录 `exec_background` 所启动任务结束的那一行消息带 `background_exec`（`state` 为 `completed`、`failed` 或 `stopped`），事件流里也有一个携带同一记录的 `background_exec_finished` 事件。其他消息行没有这个字段。
- Artifact 行的信息更多了。`GET /frames/{fid}/artifacts` 的行带上 `exists`、`version_number` 和 `version_count`；这些行以及 `GET /projects/{pid}/artifact-index` 的行带上 `kind`，首页已渲染的 PDF 还带 `page_preview`。`GET /artifacts/versions/{version_id}/page-preview` 以 PNG 提供这一页，没有的版本回答 404 `page_preview_unavailable`。`GET /artifacts/{id}/word-preview` 描述一份 `.docx`（字数、摘录、是否被截断），`GET /artifacts/{id}/word-preview/document` 把它作为只读 HTML 提供，采用惰性的 Artifact 策略：不执行脚本，也不发请求。
- `GET /frames/{fid}/execution-log` 的每个条目带上 `egress_blocked`：该单元有多少请求被网络策略拒绝；升级前记录的单元为 null。
- `GET /usage` 带上 `purposes`：同一批调用和 token，按每次模型调用的用途拆分。
- `GET /environments/status` 的每一行带上 `environment` 和 `source`：新会话的内核所运行的环境（该行现在列出的是它的包），以及这份清单是从哪里读到的。
- 联网批准可以列出，也可以收回。`GET /network/settings` 带上 `grants`：当前生效的每一项批准一行，含 `host`、`scope`、`source`、`effect` 和 `revoke`（这一行自己的撤销路由）。`scope` 为 `session` 表示只对提出申请的会话生效的批准（该行用 `root_frame_id` 指明是哪个会话），`process` 表示不属于任何会话的授权，`saved_rule` 表示项目级或全局的已保存规则，`once` 表示某个正在运行的单元得到的一次性批准。`effect` 为 `grant` 表示这个主机确实可以访问；为 `auto_approve` 表示这是一条模式为通配写法的已保存规则：它会不经询问就批准申请，但本身不放行任何主机。规则对应的行会写明它的 `tool`；为所有工具写的允许规则，以及工具名是通配写法、能匹配到 `request_network_access` 的允许规则（如 `request_*`），也会列出，同样是 `auto_approve`。列为 `grant`、但主机已被一条已保存的拒绝规则关掉的行带上 `closed_by_deny`。只属于某个会话的行用 `DELETE /frames/{fid}/network-grants/{host}` 收回：有权控制这个会话的人都可以用，只影响这一个会话；这个会话没有这项授权时回答 404 `grant_not_found`。`DELETE /network/grants/{host}` 把一项授权从所有会话收回（团队模式下是管理员路由）。`GET /preferences/builtin-allowlist` 的 `granted` 只列出不属于任何会话的授权。
- Artifact 的字节可以只读一部分，也可以只问不取。`GET /artifacts/{id}` 和 `GET /artifacts/versions/{version_id}` 会发送 `Accept-Ranges: bytes`。请求单个范围时回答 206 并带 `Content-Range`，无法满足的范围回答 416 `range_not_satisfiable`。读取确切版本时带 `ETag`，`If-None-Match` 匹配时回答 304。这两条路由和两条 `/preview/` 路由对 `HEAD` 回答与 `GET` 相同的响应头，不带正文。
- Artifact 行的信息又多了一些。`GET /frames/{fid}/artifacts` 的行带上 `version_created_at`，即该行当前版本保存的时间。`GET /projects/{pid}/artifact-index` 的第一页（不带 `cursor` 的那一页）带上 `total`，即筛选条件在所有分页里匹配到的文件数；后面的分页不带这个字段。图太密、没有保留矢量副本时，版本行带上 `vector_twin_omitted`（`reason`、`count`、`limit`）。
- `GET /frames/{fid}/execution-log` 把子代理写出的文件对应到单元。发起委派的单元，其条目在 `output_artifacts` 里列出它的子代理写出的文件。子代理自己那一帧的条目带上 `files_written`、`output_artifacts` 和 `files_read`，这几项以前在那里是空的。
- 子代理结束时如果它启动的后台任务还在运行，这些任务会随它一起停止，它的结果带上 `background_stopped` 列出它们。
- 步骤会说明自己是怎么结束的。被用户按“停止”结束的提问存为 `cancelled`，并带 `reason: "turn_stopped"`；以前存为 `agent_decides`。被重启打断的步骤存为 `cancelled`，并带 `reason: "daemon_restart"`；守护进程被杀时停在 `processing` 的会话，重启后读作 `failed`；它的会话行（`GET /frames`、`GET /frames/{fid}`，置顶时还有 `GET /session-pins` 里的那一行）在下一轮开始之前带 `status_reason: "daemon_restart"`，列表据此可以写“已中断”而不是“失败”，真正失败的一轮不带这个字段。它在 `GET /attention` 里的卡片是 `state: "interrupted"`、`severity: "medium"`，而真正失败的一轮是 `failed` 和 `high`。应用自己提出的问题，其 `question_request` 事件和 `GET /attention` 里的提问卡片带上 `asked_by_app`。
- 针对整个会话的路由收到子代理的帧 id 时回答 404 `not_a_session_root`。`DELETE /frames/{fid}`，以及 `POST` 路由 `/frames/{fid}/message`、`/checkpoints`、`/branches/checkpoints`、`/branches/{branch}/activate`、`/plan/revise`、`/kernel/install`、`/compute/tasks/{job}/refresh` 和 `/recovery/actions/{action}`，以前对这样的 id 回答 500。
- 存下的步骤输出在读者需要知道、而各行本身没有说明的地方带上 `note`：页面被截断、文件没有读完、一次 DOI 核查的总体结果。搜索步骤的输出以 `note` 和 `source` 开头，并带上 `more_results`；DOI 核查的步骤输出还会在有未登记 DOI 时带上 `not_registered`，列出它发现未登记的每个 DOI。`GET /frames/{fid}/plan` 和 `plan_ready` 事件在 `plan` 里带上 `unmarked_steps`。
- `GET /memory/auto` 带上 `refused_today`：今天被拒绝的记忆条目，按原因计数。`GET /memory/pending` 的行和 `memory_proposed` 事件带上 `replaces`；保留下来的记忆替换了另一条时，`POST /memory/{id}/confirm` 回答 `replaced`。`GET /memory/search` 匹配查询里的任意一个词并对结果排序，以前要求每个词都匹配。
- `GET /frames/{fid}/session/export` 像分享一样，略去会话所在项目之外的记忆文本（全局记忆、其他项目的记忆、已删除的记忆）。`ledger.json` 里的记忆工具调用、`session.json` 里用户消息应用的记忆、`snapshots.json` 里各检查点的记忆快照，以及 `runtime/` 下的记忆步骤和 host 调用预览，保留各自的记录和记忆 id，文本处写的是 `[withheld: a memory from outside this session's project]`；关于这样一条记忆的记忆步骤，`output.memory` 里的 `undo` 为 null；略去了文本的检查点状态，其 `state_sha256` 按包里实际带的内容重新计算。以 `{` 或 `[` 开头、却无法按 JSON 读取的文本（例如在长度上限处截断的工具结果或 host 调用预览），写到这样一条记忆的 id 时整段换成这一行（工具结果保留它的 `[Tool: …]` 行）。截断的 `memory_update` 或 `memory_forget` host 调用预览，除非调用所指的记忆属于本项目，否则也整段换成这一行；截断去掉了 id 时，由该行的 `memory:` 资源键指明是哪条记忆。只是以 `mem_` 开头的词（如 `mem_mb`）不是记忆 id。`?memories=all` 保留所有记忆的文本，和 1.0.2 一样；`all` 和 `project` 以外的取值返回 400 `invalid_memories`。`memory.json` 仍只列出本项目自己的记忆。在工作台里，会话菜单的「导出会话包（含全部记忆）」请求的就是 `?memories=all`。
- 导入的会话不为记忆变更提供撤销：导入恢复的每个记忆步骤，`output.memory` 里的 `undo` 都为 null。这些步骤写到的记忆 id 属于导出它的那份安装；导入回那份安装时，撤销会从只读副本去改动那里的记忆。
- 工具。`verify_dois` 接收 `references`，不再要求必须给 `dois`；每一行可能带 `verified_by`、`registry` 和 `datacite_error`，结果带上 `note`。`load_skill` 回答 `helpers`，Skill 的 sidecar 里每个公开函数一行。PubMed 搜索接受 `year_from` 和 `year_to`。
- 联网批准列表只列出真正生效的条目。任何联网请求都匹配不上的已保存允许规则，不再是 `GET /network/settings` 里 `grants` 的一行：只有空格的模式、不带协议的路径（如 `10.0.0.0/8`）、升级前保存且不是拨号形式的写法，以及为所有工具写的规则里的文件路径。只由屏幕上看不见的字符组成的模式也一样。通配模式在可以确定匹配不到任何主机时也不列出：字面上要求 `/`、`]`、`@`、`#` 或 `?` 的，要求大写字母或表意句号的，以方括号开头的，或以点结尾的，例如 `data/*.csv`、`data/[0-9]*.csv`、`*.Example.ORG`。字符类里面的内容不作判断，其他通配模式照常列出。没有列在这里的规则仍可在设置的权限页里看到并删除。模式为空的规则和 `*` 一样会批准所有请求，列出时主机显示为 `*`。主机由联网名单里某个已开启的类别放行的行，不会带 `closed_by_deny`：拒绝规则关不掉这样的主机，要关的是它所在类别的开关。
- Skill 的 `SKILL.md` 读不出来时（不是普通文件、守护进程无权打开或进不去这个 Skill 的目录，或不是 UTF-8 文本），`GET /skills/{name}` 和 `PUT|PATCH /skills/{name}` 回答 409 `skill_document_unreadable` 并说明原因；`POST /skills` 以及只给 `{name, description, body}` 的 `POST /skills/import` 指向这样一个 Skill 时也是如此。这几个请求都是在读到的文档基础上改写，读不出来就什么也不写。给出整份文档（`content`）的 `POST /skills/import` 不读磁盘上的文档：它会替换一个不是 UTF-8 的 `SKILL.md`，而在该条目不是文件、或目录进不去时回答 `skill_write_failed`。`DELETE /skills/{name}` 仍然可以删除这个 Skill。目录里有无法列出或无法清空的部分、或者包含它的文件夹不允许删除时，什么都不删，回答 500 `skill_write_failed` 并写明是哪一部分（`could not delete the Skill directory 'odd': 'odd/references' cannot be listed: Permission denied. Nothing was removed.`）；Cell 里的 `host.skills.delete` 以同样的方式拒绝。以前这样的删除会回答 `ok`，`SKILL.md` 已经删掉、Skill 从所有列表里消失，而那一部分留在原地：留在 Skill 自己的目录里，有已记录版本的 Skill 则留在旁边一个隐藏的 `.<name>.delete-<id>` 目录里。在 Python 3.14 上，对守护进程进不去的目录执行保存，以前会回答 200 并把整个目录换成只有新 `SKILL.md` 的目录；Cell 里的 `host.skills.edit` 也会这样做，现在会被拒绝。
- Skill 里有守护进程无法列出的子目录时，保存会被拒绝，Skill 保持原样。`PUT|PATCH /skills/{name}`、`POST /skills` 和 `POST /skills/import` 回答 500 `skill_write_failed`，并写明是哪一部分（`cannot read the Skill directory 'odd': 'odd/references' cannot be listed: Permission denied`）；Cell 里的 `host.skills.edit` 和 `host.skills.publish` 抛出同样的错误。以前这些操作都回答成功，换上去的 Skill 里没有这个子目录的文件，这些文件留在 Skill 旁边一个隐藏的 `.<name>.backup-<id>` 目录里。以前的保存留下的这种目录里，可能有 Skill 丢掉的文件；这个版本第一次启动时，会删除其中已超过一天的（见下文）：请在升级之前，把想保留的内容从这样的目录里复制出来。
- `openai4s doctor --json` 和 `POST /diagnostics/checks` 多了一项 `skills` 检查，带 `facts.leftover_copies`，见下文。
- `GET /licensing` 的行带上 `digest`，即读到的 Skill `SKILL.md` 的 SHA-256，并且每份文档一行：同名而 `SKILL.md` 不同的 Skill 各有一行。`PUT /licensing` 接收 `{confirm: {name, digest, confirmed}}`；缺少 `digest`，或它不是 64 个小写十六进制字符时，回答 400。

没有路由可以体现的变化：

- 联网批准只对得到批准的会话生效。以前，对 `request_network_access` 只批准一次、或批准时没有保存规则，会让守护进程里的所有会话都能访问这个主机，直到守护进程停止。现在只对提出申请的会话及其子代理放行。为会话、项目或“始终”保存的批准就是那条规则本身：它的范围写的是什么就覆盖什么，规则删除后随之失效。模式为通配写法的已保存规则仍然会不经询问就批准申请，但在有申请提出之前不再放行任何主机。
- 代理和证书变量。`HTTP_PROXY` 或 `HTTPS_PROXY` 没有给某个协议指定代理时，`web_fetch`、`web_download`、`web_probe`、`web_search`，以及守护进程经同一个客户端发出的其他请求（各搜索引擎、Crossref 和 arXiv 查询、科学数据库、数据集导入和检查更新）会使用 `ALL_PROXY`。1.0.2 里凡是由标准库发的请求都不读它，直接连出去：没装可选的 `requests` 包时全部如此，装了时 `web_probe` 和带密钥的 `web_search` POST 如此。模型客户端、端点探测、HTTP MCP 连接器（以及经由它的 Parallel 搜索引擎）、Ollama 网页工具、豆包搜索和 `share import` 照旧不读 `ALL_PROXY`。三个变量里任何一个写的是 SOCKS 代理，`web_fetch`、`web_download` 和 `web_probe` 会失败，报错里写明是哪个变量，`web_search` 则返回零条结果：请改成 `http://` 代理，或把主机加进 `NO_PROXY`。`REQUESTS_CA_BUNDLE` 和 `CURL_CA_BUNDLE` 决定 Host 所有 HTTPS 请求（包括模型客户端）的信任库。这两个变量、或 `SSL_CERT_FILE`、`SSL_CERT_DIR` 里的路径读不到时，每个 HTTPS 请求都会失败并指出是哪个变量；以前是一声不响地跳过。在使用代理的机器上，升级前请先检查守护进程环境里的这几个变量。
- 地址写成 `https://` 的代理。做了地址检查的请求走标准库；经这样的代理取 `https://` 网址时，一开头就把 `CONNECT` 请求明文发给代理；代理地址里同时写了用户名和密码时，它们也在这个请求里明文发出。取 `http://` 网址时，只要这个代理也被指定给 `https://` 网址、`NO_PROXY` 又没写代理自己的主机，也是这样。装了可选的 `requests` 包时，1.0.2 把 `web_fetch`、`web_download` 以及守护进程经同一个客户端发出的其他请求的 `GET` 都交给它发，`requests` 先和这种代理建立 TLS。代理由 `HTTP_PROXY` 和 `HTTPS_PROXY` 指定时，1.0.2 里凡是由标准库发的请求本来也明文发出这个 `CONNECT`：没装 `requests` 的安装上全部如此，装了时 `web_probe` 和带密钥的 `web_search` POST 如此。只由 `ALL_PROXY` 指定这种代理（`HTTP_PROXY`、`HTTPS_PROXY` 都没给这个协议指定代理）时，明文的 `CONNECT` 在每种安装上都是新的：1.0.2 用标准库的地方直接连目标，`requests` 先和代理建立 TLS。这一点这一版没有修。
- 代理与地址检查。经代理时，地址检查看的是本机解析器的回答，随后代理会自己再解析一次这个名字。两边回答不一样的名字，会从代理去的地方取回；只有代理解析得了的名字则完全不经检查（`share import` 会拒绝这种名字）。每个版本都是这样，这一版也是；系统网络设置里配的代理（macOS、Windows）同样算数。如果不能让守护进程经代理访问到私网地址，要在代理上拒绝。
- 在 `ask` 联网模式下，重定向到名单之外的主机会先询问，没有人能回答时拒绝；以前会直接跟随。
- `verify_dois` 会就 Crossref 没有收录的每个 DOI 询问 `api.datacite.org`，联网名单的文献类别增加了 `datacite.org`。
- 授权和已保存的联网规则按客户端实际拨号的主机名保存：小写、不带端口，国际化域名用它的 ASCII 形式。卡片上显示的也是这种形式。手写的 `request_network_access` 规则（在卡片上填写，或通过 `POST /permissions` 写入）从现在起也按这种形式保存，URL 或带端口的写法存为其中的主机。升级前保存的规则保留原来的写法；写法不是拨号形式的，和以前一样什么也不匹配。IPv6 地址是一个完整的主机，以前会在第一个冒号处被截断。
- 已保存的 `request_network_access` 拒绝规则会关掉此前已经批准的主机。以前这项批准对 Host 工具和内核里的代码一直有效，直到守护进程停止。批准一个不带点的名字只放行这个名字本身，以前会放行它下面的所有名字；批准其他名字时，仍然覆盖它下面的名字。
- 守护进程死掉后，Python 工作进程会结束自己和它启动的 shell 命令，不再在没有人读取输出的情况下继续运行。子代理结束时，它的后台任务随之停止。
- 内联 `main_table` 里只要有一行与列数对不上，完成结果就会被拒绝；引用了本轮没有核查过的 DOI，或者引用的 DOI 每次核查都发现未登记（doi.org 没有这个 DOI：是笔误或编造的）时，完成结果被退回一次，要求改正或删掉。核查发现已登记、但登记记录与所给的参考文献不一致的 DOI，和以前一样放行。这类收尾提醒（流程脚本、项目事实、DOI）一轮运行总共只给一次，而不是每种各一次。另外，要求把流程脚本整体运行一遍的提醒，在本轮自己用过后台任务时，会要求以后台任务的方式运行，而不是放进一个一直阻塞到结束的单元；仅仅启动一个后台任务不算运行过流程脚本。
- 单元提升的文件每次都以 0600 权限写入。散点或网格单元超过 10,000 个、或折线超过 200,000 个顶点的图不保留矢量副本；以前的界限是任何类型共 200,000 个绘制点。
- Skill 的 `kernel.py` 按内核导入它的方式检查。带 UTF-8 字节序标记或编码声明行的文件可以通过；无法编译的文件（不是 UTF-8 的字节、嵌套过深的表达式）只把这一个 Skill 标为损坏。以前这样的文件会让所有会话的 Python 内核都启动不了，凡是命中它的 Skill 搜索也会失败，直到删掉这个文件为止。
- 嵌套过深、解释器读不出来的单元由内核拒绝，作为这个单元自己的错误返回，回合继续。以前在 Web 路径上，这样一个单元会让整轮以“internal error”结束。
- 工具调用的参数嵌套超过 100 层时，以一条错误作为这次调用的结果返回给模型，回合继续。模型提供方的回复自身结构嵌套到这个深度时，作为提供方错误拒绝。以前这两种情况都会让整轮以“internal error”结束。
- 按中文、日文输入法的打法写的主机名，在联网规则和批准里都按它所指的主机保存。包括：名字结尾的表意句号（`。`、`．` 或 `｡`），结尾连着两个或开头有一个，通配模式结尾的句号（如 `*.example.org。`），方括号 IPv6 地址后面的句号；以及任何 ASCII 字符的全角形式：用全角 `＊`、`？` 打的通配符，全角的字母、数字、冒号和方括号。屏幕上看不见的字符（软连字符、零宽空格、方向标记、字节序标记）会从规则的模式里去掉，所以连着这样一个字符粘贴进来的地址或通配模式，保存下来就是那个地址或通配模式。URL 不论后面跟着什么路径或查询串，都存为其中的主机。以前这些写法保存下来都是没有任何请求会带的名字，所以这样写的拒绝规则什么也没拒绝。保存下来的规则不会比键入内容的 ASCII 写法更宽：只有空模式或单独一个星号才是 `*`，通配模式结尾的点只有在前面是字母或数字时才去掉。为所有工具写的规则，或写在能覆盖联网许可卡片的工具名（`request_*`）下的规则，按键入的样子保存，因为它的模式可能是文件路径或命令；升级前保存的规则也保持原来的写法。对联网请求，这样的规则现在读两遍：按保存的样子读一遍，按今天会保存成的样子再读一遍。拒绝规则和询问规则只要有一种读法匹配就生效：以前保存成 `Example.ORG`、URL 或带端口的拒绝规则拦不住任何联网请求，现在不用重新保存就会拒绝那个主机。允许规则要两种读法都匹配才生效：按没有请求会带的写法保存的允许规则仍然什么也不放行，需要重新保存一次。
- 以含冒号的方括号组开头的联网规则，按方括号 IPv6 地址来读。如果它不是地址，或者方括号后面还跟着别的文字，允许规则现在匹配不到任何主机：`[::1]*` 存为 `[[]::1]*`，方括号按字面保存。以前它是一个字符类，`[::1]*` 会批准所有以 `1` 或 `:` 开头的主机，包括 `10.0.0.5`。要写这个地址，请写 `::1`、`[::1]` 或 `[::1]:*`。升级前这样保存的允许规则，以及写在能覆盖联网许可卡片的工具名（`request_*`、`*`）下的允许规则，模式保持键入的样子，同样不再放行任何主机：允许规则只对按保存的样子和按今天会保存成的样子都匹配的主机生效。请在“设置 → 权限”里删除。带字符类的拒绝规则和询问规则保留这个字符类，拒绝的范围也和以前一样：`[::1]*` 作为拒绝规则，仍然拒绝所有以 `1` 或 `:` 开头的主机；只想拒绝这个地址，请用上面三种写法之一。地址的区域标识是网络接口的名字或编号（`fe80::1%eth0`）：`%` 后面是其他文字的地址，请求时按不带区域标识的地址检查和批准。
- Skill 目录里一个异常文件只影响这一个 Skill。`SKILL.md` 或 `kernel.py` 是 FIFO、`SKILL.md` 是目录或不是 UTF-8 文本时，这个 Skill 仍会列出，配方为空并带上原因，`load_skill` 也以这个原因作答、不给配方；文件是在 Skill 列出之后才变得读不出来的，也一样。以前这样一个文件会卡住所有 Skill 列表、每条提示词里的 Skill 段落和每个内核的 Skill 辅助函数：FIFO 让它们永远等下去，其余情况让它们变成空的。守护进程进不去的 Skill 目录也照此列出，原因用系统给出的说法。以前在 Python 3.13 及更早版本上，这样一个目录会让所有 Skill 的列出、搜索和加载以及 `GET /licensing` 一起失败；在 3.14 上则是不声不响地被略过。`SKILL.md` 读不出来的 Skill 在目录（`GET /skills/catalog`、`host.skills.list()`）里不算就绪：`readiness.blocked_on` 里有 `document_unreadable`，“设置 → 技能”把它列在“本机暂时用不了”一组。以前它被列为就绪、描述为空，为什么加载不了只有这个 Skill 自己的回答（`GET /skills/{name}`、`load_skill`）会说。
- 名字以点开头的目录不算 Skill。保存和删除会在 Skill 旁边用这样的名字暂存自己的副本（`.<name>.stage-<id>`、`.<name>.backup-<id>`、`.<name>.delete-<id>`），以前每个副本都会被当成这个 Skill：保存进行时，别的读取方可能拿到正在被替换的文档；守护进程在保存中途停止后留下的副本，则从此一直盖住这个 Skill——`load_skill` 和设置页显示的都是旧文档，从设置页保存会被当作不安全路径拒绝，删除之后副本又会作为这个 Skill 重新出现。自己放在这种名字的目录里的 Skill 不再列出，请给目录改名。
- “设置 → 许可”会列出安装在项目里、有商用限制的 Skill。以前在使用意图为商用时，这样的 Skill 会被拒绝并提示去该页面确认，页面上却没有它的行，只能用点名它的 `PUT /licensing` 来确认。团队模式下，成员看到自己所在项目的行，管理员看到所有项目的行。同一个 Skill 装在几处，也只有一行。
- 使用意图为商用时，会话的 Python 内核不导入因许可证被拒的 Skill：它的 `kernel.py` 和它目录里的其他模块，用哪种写法都导入不了。以前这样的 Skill 已经既不加载、文件也读不出来，它的辅助代码却仍然可以导入并运行。在这一意图下，`SKILL.md` 读不出来的 Skill 也同样被拒，不论它是否受限。内核在启动时读取许可状态，所以在“设置 → 许可”里给出或撤回的确认，要等正在运行的内核被重启、崩溃后重新拉起或被恢复时才生效。从检查点恢复时，按恢复进行那一刻的许可状态判断；恢复中要装入一个被拒 Skill 冻结的 `kernel.py` 时，恢复失败并点出这个 Skill。在这一意图下，恢复出来的内核还会拒绝这样的 Skill：检查点从另一个目录导入它，而现在以这个名字安装、许可证被判断的 Skill 在别的目录（例如检查点之后，项目里加了一个和个人 Skill 同名的 Skill），或者现在没有任何 Skill 以这个名字安装；重启内核会导入现在安装的那个 Skill。同样在这一意图下，检查点没有为每个 Skill 写明目录时（0.1.0 做的检查点就是这样），从它恢复会失败。这道许可闸门属于会话内核运行的 Skill 引导（bootstrap）：首次启动、重启、崩溃后重新拉起和恢复时都会运行。后台内核（`host.exec_background`）和 Jupyter 桥接启动的内核不运行 Skill 引导，没有这道许可闸门。
- “设置 → 许可”里的确认除了点名 Skill 的名字，还点名它的 `SKILL.md`。以前同名的两个不同的受限 Skill（比如两个项目各有一个）勾一次就一起确认了，页面上只显示其中一个的说明；确认之后 `SKILL.md` 改动过的 Skill 也仍算已确认。现在每份文档分开确认；使用意图为商用时，改动过的文档要重新确认才放行。升级前记录的确认不再读取：使用意图为商用时，每个受限 Skill 都要有人重新确认一次才放行。`SKILL.md` 读不出来的 Skill 没有可点名的文档，所以再也无法确认：使用意图为商用时，`host.skills.read` 和 `read_skill_file` 仍然读不出它的文件；以前确认它的名字就能读出来。文档头写 `commercial_use: no` 或 `commercial_use: non-commercial` 的 Skill，和写 `restricted` 的一样受限；以前这样的 Skill 在任何用途下加载都没有提示。
- 守护进程启动时，会从个人 Skill 目录和每个项目的 Skill 目录里，删除已超过一天的 `.<name>.backup-<id>` 和 `.<name>.delete-<id>` 目录。保存和删除 Skill 时会先把它的目录改成这样的名字挪开，再把它删掉；守护进程在中途停止，或删除失败时，这个副本就一直留在那里。这些目录里的其他东西都不碰：不到一天的副本、`.<name>.stage-<id>` 目录、符号链接、文件，以及本身是符号链接的项目目录。删除副本之前，守护进程先检查权限：副本里的每个目录都能列出，副本本身、其中每个目录以及包含它的目录都允许删除其中的条目。检查不通过的副本原样留下。检查看不到的情况，例如带不可更改（immutable）标志的文件，或检查之后才发生的改动，可能让删除中途停下，副本只删掉一部分。仍然存在且已超过一天的副本，`openai4s doctor` 在新增的 `skills` 检查里报告为警告，所以它还在时 doctor 的退出码是 1；在“设置 → 诊断”里运行检查也会显示它，`openai4s diagnostics` 的诊断包里带着这项结论。删除中途停下之前，如果已经从副本自己的目录里删掉了条目，这个目录就被改动了，而副本的年龄正是按它算的，所以 doctor 要再过一天才会列出这个副本。
- 超过 2,000,000 字节的 `kernel.py` 会被报告为该 Skill 已损坏，因为内核本来就拒绝导入这样的文件。发布 Skill、从 GitHub 导入 Skill 时，以 UTF-8 字节序标记开头的 `kernel.py` 可以通过，编码声明行内核读不了的则被拒绝。
- MCP 连接器的回复嵌套超过 100 层时，这一次调用失败，错误里写明这个上限。以前只要解释器还读得出来，这样深的回复会原样交下去；再深就会关闭连接并重启连接器。
- 用嵌套过深、守护进程读不出来的值调用 `host.*`，会在这个单元里抛出一条说明原因的错误。以前这个单元被记成内核故障，下一个单元要一直等到超时。
- 完成结果里的 Python 入口文件嵌套过深、无法编译时，按“无法编译”拒绝，和语法错误一样；以前会让整轮以“internal error”结束。规划回复里的围栏代码块嵌套过深、无法解码时，改用下一个代码块或正文里的步骤；以前这一轮会丢掉它的计划。
- 打印 `host.delegate` 的结果时，表格下方多出 `output keys` 行：每个子代理 `output` 的键，每一组不同的键一行。只有所有键都相同的子代理才共用一行；较长的部分被截断后看起来与上面某一行相同的行，会注明两者的差别在被截掉的部分。
- 参数或结果嵌套过深、无法编码的调用，仍然会写入它的 `host_call_log` 行：参数预览为 `<unserializable>`，无法呈现的结果没有摘要值。以前这样的调用不留下任何记录，步骤也一直不结束。
- 在设置的网络页里按下撤销后，键盘焦点留在列表里：落在下一行；一行都不剩时，落在说明没有额外放行任何域名的那一行。
- `web_fetch`、`web_download` 以及守护进程发出的其他网页请求，只跟随指向 `http://` 或 `https://` 的重定向。以前指向 `file:///...` 的重定向会像普通的一跳那样被打开，抓取把守护进程所在机器上的那个文件当作网页内容交回来：交给模型、写进对话记录，也发给模型服务商。`data:` 会被当作网页返回，`ftp://` 会被拨出去，`Location: URL:http://127.0.0.1:8760/...` 会被跟到本机回环地址。凡是由标准库发请求的安装都是如此，也就是没装可选的 `requests` 包的安装（`science` extra 不装它，`singlecell` 会带上它）；从 0.2.0 到 1.0.2，实测过的版本（0.2.0、0.3.0、1.0.2）都是如此。`file:` 和 `URL:` 这两种在任何联网模式下都会被跟随；白名单模式会拦下 `data:`，并拿 `ftp://` 那一跳的主机去问白名单。`requests` 不认别的协议：装了 `requests` 2.34.2 的 1.0.2 会停在这样的重定向上。用其他 scheme 的 URL 注册的端点永远不算就绪。
- 让 `web_fetch` 碰不到回环、内网和元数据地址的那道检查，现在检查的是请求实际拨出的主机。以前端口前的冒号写成转义（`http://127.0.0.1%3A8760/`）时，被检查的是一个解析不出来的名字，随后请求却从 127.0.0.1 取回了内容；0.2.0、0.3.0、1.0.2 都是这样。主机前带用户名的 URL（`http://a@host/`）被当作 `host` 检查，而 urllib 解析的是 `a@host`。现在通过检查的请求只连接被检查的那个主机；环境变量里设置的代理照常连接。
- 主机名里带百分号转义的 URL，按它实际指向的主机检查。以前 `http://gr%61nted.example/` 被当作 `gr%61nted.example` 检查，内容却取自 `granted.example`：另有一条更宽的规则放行时，针对这个主机的拒绝规则管不到它，许可卡片上写的也是一个没有人会连接的主机名。0.2.0、0.3.0、1.0.2 对这个主机名的读法相同。保存成规则的 URL 和请求用同一种读法，所以粘贴进来的 URL 主机里带转义时，规则现在记的是那个主机；IPv6 zone id 前的 `%25` 就是它代表的 `%`（`http://[fe80::1%25eth0]/` 是 `fe80::1%eth0`）；以前按带转义的写法保存的规则保持原样，什么也不匹配。规则和客户端读法仍不一致的 URL 不再发出请求：主机前带用户名的（`http://user@host/`、`http://user:password@host/`，凭据请放在请求头里），转义解码后主机里出现 `/`、`@` 或空格的，以及没有主机的。设置了 `OPENAI4S_ALLOW_PRIVATE_FETCH=1` 时也一样。
- 守护进程的环境里装有 `requests` 时，主机部分带反斜杠的 URL 会被当作一个主机检查、却发往另一个主机。`http://127.0.0.1:8760\@public.example/` 以 `public.example` 的身份通过了回环检查，而 `requests` 在反斜杠处就结束主机部分，从 127.0.0.1 取回了内容：0.2.0 和 1.0.2 都会这样把回环页面交回来（用 `requests` 2.34.2 实测）。现在经过检查的请求一律走标准库，连接的就是被检查的地址；规则和客户端读法不一致的 URL 直接被拒绝。关闭这道检查（`OPENAI4S_ALLOW_PRIVATE_FETCH=1`）时 `requests` 仍然承接请求，但只承接主机部分是普通名字或方括号地址、端口是数字的 URL；主机里带转义的 URL 走标准库，国际化域名则先写成它的 ASCII 形式（见下）。
- 装了 `requests` 时，它自己读的那些东西对做了地址检查的请求不再生效，这些请求现在走标准库：它自带的 `certifi` 证书包（`SSL_CERT_FILE`、`SSL_CERT_DIR`、`REQUESTS_CA_BUNDLE`、`CURL_CA_BUNDLE` 都没设时，`https://` 网址按 OpenSSL 默认位置的根证书校验，macOS 上再加苹果的根证书，和没装 `requests` 时一样）；netrc 文件里该主机的凭据（设了 `NETRC` 就读它指的那个文件，没设时读 `~/.netrc`，没有这个文件才读 `~/_netrc`；文件里没有该主机时用其中的 `default` 一项）；以及 `NO_PROXY` 里只有 `requests` 认的条目：写成网段的 IPv4 条目（如 `10.0.0.0/8`），和不带方括号的 IPv6 地址。只有标准库认的条目现在开始生效：带方括号的 IPv6 地址，以及网址写了端口时、带同一端口写的 IPv4 地址。所以 `NO_PROXY` 请按名字或地址逐个列出主机，IPv6 地址写成带方括号的（`[2001:db8::5]`）；关掉地址检查时，不带方括号的也要留着，因为这时 `requests` 仍会发这样的请求（见上），并按它自己的读法读 `NO_PROXY`。在这些请求上还有四处读法不同：主机末尾带点的 `https://` 网址会校验失败；超时抛出的是 `TimeoutError`，HTTP 错误状态抛出的是 `urllib.error.HTTPError`（报错文字里不带网址）；交回的网址保持键入时的大小写；不构成转义的 `%` 按原样发出，而 `requests` 会把这种网址里的每个 `%` 都写成 `%25`。
- 用数字写成的主机，只有写成点分形式的地址才会被访问。解析器把 `16843009`、`0x01010101`、`1.1.257`、`01.01.01.01` 都读作 1.1.1.1（把 `2130706433`、`127.1` 读作回环地址）并连接这个地址，而网络规则读的是字面：拒绝 `1.1.1.1` 的规则管不到 `http://16843009/`，对这个数字的许可打开的是一个没有人被问过的地址。0.2.0、0.3.0、1.0.2 对这类主机的读法和连接方式相同。现在联网工具拒绝主机每一段都是数字、又不是 `a.b.c.d` 写法的 URL（设置了 `OPENAI4S_ALLOW_PRIVATE_FETCH=1` 时也一样），内核的出站代理把这样的主机当作格式错误。请把地址写成点分形式；名字里带数字（`3com.example`）的读法不变。
- 联网工具的地址检查现在也拒绝 100.64.0.0/10，即 RFC 6598 的共享地址段：运营商级 NAT 分配的地址、某家云的元数据服务（100.100.100.200）、Tailscale 这类组网 VPN 的对端都在这一段里。以前这道检查只问 `ipaddress` 的六个标志，而这一段一个标志也不带，所以 URL 直接写这样的地址、解析到这样的地址或者被重定向到这样的地址时，内容都会被取回并交给模型；从 0.1.0 到 1.0.2 的七个发布版本逐个实测都是这样，而同一个地址从单元格里发出时，内核的出站代理早就会拒绝。现在这道检查同时问代理的那个问题，所以 `web_fetch`、`web_download`、`web_probe`、`web_search` 以及守护进程经同一个客户端发出的其他请求，端点探测、HTTP 方式的 MCP 连接器（以及经由它的 Parallel 搜索引擎）、Ollama 网页工具和豆包搜索，以及 `openai4s share import`，都会拒绝代理拒绝的地址。确实要访问这一段里的地址时，和访问其他内网地址一样，设置 `OPENAI4S_ALLOW_PRIVATE_FETCH=1`：组网 VPN 上的 MCP 服务器需要它；那里的端点只有 URL 写 `http://` 的要靠它才能通过就绪探测，写 `https://` 的照旧不经探测就报就绪。`share import` 没有这个开关。这道检查，以及它所问的内核出口代理，也拒绝 `fec0::/10`：这是 2004 年就已废弃的 IPv6 站点本地地址段，`ipaddress` 仍把它算作 global，1.0.2 会放行。
- 通过了地址检查的请求，拨的就是检查过的那个地址。地址检查只把主机名解析一次，而随后打开这个 URL 的客户端会再解析一次：一个名字在第一次解析时回答公网地址（或者什么都不回答）、第二次回答 169.254.169.254，就能通过检查，内容却取自元数据地址。从 0.1.0 到 1.0.2 的七个发布版本逐个实测，`web_fetch` 都会把这样取回的页面正文交回；0.2.0 到 1.0.2 里，端点的就绪探测对这样的名字回答“就绪”，HTTP 方式的 MCP 连接器会把它的 `initialize` POST 连同为它配置的请求头发到那个地址。（0.1.0 没有这种连接器，它的探测也不做地址检查。）现在 `web_fetch`、端点探测和连接器都只拨检查交回的地址；检查时没有解析出来的名字，在拨号时再检查。HTTPS 仍然按名字校验证书。经代理时以上都不适用：名字照旧由代理解析（见上）。共用这道检查的搜索工具请求的是固定的厂商地址，没有变化。
- 一个 IPv6 地址不论怎么写，都是同一个主机。`2606:4700:4700::1111`、`2606:4700:4700:0::1111`、把每一组零都写出来的写法、末 32 位写成点分形式的写法，对解析器来说是同一个地址，而联网规则以前把每种写法当成各自的主机：另有一条放行所有主机的规则时，针对其中一种写法的拒绝规则拦不住用另一种写法发出的请求，请求照样到达被拒绝的地址。IPv4 映射地址（`[::ffff:1.1.1.1]`，系统实际连接的是那个 IPv4 地址）同样不受针对 `1.1.1.1` 的拒绝规则约束。从 0.1.0 到 1.0.2 的每个发布版本都根本不把 IPv6 地址读成地址：每个地址都被读成第一个冒号之前的那段文字，以 `::` 开头的（如 `[::ffff:1.1.1.1]`）则被读成没有主机，出网白名单遇到它不查名单就放行。打开白名单、1.1.1.1 又不在名单上时，`web_fetch` 取 `http://[::ffff:1.1.1.1]/` 会去连 `::ffff:1.1.1.1`，七个发布标签逐个实测都是这样（在 macOS 上实测，这种连接在那里按 IPv4 发出）。从 0.3.0 起，绑定了 `host_only` 的 Skill 声明的域名限制也放过这样的主机，不论哪种出网模式。现在请求、规则、授权和内核的出站代理都按同一种写法读地址：小写的压缩形式；映射地址读成它的 IPv4 地址；zone id 只在链路本地地址和多播地址上保留。用任何写法键入的规则都按这一种写法保存。以前按别的写法保存的规则保持原文：作为拒绝规则它仍然生效；作为放行规则它不再应答任何请求，在“设置 → 网络”里也不再列出，重新保存一次即可。NAT64（`64:ff9b::/96`）和 6to4（`2002::/16`）地址仍按 IPv6 目的地址对待：针对其中内嵌 IPv4 地址的规则管不到它。
- 联网规则里带端口的通配写法，现在按通配本身保存。`*.blocked.example:443` 和 `blocked.example:*` 以前原样保存，要求名字后面跟一个冒号，而请求的主机里不会有这样的冒号：作为拒绝规则它什么也不拒绝，作为放行规则它什么也不放行（0.2.0、0.3.0、1.0.2 在规则存储这一层实测也是这样）。现在它们分别保存成 `*.blocked.example` 和 `blocked.example`，和 `example.org:443` 保存成 `example.org` 是同一个道理。可能匹配 IPv6 地址的通配（`2001:*`、`fe80*:1`、`*:443`）保持键入的样子。带字符类的拒绝或询问规则保留键入的字符类，同样不带端口保存：`[!:]*.evil.example:443` 保存成 `[!:]*.evil.example`（0.2.0 到 1.0.2 这六个版本都是整条原样保存，什么也不拒绝）。以前带着端口保存下来的规则保持原文：作为拒绝规则它现在生效；作为放行规则它不应答任何请求，在“设置 → 网络”里也不列出，重新保存一次即可。
- 联网规则里带国际化标签的通配写法，现在把这个标签按 ASCII 形式保存。`*.bücher.example` 以前原样保存，而请求的主机是按 `shop.xn--bcher-kva.example` 来问的：作为拒绝规则它什么也不拒绝，作为放行规则它什么也不放行（0.2.0、0.3.0、1.0.2 在规则存储这一层实测也是这样）。现在它保存成 `*.xn--bcher-kva.example`。标签里同时有通配符或字符类的写法（`bü*.example`）没有对应的 ASCII 形式：它保持键入的样子，匹配不到客户端实际连接的任何主机，而且仍会被列出，所以这样的标签请写全。以前按原文保存下来的规则保持原文：作为拒绝规则它现在生效；作为放行规则它不应答任何请求，重新保存一次即可；它在“设置 → 网络”里不列出，除非两端都是通配符（`*.bücher.*`）。
- 为联网规则键入的 URL 后面跟着句号时，按它的主机保存：从一句话里粘贴过来时带上的句末句号会被去掉。主机是方括号里的 IPv6 地址（`https://[2606:4700:4700::1111]:443.`）、或者 `@` 前面带 `*`（`https://*@example.org:443.`）的 URL，和 `https://example.org:443.` 一样处理。升级前用这样的文本保存下来的拒绝规则保持原文，现在会拒绝那个主机；这样保存下来的放行规则在重新保存之前什么都不放行。
- 联网规则里的字符类不会因为转成小写而变宽。1.0.2 及之前的每个版本都把规则按键入的样子保存，再拿它去匹配小写的主机名，所以只写大写字母的字符类什么也匹配不到：`[A-C]x.example` 作为放行规则不放行任何主机，作为拒绝规则不拒绝任何主机。现在放行规则按小写保存，`[A-C]x.example` 保存成 `[a-c]x.example`；但如果字符类转成小写后会多匹配到键入时大小写两种读法都没有点名的字符，就保持键入的写法：`[0-Z]` 转成 `[0-z]` 会把 `_` 包进来，所以保持原样，和以前一样只放行以数字开头的主机。取反的字符类同样转成小写：`[!A-Z]x.example` 现在保存成 `[!a-z]x.example`，不再放行 `ax.example`。拒绝规则和询问规则保持键入的写法，名字部分按小写读，字符类按键入的样子和小写各读一遍，任何一种读法匹配就生效：`[A-C]x.example` 会拒绝 `ax.example`，`[0-Z]x.example` 会拒绝以数字、字母或 `_` 开头的主机，`[!A-Z]*.Example.ORG` 会拒绝 `example.org` 下面的所有主机。升级前，这三条都不会拒绝以字母开头的主机。
- 名字里带 `ß`、词尾的 `ς` 或零宽连接符的拒绝规则，现在对两种 IDNA 标准的客户端实际拨的主机都生效。这样的名字有两种 ASCII 形式：`straße.de` 按 IDNA 2003 是 `strasse.de`（守护进程自己的工具按这个拨），按 IDNA 2008 是 `xn--strae-oqa.de`（`requests`、`httpx` 和带 libidn2 的 curl 按这个拨）。1.0.2 及之前的每个版本都把这样的规则按键入的样子保存，两个主机都不拒绝。现在拒绝规则和询问规则保存成 `strasse.de`，对两个主机都生效；直接键入 `strasse.de` 的拒绝规则也一样，而它以前只对 `strasse.de` 生效。放行规则只放行 `strasse.de`：单元格里的客户端如果拨的是 `xn--strae-oqa.de`，会就这个主机另行询问。只想放行或只想拒绝 2008 写法的那个名字，请直接键入 `xn--strae-oqa.de`。
- 在“设置 → 权限”里改一条联网规则的判定时，这条规则会按“用这个判定重新键入”的写法重新保存。1.0.2 把规则的文字按键入原样保留，只改旁边的判定。升级前留下的 `Example.ORG` 拒绝规则改成允许后，现在是同一条规则里的 `example.org`。再改回拒绝，它是对 `example.org` 的拒绝，也就是这段文字今天的存法，拦住的主机和原来一样。升级前留下的允许规则来回一趟也变成今天的存法，这时可能放行原来没有放行的主机：按 `Example.ORG` 原样留下的允许规则匹配不到任何主机，改成拒绝再改回来之后是对 `example.org` 的允许。由当前版本存下的规则，改回去就是原来那条。改一条规则不会动别的规则；有两种改法会被拒绝，页面上会说明原因，所有规则保持原样。一种是：这条规则改完后要存成的写法，已经有另一条规则占着，这时请去改或删那一条，或者删掉这一条。另一种是：带字符类的拒绝或询问规则，改成允许后写法会变。`[A-C]x.example` 作为允许规则是 `[a-c]x.example`；`[!A-Z]*.Example.ORG` 作为拒绝规则拦住 example.org 下的所有主机，作为允许规则是 `[!a-z]*.example.org`，只放行其中不以字母开头的那几个。这样的规则再改回拒绝，拒绝的就是允许规则那个写法，拦住的比原来少，所以不在原地改：请删掉它，再添加想要的规则。`POST /permissions` 对这两种情况回答 409 `rule_change_refused`；字段不是字符串、或者 `decision` 不是 `allow`、`ask`、`deny` 之一时回答 400。许可卡片上选了记住的回答不会被这样拒绝：卡片上键入的文字如果属于这两种改法，回答就按“新键入一条规则”的写法保存，存进已经占着这个写法的那条规则，或者存成新的一条；没有被改动的那条规则保持原样。
- 主机是国际化域名的网址，`web_fetch`、`web_download` 和 `web_probe` 现在按这个名字的 ASCII 形式发出请求，也就是联网规则读到、许可卡片上显示的那个名字：`https://例子.example/` 按 `https://xn--fsqu00a.example/` 请求，抓取结果里交回的也是这个网址。`HEAD` 请求（`web_fetch` 带 `method="HEAD"`，也就是 `web_probe`）同样发往这个名字，交回的则是它被问到的网址，按键入的样子（键入时没写协议的，前面加上 `https://`）。国际化名字后面键入的点不保留：`例子.example.` 按 `xn--fsqu00a.example` 解析和请求，而 ASCII 名字后面的点会保留。`NO_PROXY` 按这个 ASCII 名字比较，和 1.0.2 装了 `requests` 时一样：要让这样的主机不走代理，请写 `xn--fsqu00a.example` 或它的后缀；按名字自己的字符写的条目匹配不上，而 1.0.2 没装 `requests` 时是按键入的名字比较的。1.0.2 只有在装了可选的 `requests` 包时才打得开这样的主机；没装时，名字里有 Latin-1 以外字符的请求在发出之前就失败（`UnicodeEncodeError`），名字在 Latin-1 以内的（`bücher.example`）会发出去，但 `Host` 头里是原始字节。名字里带 `ß` 的按 IDNA 2003 的写法请求（`straße.de` 按 `strasse.de`），也就是为它键入的规则所指的主机；1.0.2 装了 `requests` 时请求的是 `xn--strae-oqa.de`。要访问 2008 写法的主机，把网址直接写成那个 ASCII 名字。把主机写成它 UTF-8 字节的百分号转义（`https://%E4%BE%8B%E5%AD%90.example/`）时，同样按这个 ASCII 名字请求；重定向的 `Location` 用原始 UTF-8 或这种转义写国际化主机时也一样。这几种写法里，1.0.2 只在没装 `requests` 时打得开用转义写的、Latin-1 以内的名字（`b%C3%BCcher.example`，键入的和 `Location` 里的都是），`Host` 头里是原始字节；其余的装不装 `requests` 都失败（用 `例子.example` 和 `bücher.example` 实测）。端点探测、HTTP MCP 连接器和 `share import` 按原样发送主机：它们的主机请用 ASCII 写。
- 主机和端口不是 ASCII、又写不成上面那种 ASCII 名字的网址，不再发出请求。`web_fetch`、`web_download` 和 `web_probe` 在询问联网规则、解析任何名字之前就拒绝它，所以不会先弹出许可卡片；提示里会说明把主机写成 ASCII（国际化域名写成它的 `xn--` 形式）。重定向到这样的主机时，在本该跟随的那一步拒绝。这里说的是“不是一个普通名字”的主机：名字旁边带转义（`https://bücher%65.example/`，客户端把它读成 `büchere.example`）、名字里有不换行空格或 `!` 这类字符、用不是 UTF-8 的转义写成（`https://b%FCcher.example/`）、名字前面带用户名；以及端口用非 ASCII 的数字写成、或数字旁边带不换行空格。以前这样的网址按键入原样往下传：大多数在问过规则和解析器之后才被拒绝或出错（`UnicodeEncodeError`），其中一部分 Latin-1 以内的写法会发出去，`Host` 头里是原始字节。实测 2,956 个这样的写法（Latin-1 的每个字符，键入和转义两种写法，放在五个位置），有 134 个是这样发出去的；1.0.2 在没装 `requests` 时有 770 个这样发出去。1.0.2 装了 `requests` 时没有一个这样发出去：它把 `bücher%65.example` 按 `xn--bchere-3ya.example`、把 `例子%65.example` 按 `xn--e-kb7ap09a.example` 请求。这样的网址请直接写成那个 ASCII 名字。
- 网址里的制表符或换行，在网址为了发出请求而被改写的时候会被去掉，和浏览器、联网规则的读法一样：也就是网址里同时有空格、非 ASCII 字符或 ``"<>\^`{|}`` 之一（见下）的时候、主机是用转义写的国际化域名（`b%C3%BCcher.example`）的时候，以及重定向的 `Location` 里。`http://pla<tab>in.example/a b` 按 `http://plain.example/a%20b` 请求。这样被改写的网址是按各部分重新拼起来的，所以协议名也按小写发出，后面什么都没有的 `?` 或 `#` 会被去掉；端口按键入的写法保留。全是普通 ASCII、没有这些字符、主机也不需要改写的网址里出现制表符或换行，仍然被拒绝；1.0.2 对主机里带这种字符的网址一律拒绝（`InvalidURL`）。
- 端口不是用 ASCII 数字写的、或者大于 65535 的网址，不再发出请求：`web_fetch`、`web_download` 和 `web_probe` 把它当作“没有指明主机和端口”的网址拒绝，不解析任何名字、不发起连接；端点就绪探测把它报告为未就绪。以前端口是用 `int` 读的，而 `int` 会接受数字两侧的空白、正负号和数字之间的下划线：`http://host:%208080/`、`http://host:+8080/`、`http://host:8_080/` 都会连到 8080，发给服务器的 `Host` 头里却是键入的原文；`http://host:%0D%0A%098080/` 发出去的是一个折成两行的 `Host` 头；单独的换行或回车会以裸的 `ValueError` 结束。大于 65535 的端口，在 Linux（glibc）上按模 65536 去连接、`Host` 头里写的是原来的数字，在 macOS 上解析失败。1.0.2 的 `web_probe` 行为相同；`web_fetch` 在没装 `requests` 时相同，装了 `requests` 时由它自己拒绝这样的网址。请把端口写成数字。
- 网址因为写法而被拒绝的 `web_fetch`、`web_download` 调用，在询问任何人之前就被拒绝。这里指上面几条说的那些网址：主机和端口不是 ASCII、又写不成 ASCII 的；主机前面带用户名的；客户端和联网规则读出的主机不一致的；用数字写成、但不是 `a.b.c.d` 形式地址的主机；端口不是端口的；以及没有指明主机的。以前工具是在 Host 已经为这次调用弹出许可卡片之后才拒绝：下载自己的卡片，以及出网模式为 `ask` 时的域名卡片。域名卡片上写的是联网规则从这个从未被请求的网址里读出的主机，选“总是允许”就把那个主机放行了。现在不再弹出卡片，调用直接被拒绝，提示用的是工具自己的原话。本来会交给 Ollama 网页工具去取的调用也一样被拒绝，因为那条路读网址的方式和工具不同。重定向到这样的网址时，在本该跟随的那一步拒绝，那一跳也不再弹出卡片：以前 `ask` 模式下会先为联网规则从 `Location` 里读出的主机弹出域名卡片，选了记住就为那个主机存下一条放行规则。`allowlist` 模式下，这样的网址（键入的或 `Location` 里的）现在得到的是这条写法上的拒绝；以前带用户名的、端口带正号的、端口大于 65535 的、主机写成数字的这四种，得到的是名单的拒绝，提示里让去申请放行那个主机。
- 为 `web_fetch`、`web_download` 写的许可规则，问的是请求实际要去的那台主机。以前问的是键入的网址原文：小写的 `http://` 或 `https://`（以及 `www.`）之后、第一个斜杠之前的那段文字。所以拒绝 `plain.example` 的规则只拦得住 `https://plain.example/x`，同一台主机写成带 `:443` 的、大写的、末尾带点的、不带斜杠直接跟 `?x` 或 `#x` 的、带转义字母的、全角字母的，或者写在 `HTTPS://` 后面的，都放过去了。写在 `HTTPS://` 后面的网址，那段文字是 `HTTPS:`：许可卡片上的目标就是它，选“总是允许”存下的也是它，之后凡是这样写的网址，不管主机是哪台，都由这条规则放行。查询串也在那段文字里，所以 `https://host?*` 的卡片存下的是一个通配模式。到 1.0.2 为止的各个版本，规则问的都是同样的文字（`web_download` 自 0.2.0 起）。现在这段文字是联网规则读出的主机：小写、ASCII、不带 `www.`，网址写了端口且不是该协议默认端口时带上端口（`plain.example`、`plain.example:8443`、`[::1]:8080`）。卡片上显示的是它，选更大范围时存下的也是它。拒绝和询问规则按这台主机来匹配，规则里的主机怎么写都算，只有两个例外：不带协议的规则里的百分号转义，以及写成一串数字、又不是点分形式地址的主机（拒绝 `pl%61in.example` 或 `16843009` 的规则，仍然只管这样写的网址）；规则没写端口时对所有端口生效，写了端口时只对那个端口生效；规则写的是 80 或 443 时，对没写端口的网址也生效；规则带 `www.` 时，也管不带它的主机（拒绝 `www.plain.example` 的规则会拒绝 `https://plain.example/`）。为了让拒绝和询问规则不比原来管得少，它们还会按另外两段文字来问：请求里带着 `www.` 的那台主机，以及各个发布版本所问的那段文字。所以拒绝 `*.plain.example` 的规则对 `https://www.plain.example/` 也生效（1.0.2 只在写成 `WWW.` 或不带协议时才拦得住它）；以前从卡片上存下的拒绝规则（`pl%61in.example`、`plain.example?x`、`HTTP:`），以及端口里带通配符的规则（`plain.example:4*` 对写了 `:443` 的网址），对它原来管得住的网址照旧生效。拒绝或询问规则存下的文字前后带空白时（`' *'`），按去掉空白来读。权限页和许可卡片都会去掉键入内容的首尾空白，存不出这样的规则：`POST /permissions` 和 `POST /frames/{fid}/decision` 会把给出的文字原样存下，1.0.2 里后者不给规则文字时，存下的是调用目标从网址里切出的原样文字（`https:// plain.example/x` 存成 `' plain.example'`），导入的会话也原样带着它的规则。1.0.2 里这样的规则只在被比较的文字同一端带同样的空白时才匹配（`' *'` 匹配 `https:// plain.example/x`）；现在按那段文字本身来匹配，`' *'` 管所有主机。允许规则只对它保存的那段文字生效，所以以前按别的写法存下的允许规则，对当初存它的那些网址不再生效：`Plain.Example` 和 `HTTPS:` 对任何真正发出的请求都不生效，`plain.example:443` 只对 `http://` 下写明 443 端口的网址生效，以前的卡片存下的不带端口的方括号 IPv6 地址（`[2606:4700:4700::1111]`）也不再生效。没有别的允许规则兜底时，调用会重新询问，无人应答时则被拒绝：`web_download` 是这样，去掉了自带的 `*` 允许规则的 `web_fetch` 也是这样。请在“设置 → 权限”里删掉这样的规则，再重新允许该主机。
- `web_fetch`、`web_download` 对带端口的 IPv6 地址的允许规则，只对这个地址生效。这类网址的许可卡片上是 `[2001:db8::1]:8443`，选“总是允许”存下的就是这段文字。规则的文字是通配模式，方括号在模式里表示“其中任意一个字符”，所以这条允许规则同时放行了名字是地址里某一个字符、端口相同的主机（`http://d:8443/`、`http://b:8443/`）；1.0.2 及之前的每个版本都是这样（`web_download` 从 0.2.0 起）。现在，文字以方括号里的地址开头的允许规则，还必须在“方括号按字面读”时也匹配。它不会比键入的模式更宽：地址后面带通配符的（`[::1]:*`）以前一个地址都不放行，现在也一样。要放行一个地址在网址里写明的所有端口，请把左方括号写成字面：`[[]::1]:*`；在协议的默认端口上，这段文字是不带方括号的地址 `::1`：以前的卡片给不带端口的网址存下的允许规则 `[2606:4700:4700::1111]`，现在不对任何请求生效。拒绝和询问规则仍把方括号读成一组字符，同时也按地址来读，所以拒绝 `[::1]:*` 的规则现在也管 `http://[::1]:8080/` 和 `http://[::1]/`。
- 重定向到被 `web_fetch` 或 `web_download` 的拒绝规则点名的主机时，不再跟随。以前工具自己的规则只问一次调用的第一个网址：规则放行的服务器可以用 `Location` 把请求引到规则拒绝的主机，请求就过去了（联网规则关闭时，重定向不再问任何规则；`ask` 模式下，重定向到已批准的主机会被跟随）。现在每一跳都按同样的几段文字（主机，以及不是协议默认端口时的端口；带 `www.` 的主机；各发布版本读网址得到的那段文字）再问一次拒绝规则，而且先于那台主机的联网许可卡片。询问规则是针对整次调用的，只问第一个网址，不会为重定向再问一次。守护进程替别的工具发出的抓取（按 DOI 取论文、导入数据集）照旧跟随重定向。配置了 Ollama 网页工具时，由那项服务去取的页面也一样：重定向是它在自己那一侧跟随的，联网规则和工具自己的拒绝规则都不会被问到。
- 端点的就绪探测只跟随指向同一来源（协议、主机、端口都相同）的重定向。以前任何重定向都会跟随，所以端点只要让自己的存活路由回一个 `Location: http://127.0.0.1:<端口>/...`，探测的结果就变成了“那个回环端口有没有应答”，而这正是探测前的地址检查要拦住的端口扫描（0.3.0 和 1.0.2 都是这样）。存活路由重定向到别的主机、端口或协议时，现在算作未就绪：请把 `live` 指到最终的地址。三者按写法比较，所以 `Location` 把协议默认端口写了出来（`https://host:443/...`）而端点的 URL 没写（或者反过来），也算另一个来源。URL 不是 `http://` 或 `https://` 的端点永远不算就绪，守护进程自己管理的端点也一样。
- `openai4s share import` 自己逐跳检查下载过程中的每一次重定向，最多跟三次。以前下载交给一个会自己跟重定向的客户端，所以只有输入的那个链接被检查过：分享服务器可以回一个指向明文 `http://`、`ftp://`，或回环、私网、元数据地址的 `Location`，导入就过去了（有这个命令的每个版本都是这样，直到 1.0.2）。导入现在也拨它检查过的地址，所以一个名字对检查回答公网地址、对客户端回答另一个地址时，不会被带过去。`OPENAI4S_SHARE_ALLOW_INSECURE=1` 的回环豁免只属于输入的链接，以及回环服务器发出的重定向；公网服务器把请求重定向进本机会被拒绝。重定向指向的路径保持原样；`Location` 里的主机不是 ASCII 的重定向不会被跟随，`Location` 根本不是 URL 时导入就此结束。
- 主机比域名允许的长度（253 个字符）更长的网址不再发出请求。`web_fetch`、`web_download` 和 `web_probe` 在询问联网规则、解析任何名字之前就拒绝它，重定向到这样的主机不会被跟随，端点在这样的主机上算作未就绪。1.0.2 会把这样的主机交给解析器，而解析器对它没有回答。
- 路径或查询里带空格、非 ASCII 字符，或 ``"<>\^`{|}`` 中任何一个字符的网址，会把这些字符写成百分号转义再请求：`https://zh.wikipedia.org/wiki/蛋白质`、老式 DOI（`...35:4<425::AID-JBM3>3.0.CO;2-G`）、带 `{a,b}` 或 `a|b` 的查询串。`requests` 会把它们全部转义后发出。1.0.2 里凡是由标准库发的请求（没装 `requests` 的安装上的每个请求，以及每种安装上的 `web_probe`），带空格或非 ASCII 字符的在发出任何东西之前就失败，另外九个字符则原样发出，有的服务器对此回 400。
- 在声明的长度之前就结束的响应是错误（`ResponseCutShort`），不是一个更短的页面。标准库会把到手的部分原样交回，所以没装 `requests` 的 1.0.2 会把半个文件当成整个文件返回，`web_download` 还会用它替换原有的文件；装了 `requests` 的 1.0.2 会在这里失败，现在所有安装都是如此。分块发送的响应和没有声明长度的响应，读法不变。
- 带换行的 `user_agent` 在发出任何东西之前就被拒绝；这些请求的其他请求头里带换行的也一样。标准库会拒绝单独的换行，但换行后紧跟空格或制表符的会放行，发出去就成了第二行。
- `science_import_dataset` 在开始之前，按工具本身的读法去读 `web_download` 的拒绝规则：把仓库主机写成 `ZENODO.ORG`、`zenodo.org:443`、`www.zenodo.org` 或 `zenodo.org.` 的拒绝规则，现在会拒绝这次导入。1.0.2 的预检查认不出这样的规则是针对 `zenodo.org` 的，导入接着走它自己的许可检查：询问，或者在有规则允许这次导入时直接放行。

## 升级到 1.0.2（schema 43 → 45）

先停守护进程（`openai4s stop`，再用 `openai4s status` 确认），在没有任何进程运行时复制整个数据目录，包括 `openai4s.db-wal` 或 `openai4s.db-journal`：

```bash
cp -a ~/.openai4s ~/.openai4s-before-1.0.2
```

数据目录在哪里、容器要备份什么，与下面「升级到 1.0.1」一节相同。已有的 PyPI 安装：激活原来的环境后运行 `python -m pip install --upgrade "openai4s[science]==1.0.2"`。源码检出：`git fetch --tags && git checkout v1.0.2 && git submodule update --init third_party/OpenMHS`，然后运行 `./setup.sh`。

第一个打开数据库的命令会把它从 schema 43 迁到 45。迁移 44 新增一个可为空的列，迁移 45 新建一张表（一开始是空的），两者各在 `schema_migrations` 里记一行；1.0.1 存下的任何行都不会被改写或删除：

| 版本 | 新增内容 |
| --- | --- |
| 44 | `execution_log_inlined_script`：`execution_log` 的 `inlined_script` 列。代码只是运行一个工作区脚本的单元（`exec(open("x.py").read())`、`runpy.run_path`、`%run`、R 的 `source("x.R")`）会记下该脚本运行时的内容（最多 256 KB），所以文件之后被改写或删除，Notebook 和两种 `.ipynb` 导出仍能显示并重新运行它。升级前记录的单元保持 NULL |
| 45 | `message_admissions`：普通消息的提交回执。`POST /frames/{fid}/message` 的应答丢失时，浏览器据此查询结果，而不是把这一轮再发一次 |

这条升级路径——1.0.1 的 Linux x86_64 安装包写入数据，1.0.2 的安装包迁移并回读，再把迁移前的副本恢复、由 1.0.1 重新读取——就是发布前实测的那一条，见本页末尾的「发版前如何实测升级」。

和每次升级一样，迁移会先把数据库复制成一个以旧 schema 命名的文件（1.0.1 的数据库是 `openai4s.db.v43.bak`），迁移成功后会删除这份副本，所以不能靠它回退。不支持降级：1.0.1 遇到 schema 45 的数据库会在写入任何内容之前以 `future_schema` 拒绝打开。要回到 1.0.1：先停掉 1.0.2，再恢复你复制的那份数据目录：

```bash
mv ~/.openai4s ~/.openai4s-1.0.2
cp -a ~/.openai4s-before-1.0.2 ~/.openai4s
```

在任何程序打开恢复出来的副本之前，先装回 1.0.1：PyPI 用 `python -m pip install "openai4s[science]==1.0.1"`。在 1.0.2 下新建的内容不在这份副本里。

API 客户端能看到的变化：

- `GET /frames/{fid}/execution-log` 的每个条目和每个 `notebook_cell_finished` 事件都带 `inlined_script`，其他单元为 null。
- `POST /frames/{fid}/message` 可选接收 `client_request_id`（32 位小写十六进制，须 `wait:false`，且不带 `annotation_ids`），此时 202 会带上 `admission_state`；`GET /frames/{fid}/message-admissions/{client_request_id}` 回答它后来怎样了。不带这个字段的请求得到与 1.0.1 完全相同的响应。
- 模型服务拒绝请求时，公开失败信息的 `code` 改为按能证实的原因命名：`llm_authentication_failed`（HTTP 401）、`llm_access_denied`（403）、`llm_model_unavailable`（404 且服务的机器码为 `model_not_found`）、`llm_request_target_not_found`（其他 404）、`llm_endpoint_unreachable`（请求发出前连接被拒绝或域名无法解析）。1.0.1 里 401 和 403 都是 `llm_auth_rejected`，404 是 `llm_model_not_found`；这两个旧码只在同样的服务机器码出现在其他状态码上时保留。1.0.1 已存下的失败记录保持原来的码。
- `GET /onboarding` 新增 `completed_explicitly`；`complete` 的含义不变。
- 安装软件包改为每次单独批准。1.0.1 存下的「始终允许安装」规则不再生效，`POST /permissions` 新建这类规则会得到 400 `install_rule_refused`。

## 升级到 1.0.1（schema 36 → 43）

先停守护进程（`openai4s stop`，再用 `openai4s status` 确认），在没有任何进程运行时复制整个数据目录，包括 `openai4s.db` 旁边的 `openai4s.db-wal` 或 `openai4s.db-journal`：

```bash
cp -a ~/.openai4s ~/.openai4s-before-1.0.1
```

数据目录默认是 `~/.openai4s`，除非 `OPENAI4S_DATA_DIR` 指定了别的位置。容器镜像把数据放在 `/data`（`OPENAI4S_DATA_DIR=/data`），也就是 `compose.yaml` 里名为 `openai4s-data` 的命名卷，或 `deploy/kubernetes.yaml` 里名为 `openai4s-data` 的 PersistentVolumeClaim。请先停止容器（或把 Deployment 缩容到 0），备份这个卷或 PVC，再启动 1.0.1 的镜像。

已有的 PyPI 安装：激活原来的环境后运行 `python -m pip install --upgrade "openai4s[science]==1.0.1"`。源码检出：`git fetch --tags && git checkout v1.0.1 && git submodule update --init third_party/OpenMHS`，然后运行 `./setup.sh`。

第一个打开数据库的命令会把它从 schema 36 迁到 43。`doctor` 和 `diagnostics` 只检查 schema，不会升级它：`doctor` 把待执行的升级报告为警告，`diagnostics` 把它记进支持包。迁移 37 到 43 属于 Agentic RL 运行时（见 [rl/README_zh.md](rl/README_zh.md)），只创建 `rl_*` 表和索引（这些表一开始是空的），并在 `schema_migrations` 里各记一行；1.0.0 存下的任何表、索引或行都不会被改动或删除。每一步新增的内容：

| 版本 | 新增内容 |
| --- | --- |
| 37 | `rl_runtime`：trajectory 相关的表（episode、observation、decision、segment、执行事件、reward 标注、成本记录）和 run receipt 表 |
| 38 | `rl_dataset_snapshots`：数据集 snapshot 元数据 |
| 39 | `rl_segment_parent`：`rl_segments` 的 `parent_segment_id` 列及其索引，只在缺失时添加；迁移 37 已经建好了这两者，所以这次升级里它什么也不加 |
| 40 | `rl_budget_ledger`：预算账本及其 allocation |
| 41 | `rl_resource_admission`：resource admission 及其 allocation |
| 42 | `rl_phase_bindings`：带 owner 校验（owner-fenced）的阶段绑定 |
| 43 | `rl_run_results`：run request、冻结的 run 结果和 step receipt |

其中唯一的 `ALTER TABLE` 在迁移 39，只在 `rl_segments` 缺少 `parent_segment_id` 时执行。迁移 37 在同一次升级里创建的 `rl_segments` 已经带着这一列，所以这条 `ALTER TABLE` 不会执行。表定义在 `openai4s/storage/rl.py` 和 `openai4s/storage/rl_runs.py`。

迁移改动任何东西之前，会先把数据库复制成以正在离开的 schema 命名的文件（1.0.0 的库是 `openai4s.db.v36.bak`）。迁移成功后会删除这份副本，所以它不是退路。某一步失败时，数据库回滚到升级前的 schema（1.0.0 的库是 36），副本保留，命令以一行 `error:` 停止，并给出副本位置；此时 `openai4s serve` 和 `openai4s run` 的退出码是 2，重新跑升级是安全的。升级成功之前，`doctor` 的 data 检查会失败（退出码 2），并指出保留下来的副本。

不支持降级。把 1.0.0 的守护进程指到已升级的数据库上时，它会在写入之前停下，并报告 `future_schema` 和两个版本号。这次停下不会恢复以前的行。先停掉 1.0.1。要回到升级前的数据，只能用你自己在升级前复制的那份数据目录：

```bash
mv ~/.openai4s ~/.openai4s-1.0.1
cp -a ~/.openai4s-before-1.0.1 ~/.openai4s
```

在任何命令打开恢复后的副本之前，先重新装回 1.0.0：PyPI 安装运行 `python -m pip install "openai4s[science]==1.0.0"`；源码检出按下一节的 `v1.0.0` 步骤操作；容器用恢复后的卷启动 1.0.0 镜像。1.0.1 的命令一打开这份副本，就会再次把它迁到 schema 43。在 1.0.1 里创建的内容都不在那份副本里。

## 升级到 1.0.0（schema 35 → 36）

先停守护进程（`openai4s stop`，再用 `openai4s status` 确认），在没有任何进程运行时复制整个数据目录，
包括 `openai4s.db` 旁边的 `openai4s.db-wal` 或 `openai4s.db-journal`：

```bash
cp -a ~/.openai4s ~/.openai4s-before-1.0.0
```

已有的 PyPI 安装：激活原来的环境后运行 `python -m pip install --upgrade "openai4s[science]==1.0.0"`。
源码检出：`git fetch --tags && git checkout v1.0.0 && git submodule update --init third_party/OpenMHS`，
然后运行 `./setup.sh`。

第一个打开数据库的命令会把它从 schema 35 迁到 36。schema 36 新增 `dataset_verification_receipts` 表：
只有绑定到确切版本、来源和字节的 Host 回执，才会显示为数据集已校验。历史制品来源保持不变，也不会为它们
推断回执，所以它们的校验状态显示为未知。`doctor` 和 `diagnostics` 只检查 schema，不会升级它。不支持降级：
0.3.1 会拒绝 schema 36，你自己复制的那份数据目录才是退路。

OpenMHS 实验室需要主动启用。从不运行 `openai4s lab` 的安装不会有其他变化；`OPENAI4S_OPENMHS=off` 可以关闭
OpenMHS 查找。详见 [openmhs_zh.md](openmhs_zh.md)。

## 升级到 0.3.1（schema 32 → 35）

schema 33 会改写已经落盘的 judge 审计行，迁移成功之后还会删掉它自己的升级前副本。那份副本不是退回上一版本的办法。升级前请自己复制整个数据目录。

### 先停守护进程，并自己复制数据目录

安装或首次启动 0.3.1 之前，先停掉守护进程。运行 `openai4s stop`，或退出应用，再用 `openai4s status` 确认没有守护进程仍在运行。如果还有进程在跑带 `host.judge`、但没有本版审计投影的构建（例如 0.3.1 开发期间版本号仍显示 0.3.0 的早期源码构建），它可能在这次升级提交之后才写入一条带着原始参数的 `judge` 行，而第 33 步不会再跑。已发布的 0.3.0 安装包没有 `host.judge`，不写 `judge` 行。提交后的 `user_version` 是 35。

然后在没有任何进程运行时复制整个数据目录。里面有 Artifact、日志和访问令牌，不只有数据库。请把 `openai4s.db` 旁边的 `openai4s.db-wal` 或 `openai4s.db-journal`（如果存在）一起复制：

```bash
cp -a ~/.openai4s ~/.openai4s-before-0.3.1
```

数据目录默认是 `~/.openai4s`，除非 `OPENAI4S_DATA_DIR` 指定了别的位置。

容器镜像把数据放在 `/data`（`OPENAI4S_DATA_DIR=/data`），也就是 `compose.yaml` 里名为 `openai4s-data` 的命名卷，或 `deploy/kubernetes.yaml` 里名为 `openai4s-data` 的 PersistentVolumeClaim。请先停止容器（或把 Deployment 缩容到 0），备份这个卷或 PVC，再启动 0.3.1 的镜像。

本版止于 schema 35。后续版本继续往上：1.0.0 打开的是 schema **36**，1.0.1 打开的是 schema **43**。第 36 步新增 `dataset_verification_receipts` 表（见上文 1.0.0 一节）；第 37 到 43 步新增 Agentic RL 运行时的 `rl_*` 表（见上文 1.0.1 一节）。它们都是加法迁移，接在 0.3.1 的 schema 35 边界之后执行。

### 备份后安装 0.3.1

已有 PyPI 安装时，先激活其虚拟环境，再安装 [0.3.1 包](https://pypi.org/project/openai4s/0.3.1/)：

```bash
source ~/.venvs/openai4s/bin/activate   # 请使用已有环境的实际路径
python -m pip install --upgrade "openai4s[science]==0.3.1"
openai4s --version
```

新建环境或从旧 macOS 应用迁移时，请按[上手指南](startup-guide.md#zh)操作。仅安装核心时使用 `openai4s==0.3.1`；还需要 RDKit 时使用 `openai4s[science,chemistry]==0.3.1`。

Linux 与 Windows/WSL2 安装包、`SHA256SUMS` 和验证资料归档均在 [GitHub release](https://github.com/PKU-YuanGroup/OpenAI4S/releases/tag/v0.3.1)。停止旧守护进程后，按 [Linux 安装说明](../README_zh.md#linux-应用无需任何工具链)或 [Windows/WSL2 指南](windows-wsl.md#中文)操作。发布版 ZIP 已完整，无需合并分卷。macOS 请使用 PyPI，因为 0.3.1 不含 DMG。

容器使用公开的 [`ghcr.io/pku-yuangroup/openai4s:0.3.1`](https://github.com/orgs/PKU-YuanGroup/packages/container/package/openai4s) 镜像（`linux/amd64`）。使用已备份的同一数据卷重新创建已停止的容器；配置见 [Docker 指南](docker.md#zh)。需要固定版本时，请使用 `0.3.1` 标签，而不是 `latest`。

安装后，`openai4s --version` 应显示 `0.3.1`。完成备份后才启动新守护进程；第一次打开数据库时会执行下述迁移。

### schema 33 到 35 改了什么

0.3.1 里第一个打开数据库的命令会把 `<data_dir>/openai4s.db` 从 schema 32 迁到 schema **35**。启动守护进程和运行 `openai4s run` 都会触发。`openai4s doctor` 和 `openai4s diagnostics` 仍然只读取 schema 版本。这次升级在一个事务里提交新 schema。失败时数据库回滚到升级前的 schema。

数据库旁边的副本，文件名是正在离开的那个 schema。schema 32 的库会被复制为 `openai4s.db.v32.bak`。迁移成功后会删除 `openai4s.db.v32.bak`。仍低于 schema 32 的库使用 0.2.x 那一节里的文件名（离开 schema 27 时仍是 `openai4s.db.v27.bak`），并在同一次打开里一直迁到新 schema。失败时数据库留在原来的 schema，副本保留，命令以一行 `error:` 停止，并给出副本位置。此时 `openai4s serve` 和 `openai4s run` 的退出码是 2。重新跑升级是安全的。

这份副本里有未脱敏的 judge 原文。升级成功之后它就不在了。如果还需要旧数据，请保留上一节里你自己复制的那份数据目录。

| 版本 | 变化 |
| --- | --- |
| 33 | `redact_judge_host_call_args`：改写 `host_call_log` 里已经落盘的 `judge` 行 |
| 34 | `background_exec_receipts`：新增表；已有行保持原样 |
| 35 | `project_source_folder`：新增可为空的 `projects.folder_path` 列；已有项目默认不绑定文件夹 |

改写期间连接会执行 `PRAGMA secure_delete = ON`，并在事务提交前按名字恢复原先的模式（`OFF`、`ON` 或 `FAST`）。开着 `secure_delete` 时，SQLite 会用零覆盖这次 `UPDATE` 换下来的旧字节。

与新写入逐字节相同的预览保持不变，包括 `<invalid template>`、`<unknown template>` 和 params 标记。写着模板 id 的预览，只有注册表仍能解析这个 id 时才算投影；否则按原文处理，记为 `<unknown template>`，并丢掉 params 标记。原文预览若以注册表能解析的模板 id 开头，保留该 id，state 换成 `<redacted judge state>`，并丢掉 params。原文预览若以匹配 `^[A-Za-z0-9_.:-]{1,100}$`、但注册表解析不了的 id 开头，记为 `<unknown template>`。其余原文变成只含 state 标记的 `[{"state": "<redacted judge state>"}]`。

升级前已删除的行，旧字节可能还在空闲页里。这次迁移不读那些页。若必须清掉这些残留字节，先停守护进程，再对数据库执行 `VACUUM`：

```bash
sqlite3 ~/.openai4s/openai4s.db 'VACUUM'
```

容器镜像里没有 `sqlite3` 命令。请在服务停止时，从一个挂载同一个卷的临时容器里，用 Python 的 `sqlite3` 模块对 `/data/openai4s.db` 执行 `VACUUM`。

### 降级

不支持降级到上一版本。

把 0.3.0 的守护进程指到已升级的数据库上时，它会在写入之前停下，并报告 `future_schema` 和两个版本号。这次停下不会恢复以前的行。0.2.0 不检查 schema 版本，所以指到这个数据库时它会打开并写入。先停掉 0.3.1。要回到升级前的数据，只能用你自己在升级前复制的那份数据目录：

```bash
mv ~/.openai4s ~/.openai4s-0.3.1
cp -a ~/.openai4s-before-0.3.1 ~/.openai4s
```

在 0.3.1 里创建的内容都不在那份副本里。迁移失败时留下来的 `.v32.bak` 只是那次失败尝试之前的文件。不要把它当作回滚副本：迁移成功后它会被删除，在那之前它装着未脱敏的 judge 原文。

### 本地项目源文件夹

单机回环地址运行的 daemon 现在可以给项目绑定一个本地源文件夹。已有项目在你选择文件夹之前保持未绑定。授权为只读：可以浏览和读取子文件夹，再把选中的文件导入独立的会话工作区进行 Python/R 分析。删除项目不会移动或删除源文件夹。团队模式与远程部署不能绑定主机文件夹。操作见[工作台指南](webapp.md)。

### 出口 allowlist

`OPENAI4S_EGRESS=allowlist` 仍把宿主侧的 `web_fetch`、`web_search` 和已授权的 `host.bash` 预检留在域名 allowlist 上。新的 Python 或 R Cell 只有在该 Cell 的 kernel 已经测到原始网络被阻断时才放行：`enforced` 为真、`self_test_passed` 为真，且 `network_policy` 为 `blocked`。否则这个 Cell 以 `egress_boundary_unavailable` 结束。

`OPENAI4S_KERNEL_SANDBOX=auto` 在自测通过且仍报告 `network_policy=blocked` 时放行。`enforce` 会拒绝启动 kernel，而不是降级后继续。远端 kernel 报告的 `network_policy` 是 `unproven`，只要 allowlist 开着就会被拒绝。默认的 `OPENAI4S_EGRESS=off` 不加这道关卡。已经在跑的 Cell 不受影响；下一次 Cell 会重新读这个模式。

在非特权容器里，bubblewrap 拿不到命名空间，于是 `auto` 会降级，allowlist 会拒绝每一个新的 Python 和 R Cell。那里若要放行 Cell，把 `OPENAI4S_EGRESS` 设为 `off`，或者给容器足够的权限，让 `enforce` 能建立这道边界。见 [docker.md](docker.md)。

Web Agent Cell 的结果里带 `egress_boundary`。Notebook REPL 路由只返回以 `egress_boundary_unavailable:` 开头的 `error`。在 daemon 内部，Python 在发布 worker 之前失败时抛出的错误以 `kernel bootstrap failed: egress_boundary_unavailable:` 开头；新 R worker 的拒绝以 `R kernel unavailable: R kernel bootstrap failed: egress_boundary_unavailable:` 交给 Cell 服务。allowlist 开着时，两者都让这个 Cell 以 `egress_boundary_refused` 结束。

下面这些限制与 [security.md](security.md) 一致，留到以后的版本：

- 生命周期入口不投影 `egress_boundary_refused`。`start_kernel` 和 `set_env` 遇到这道边界拒绝时回答一个普通的 HTTP 500。对仍在运行的 worker 调用 `restart_kernel` 会报告成功，下一个 Cell 才被拒绝。Agent 回合开始时若有待应用的环境变更，这一回合会失败。
- 恢复回放、Jupyter bridge 和 benchmark 步骤把 `EgressBoundaryUnavailable` 当作普通错误传出去。
- 某个 Cell 第一次因这道边界被拒绝时，集群分配会被释放。
- Web daemon 里的委派子代理可能把拒绝行写到 stderr。
- 这道关卡按 Cell 生效。解释器在 worker 进程启动期间运行的代码，包括 `.pth` 和 `sitecustomize`，不在 Cell 准入检查之内。

### 日志和启动器里的访问令牌

启动日志和容器日志不再包含访问令牌。监听行、已经在运行的提示，以及 daemon 日志，打印的都是不带令牌的源地址。这一行下面，单人模式会让你去运行 `openai4s url`，团队模式会打印 `/login`。

单人模式下，`openai4s url` 会打印登录地址。这个地址带有 `?token=`。团队模式打印 `/login`。在容器里运行 `docker exec <container> openai4s url`。以前从日志里解析令牌的脚本，要改成调用 `openai4s url`。

除非设置了 `OPENAI4S_NO_OPEN` 或传了 `--no-open`，`openai4s serve` 仍会打开本地浏览器。单人模式打开带令牌的地址。团队模式打开 `/login`。

桌面应用再次打开、且端口上已经有进程在听时，只有 `openai4s status` 验证通过这个数据目录的 daemon（pidfile、进程启动令牌，以及 `/health`），才会打开 `openai4s url` 给出的登录地址（单人模式带令牌，团队模式是 `/login`）。否则打开的是裸地址。

### judge 审计行

新写入的 `method="judge"` 的 `host_call_log` 行，在落盘前由 `HostCallRepository.log` 投影。模板 id 只在判断注册表能解析时保留。匹配 `^[A-Za-z0-9_.:-]{1,100}$` 但未注册的字符串记为 `<unknown template>`。其他模板值（包括没有模板）记为 `<invalid template>`。state 总是 `<redacted judge state>`。调用带了 params 时，记为 `<redacted judge params>`。参数不是「只含一个对象的列表」时，只存 state 标记。

`result_preview` 不变。judge 的 soft-fail 错误结果不再记 `result_digest`：错误文本可能复述调用方的模板 id 或 params，短 id 能从 SHA-256 枚举出来。其他结果仍记摘要。

原文仍可能留在这一行之外。[security.md](security.md) 列出的位置是：回滚日志或 WAL 文件、空闲页、你自己做的备份、在设置了 `OPENAI4S_RECORD_TAPE` 时写下的 `openai4s_tape.json`、升级前导出的会话包，以及在迁移成功并删除之前的 `openai4s.db.v32.bak`。这个构建把 `journal_mode` 留在回滚日志上。空闲页里的字节若必须清掉，按上面 schema 一节的做法停掉守护进程再跑 `VACUUM`。

### 后台 Cell 收据

Web 会话的后台 Cell 在 worker 启动之前把一行写进 `background_exec_receipts`。这一行只留代码的 SHA-256 和字符数，不存源码。失败 Cell 存下的 traceback，以及它打印的输出，仍可能引用源码行。

每个 job 的 stdout 头部最多 256 KiB。任务持续输出时，这段头部至少每秒落盘一次。

某个会话 runtime 在 daemon 进程里第一次用到后台执行（`exec_background`、`exec_peek`、`exec_list` 或 `exec_interrupt`）时跑一次清理；之后每写成一条终态收据还会再跑一次，同一进程里最多每十分钟一次。每次清理先把其他 daemon 进程留下的未结束行落盘为 `outcome_unknown`，`ended_at` 记为这次清理的时间，此后它们和其他终态行一样处理；然后按所属用户分别清掉最老的终态行的输出，直到该用户存下的输出不超过 128 MiB，并删除结束时间早于七天的终态行。输出配额按所属用户计算：团队模式下，一个成员的后台任务不会清掉另一个成员存下的输出。清理不会删除未结束的行。两次清理之间，表可以暂时超过这两个上限。

尚未终态的行在两种情况下读作 `outcome_unknown`：这一行是另一个 daemon 记下的（重启之后就是这样），或者本进程已经不再持有这个 job。daemon 不会重放它，也不会接回仍在运行的 worker。

CLI 和子代理的后台 job 不入库，结果里是 `persistent: false`。Web 的 `exec_*` 结果带有 `persistent`。只从收据读出的结果还有 `source: "receipt"`、`output_truncated`、`code_sha256` 和 `created_at`。收据写入失败时，`exec_peek` 带 `receipt_degraded: true`。这个键只在那种情况下出现。

`exec_interrupt` 只找到收据时，`interrupt_undelivered` 和 `reason` 是同一句话：收据由另一个 daemon 进程记下时是 `the daemon has restarted; delivery cannot be confirmed`；job 仍在本进程的另一个会话 runtime 里运行时是 `another session runtime in this process holds this job; this session cannot deliver the stop`；其他情况是 `this process no longer has a handle for this job; delivery cannot be confirmed`。活着的 worker 没有收到停止请求时，`interrupt_undelivered` 是这次投递的 reason，或者是 `the stop request did not reach the worker`。

这张表在 `QUERY_DENYLIST` 上。删除会话时会一并删掉这些行。数据目录的模式是 `0700`，数据库文件的模式是 `0600`。

### REST 客户端

`GET /frames/{fid}/delegations` 的形状变了。子代理对象不再包含 `result` 和 `output` 这两个键。这两个键是缺省，不是 `null`：按 `child["result"]` 取值或用 `=== null` 判断的客户端，要改成判断键是否存在。`artifact_refs` 去掉 `durable_path`，也去掉绝对的 `path` 或 `filename`。存储的结果里有证据时，子代理带上 `artifact_evidence`，其中包含 `checked_at`。结果里没有证据时，这个键不出现。

`POST /frames/{fid}/delegations/{child}/stop` 和 `POST /frames/{fid}/delegations/{child}/continue` 返回同一个投影。continue 返回的是存储里的子代理，而不是这次运行的结果信封。

子代理的步骤卡（WebSocket 事件 `step_update` 和 `GET /frames/{fid}/steps`）键不变。其中的 `raw` 字符串现在先去掉主机路径再截断：`environment` 里的绝对路径（解释器、`env_root`）、所有 `durable_path`，以及绝对的 `path` 或 `filename`。子代理的输出正文、完成要点和结论按子代理写的原样保留，所以其中提到的主机路径也会保留。升级前已存下的步骤不会被改写。

`docs/response-schemas.json` 已按真实响应重新采集。

### 工作台

从用户消息创建分支的按钮，只在会话能力 `fork_from_message` 为真时显示。工作台把 `documentElement.dataset.forkFromMessage` 设为 `on` 或 `off`，`.msg-fork` 规则按这个标志显示按钮。请求是 `POST /frames/{fid}/branches/fork`，正文恰好是 `{from_message_id}`。没有检查点的消息返回 409。按钮保持不可用，并显示服务器原句；消息为空时显示「无法从此问题创建分支。」新分支有自己的工作区，在你激活之前保持不激活。

`@` 补全按文件名向项目的 artifact-index 要一页（20 行），再并上本会话的文件。`priority` 低于 0 的隐藏产物不会出现。弹出列表最多 8 条。搜索在途时，Enter、Tab 和发送按钮都会等这一页，再补全按下时所在的那个 token。请求超过 8 秒时显示「项目文件搜索失败，仅显示本会话文件」。本会话自己的文件仍在列表里。

子代理证据面板是子代理结束时做的记录一致性核对。它对照版本记录、校验和、快照文件是否存在及其大小，以及产出它的 Cell。宿主把产出它的 Cell 记为读到这次调用时正在执行的 Cell，前提是 worker 自己声称的 Cell 为空或与之相同；声称不一致时记为 `unattributed`，永远不会被核对通过。它不授权这个子代理，之后再打开面板看到的是当时存下的记录（`checked_at`），不会在面板开着的时候重算。条目最多 12 条。超出时，面板会标明只显示前 12 条。

### Auto Mode

这一版只带规格。[auto-mode.md](auto-mode.md) 末尾的「Workbench status surface (specification — not shipped)」写的是：这一节规定默认工作台将如何显示 Auto Mode。它还没有实现。这一版不增加控件，不增加菜单行，也不调用 `/auto-mode` 或 `/auto-audits`。

### 留给以后版本的已知限制

- Windows 启动器在 `openai4s url` 的查询串为空时会提示这个地址没有登录令牌。团队模式的 `/login` 正是这种空查询。
- 出口关卡按 Cell 生效。worker 启动期间运行的 `.pth` 和 `sitecustomize` 不受它约束，`start_kernel`、`set_env` 和 `restart_kernel` 也不投影 `egress_boundary_refused`。
- 在 `OPENAI4S_KERNEL_SANDBOX=enforce` 下，R 没有一项自动化测试能把原始网络阻断，和未加沙箱的 Rscript 在连接被拒绝时打印的那句话区分开。

## 从 0.2.x 升级到 0.3.0

首次启动 0.3.0 之前请先读完本页。有两项变化无法靠重装旧版本撤销：0.3.0 会原地升级数据库，并且移除了让本地守护进程不带访问令牌运行的开关。

### 1. 先备份数据库

0.3.0 中第一个打开数据库的命令会把 `<data_dir>/openai4s.db` 从 schema **27** 迁移到 schema **32**。启动守护进程和运行 `openai4s run` 都会触发迁移。`openai4s doctor` 不会：它不以写方式打开数据库，只读取 schema 版本，把待进行的升级报告为警告（因此退出码不为 0），数据库保持不变。`openai4s diagnostics` 也不会：它生成的诊断包在 `report.json` 里记录待进行的升级，数据库同样保持不变。数据目录默认是 `~/.openai4s`，除非用 `OPENAI4S_DATA_DIR` 指定了别的位置。`pip` 安装、Linux tarball 和 macOS 应用都使用这个默认位置。

迁移开始前会先把数据库复制为 `openai4s.db.v27.bak`。迁移失败时保留这份副本，**迁移成功后会删除它**。所以一次正常的升级之后，不会留下任何 0.2.x 数据库的副本。

如果迁移失败，数据库会回滚并保持在 schema 27，这份副本会保留，命令以一行 `error:` 信息停止，并给出副本所在位置。此时 `openai4s serve`（无论是否带 `--detached`）和 `openai4s run` 的退出码为 2。在升级成功之前，`openai4s doctor` 的 data 检查会失败（退出码 2），并给出保留的副本位置。

如果你之后可能想退回 0.2.x，请先自己备份：

1. 停止 OpenAI4S：运行 `openai4s stop` 或退出应用，再用 `openai4s status` 确认没有守护进程仍在运行。
2. 复制整个数据目录。里面不只有数据库，还有 Artifact、日志和访问令牌：

   ```bash
   cp -a ~/.openai4s ~/.openai4s-0.2-backup
   ```

   如果目录太大无法整体复制，至少要把 `openai4s.db` 连同旁边的 `openai4s.db-wal` 或 `openai4s.db-journal`（如果存在）一起复制，并且在没有任何进程运行时复制。
3. 安装 0.3.0 并启动。

容器镜像把数据目录放在 `/data`（`OPENAI4S_DATA_DIR=/data`），也就是 `compose.yaml` 里名为 `openai4s-data` 的命名卷，或 `deploy/kubernetes.yaml` 里名为 `openai4s-data` 的 PersistentVolumeClaim。0.3.0 镜像会以同样的方式迁移其中的数据库。使用 Docker 或 Kubernetes 时，请先停止容器（或把 Deployment 缩容到 0），备份这个卷或 PVC，再启动 0.3.0 镜像。

迁移 28 到 32 只新增表、列和索引，不删除任何东西：

| 版本 | 新增内容 |
| --- | --- |
| 28 | 执行记录上的 generation id，以及委派子任务的任务状态 |
| 29 | Auto Mode 预算准入 |
| 30 | 委派请求与尝试 |
| 31 | 模型能力回执 |
| 32 | 用于浏览 Artifact 的索引 |

### 2. 不支持退回 0.2.x

0.2.0 不检查它打开的数据库的 schema 版本：只要库里记录的版本不低于它所知道的版本，它就跳过迁移。如果让它打开一个已经被 0.3.0 升级过的数据目录，它会不给任何警告地启动并写入这个数据库，但不会维护迁移 28 到 32 新增的任何内容。这些迁移只新增表、列和索引，但这并不让这种组合变成受支持的：没有任何机制检查两个版本对它们都会写的那些行理解一致。

要退回，请停止 0.3.0，再恢复升级前自己做的那份备份：

```bash
mv ~/.openai4s ~/.openai4s-0.3
cp -a ~/.openai4s-0.2-backup ~/.openai4s
```

在 0.3.0 下创建的内容都不在那份备份里。

从 0.3.0 起才有这道拒绝：0.3.x 版本打开 schema 更新的数据库时，会在写入任何东西之前停下，并报告 `future_schema` 以及两个版本号。

### 3. 访问令牌总是必需

0.2.x 在设置 `OPENAI4S_REQUIRE_TOKEN=0` 时允许 loopback 上的守护进程不带凭据运行，并提示这个开关会在下一个小版本移除。0.3.0 移除了它：该变量会被忽略，每个守护进程都要求访问令牌，包括绑定在 `127.0.0.1` 上的守护进程。

* 通过 `openai4s serve` 打开并打印出来的 URL 进入工作台，或用 `openai4s url` 再打印一次。直接访问 `http://127.0.0.1:8760/` 会得到「需要访问令牌」的页面。
* `openai4s status` 不再打印带令牌的 URL，请改用 `openai4s url`。
* 令牌保存在 `<data_dir>/access-token`，重启后不变。脚本可以用 `Authorization: Bearer <token>` 或 `X-OpenAI4S-Token: <token>` 发送它。会改变状态的请求如果在查询参数里带 `token`，会被拒绝。

### 4. 其他可能会注意到的变化

* **工作台是新的。** 默认 UI 是 Preact/TypeScript 工作台。`OPENAI4S_WEBUI=legacy` 仍可打开旧的 `app.js` UI，但它不再增加新功能。0.2.x 写进聊天消息里的 Artifact 链接（`/api/artifacts/<id>`）只在默认工作台里能打开，工作台会把它们改写到 `/api/v1`；旧 UI 按原样使用这些链接，服务器会返回 404。
* **0.2.x 生成的 Artifact。** 它们的环境溯源现在显示为 Python kernel，包列表未知。0.2.x 用 kernel 的模式 `repl` 记录 Python kernel，也没有读取它的包。0.3.0 在读取这条记录时更正这个标签，但不会重新测量环境，也不会编造包列表。
* **`openai4s run` 的退出码。** 只有当运行提交了结果时，命令才以 `0` 退出。因其他原因停止的运行（例如达到轮数上限、没有进展或被取消）以 `3` 退出。`--json` 输出里仍然带有 `stop_reason`。把「运行结束」一律当作成功的脚本应改为检查退出码。运行开始之前就被拒绝时同样以 `2` 退出：任务为空、`--allow-test-command` 无效、显式代码模式下没有任何途径能授权它的测试命令，或它不会打开的数据库，即比当前版本新的数据库（`future_schema`）或升级失败的数据库（`migration_failed`，见第 1 节）。加 `--json` 时，错误和 code 会打印在 stdout。
* **`openai4s stop` 等得更久。** 0.2.x 只等守护进程大约 5 秒，之后就报告失败，或在加了 `--force` 时发送 SIGKILL。0.3.0 最多会先等 `--timeout`（默认 30 秒）。守护进程过了最初 5 秒仍未退出时，才会在 stderr 打印一行 `shutting down…` 并继续等待；在那之前就退出的，只打印 `daemon stopped`。依赖短等待的脚本可以传 `--timeout 5`（旧的 SIGKILL 行为再加 `--force`）。
* **容器镜像。** 镜像使用 Python 3.14，而 0.2.0 镜像使用 3.12。如果你扩展过镜像，或在运行中的容器里安装过包，请针对 3.14 重新构建或重新安装。
* **macOS 磁盘镜像是预览版。** v0.3.0 附带一个面向 Apple Silicon、只做了 ad-hoc 签名且未经公证的 `.dmg`；Intel Mac 请从 PyPI 安装（见 [上手指南](startup-guide.md#zh)）。用它替换 v0.2.0 应用后，首次启动就会升级数据目录，所以请先备份。v0.2.0 应用仍能打开 0.2.x 的数据目录，但第 2 节同样适用于它：不要让它打开已被 0.3.0 升级过的数据目录。
* **Skill 安装器。** npm 包 `@pku-yuangroup/openai4s-skills@0.2.0` 仍可安装，包含 603 个 Skill；仓库和 0.3.0 wheel 带有 604 个。

## 发版前如何实测升级

1.0.1 之后的版本在发布之前，发布工作流会用新版本打开上一个稳定版写下的数据。这一步在工作流的 Linux x86_64 任务 `linux-runtime-smoke` 里执行：

1. 上一个稳定版的 Linux x86_64 安装包在 `.github/workflows/release.yml` 里按文件名、版本和 SHA-256 固定。任务把它下载到 runner 的临时目录，不放进存放本次发布文件的目录。smoke 先把它复制到自己的目录，核对 SHA-256 与固定值一致之后才解包。旧包和新包分别解包到各自的目录。
2. 旧包在一个空的数据目录上启动，使用与新装检验相同的隔离 `HOME`、环境和回环端口。它创建一个项目和一个会话，运行三个 Cell，写出同一个 CSV 文件的两个版本，然后通过 `openai4s stop` 停止，检验会一直等到它的进程全部退出。
3. 复制整个数据目录。这份副本不会被任何进程打开。
4. 新包在同一个数据目录路径上启动并完成迁移。迁移前后都用 `preflight_schema` 读取 schema。项目和会话的 ID、Cell 记录以及两个 CSV 版本都必须原样读回，逐字节一致。新包重启之后，必须报告相同的执行历史和相同的字节。
5. 新包停止后，用副本替换已迁移的目录（路径不变），旧包必须能从中读回同一个项目、会话、Cell 和两个 CSV 版本。

结果以 `upgrade_readback` 记在 Linux 安装包的构建回执里：两个包的文件名、版本和 SHA-256，两个 schema，每一项检查，以及项目、会话、Cell、Artifact 和 CSV 版本的 ID 与每个版本原始字节的 SHA-256。回执里没有这项记录的 Linux 安装包不会发布。旧包下载不到、SHA-256 与固定值不符，或者任何一项检查失败，同样不会发布，而且每种情况各有自己的错误信息。

实测的数据是固定的上一版（1.0.2，schema 45）写下、由待发布版本打开的数据。实测的通道是 Linux x86_64 安装包。这项检验不覆盖 PyPI wheel、容器镜像、Windows/WSL2 安装包和 macOS 应用，不覆盖比固定版本更早的版本写下的数据，也不覆盖移到其他路径的数据目录。跨多个版本的升级会依次跑完中间的所有迁移，这些步骤由 `tests/test_schema_migrations.py` 单独测试。

按检验中的做法回退 Linux 安装包：先停掉新版本，再把升级前复制的那份数据目录放回原来的路径：

```bash
openai4s stop                                       # 再用 `openai4s status` 确认
mv ~/.openai4s ~/.openai4s-after-upgrade
cp -a ~/.openai4s-before-<新版本> ~/.openai4s
```

请使用数据目录原来的路径（默认是 `~/.openai4s`，除非 `OPENAI4S_DATA_DIR` 指定了别的位置）：检验只验证了恢复到原路径。然后用旧版本自己的启动器启动它，也就是解包目录里的 `bin/openai4s`；或者重新运行旧版本的 `install.sh`，让 `PATH` 上的 `openai4s` 重新指向它。升级之后新建的内容都不在副本里；更新的版本一打开这份副本，就会再次迁移它。
