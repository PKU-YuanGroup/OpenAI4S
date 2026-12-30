# The web app

`openai4s serve` starts a pure-stdlib scientific workbench at
`http://127.0.0.1:8760/`: `http.server`, a hand-rolled WebSocket, and the
committed Vite workbench (`openai4s/server/webui/dist/`). The source lives in
`frontend/` (Preact 11 + `@preact/signals` + TypeScript). `npm run dev` serves
`http://127.0.0.1:5173/static/dist/` and proxies `/api`, `/ws`, and `/static`
to the daemon. `npm run build` writes `dist/`; that tree lands in the same PR
as the source. `OPENAI4S_WEBUI=legacy` serves the frozen `webui/index.html` +
`app.js` hatch. Satellite pages (login, replay, share, Ketcher) stay classic
scripts.

## Available now

- **Projects and sessions** — folder/date grouping, deep links, session search,
  command palette, rename/delete, and background turns that survive a closed
  tab.
- **Local project folders** — bind a project to an existing directory through
  **New project / Project settings → Local folder → Browse**. **Project files**
  in the project menu browses nested directories and previews text files.
  The agent can list, search, and read the selected folder on demand, then
  import individual data files into its session workspace for Python/R analysis.
  The folder tools are read-only; generated results, checkpoints, and session
  deletion remain confined to the managed session workspace. This feature is
  available on a local, single-user daemon; the picker shows the daemon's
  filesystem. Binding a folder does not upload or preload its whole contents.
  Folders must be inside the home directory, the temporary directory or
  `/tmp` (`/private/tmp` on macOS), a mounted volume, or a directory listed in
  `OPENAI4S_PROJECT_ROOTS` (see [Configuration](configuration.md)). The picker
  lists Documents, Desktop and Downloads first in the home directory and hides
  dot-folders until **Show hidden folders** is ticked.
- **Live turns** — prose, semantic steps, permission pauses, plans, Cell output,
  and artifacts stream over WebSocket. Reopening an in-flight session replays
  the bounded current-turn buffer; completed history reloads over REST.
- **Versioned artifacts** — file writes become immutable versions with
  provenance, environment snapshots, lineage, annotations, priority, edit,
  rename, restore, and artifact/project ZIP download. The current viewers cover
  images, CSV/TSV tables, Markdown/text, HTML/PDF previews, and 3D molecular
  structures through vendored 3Dmol. Restore verifies a trusted immutable
  snapshot and appends a fresh version plus source→restored lineage; it never
  moves the Artifact head back onto an old row. Completion links name the
  exact version the turn produced under
  `/api/v1/artifacts/versions/{version_id}` in every posture; clicking one
  opens that version pinned in the Viewer, and the Files tab opens the current
  file. By default the link is written only when the version's snapshot was
  saved; otherwise the answer says the turn's snapshot is unavailable (本轮快照不可用)
  and links the current file. Messages stored before this change keep their
  head links under `/api/v1/artifacts/{artifact_id}` (links stored by 0.2.0
  with the un-versioned `/api/artifacts/{id}` form are rewritten to that route
  when the workbench renders them). The exact route serves verified snapshot
  bytes or answers `404 artifact_version_unavailable`, so a pinned tab, the
  editor's baseline read, a Notebook output and version history say 快照不可用
  for a legacy version that has only a workspace path, instead of showing
  bytes from the live file. A large read the daemon cannot stage (its data
  volume full, say) answers a retryable `503 artifact_read_staging_failed`
  instead, and those views keep Retry. With `OPENAI4S_STAGE1_TRUSTED_DELIVERY=1` the
  exact version is additionally a delivery claim, frozen and verified before
  the message is committed. Clicking, reloading, and reopening therefore
  resolves the same checksummed bytes even after a newer head exists. A repeated same-checksum capture does not fabricate a new
  version; its new producing Cell and lineage remain in a separate durable
  local capture observation. The scoped lineage view projects the latest
  version's path-free producer frame, so delegated code/native outputs show the
  real child frame without fabricating a root Notebook Cell or view-code link.
- **Dataset source records** — open an Artifact's **Version history** to inspect
  the dataset metadata saved with each version: exact record and version-family
  DOI, source file, declared license/access, declared size/checksum, recorded
  downloaded bytes and import check. The recorded file SHA-256 is separate from
  the metadata-response fingerprint. Unknown values remain explicit; sensitive
  values are redacted and clipped values are identified. A record link opens
  the source page without fetching the dataset; redacted or clipped URLs remain
  text. These are recorded declarations,
  which scripts can also supply, not an independent certification of the data.
  Historical rows keep their own source record after a new version or restart.
- **Interactive HTML previews on loopback** — the default Workbench requests
  a signed grant before navigating a report's frame anywhere, then runs the
  report on the other loopback hostname at the daemon's port; a granted URL
  is reused per Artifact version until shortly before it expires. The grant
  is bound to that origin, the minting app origin, a nonempty frame and an
  expiry; sibling resources remain scoped to the frame, and the static
  `/preview/` route resolves them by the same frame rule. Unsupported
  deployments and refused grants load the static preview instead (the exact
  version's own `/preview/<version-id>` for a historical link). Ordinary
  app-origin Artifact links remain script-free.
  Ketcher stays on the authenticated app origin. Preview grants are temporary
  bearer URLs, with [documented self-navigation disclosure limits](security.md#executable-artifact-previews-use-a-scoped-alternate-origin).
- **Recoverable completion delivery (opt-in)** — Stage 1 freezes and verifies
  each linked Artifact before the final assistant message and delivery manifest
  commit together. The link-bearing WebSocket event is emitted only afterwards
  and carries a stable `delivery_id`. If that event is lost, reopening reads the
  already committed message through REST; Stage 1 records a queryable
  `committed` durable message-and-manifest fact, while `published` is the
  best-effort emit marker. The ledger does not re-emit the socket event
  automatically. The ordinary bounded WS sequence buffer may
  replay it while the turn is live; after terminal/restart, REST is
  authoritative. A failed snapshot, checksum, scope, relation, or audit check fails
  closed and publishes no success link. Capture observations are local-only in
  Stage 1; Session packages, share snapshots, and Artifact ZIPs do not yet carry
  a portable observation ledger. The UI's metadata export only mirrors the
  current local lineage response.
- **Read-only Notebook by default** — stable Cell IDs project Python/R source,
  stdout/stderr, errors, figures, files, and retry revisions. Failed older
  revisions remain collapsed and read-only; a running Cell is updated in place.
  While the model writes a Python/R fence, one transient draft block is updated
  in place and is replaced by the immutable Cell only when execution starts.
- **Manual cells (REPL), opt-in** — Settings → General → Notebook manual
  cells (off by default; admin-only in team mode; `OPENAI4S_NOTEBOOK_REPL=1`
  forces it on) enables multiline Python/R input. Shift+Enter appends a new Cell; it never edits an executed
  Cell. User Cells and Agent turns share the same per-session FIFO execution
  coordinator.
- **Exact ownership and cancellation** — runtime events expose the active
  execution owner and queue positions. Cancel/interrupt requests send the exact
  `execution_id` plus `owner.kind` and `owner.id`. The Notebook Stop control
  selects only an active or queued `user_repl` ticket and fails closed when none
  exists, so it does not fall back to interrupting the Agent. Composer/session
  cancel targets the currently displayed exact owner.
- **Action Timeline workbench surface** — the right dock has safe cards for
  native tools (including delegation calls), Python/R Cells, domain mutations,
  and finalization, plus a Recovery card with restore/retry/fresh-restart action
  availability and a Branch panel with checkpoint fork/activate/revert/undo
  controls. Branch activation is an explicit FIFO lifecycle mutation: it stops
  the old runtime, keeps the branch it leaves in an internal checkpoint,
  atomically publishes the selected checkpoint side-state, and
  reports `Active`, `Partial`, or `Failed` recovery instead of pretending that
  arbitrary memory survived. The files of a branch are what is in its folder,
  so coming back finds them as they were left. Context, child-agent, and Sandbox containers remain separate. Permission
  waits still use their existing interactive prompt rather than a persisted
  Timeline card. The frontend starts
  from the latest 500 actions, can explicitly load earlier 500-action pages,
  keeps at most 2,000 actions while retaining the latest state, and never renders
  raw arguments or provider wire state. Canonical token usage is shown; cost is
  shown only when the deployment supplied explicit price metadata when the
  action was recorded, otherwise it remains unknown.
- **Portable Session packages** — a session menu export produces one
  deterministic, versioned ZIP with hashes for the ledger, Notebook, branches,
  workspace CAS, Artifact versions, environment/bootstrap references, lineage,
  plans/review/memory, and non-secret policy state. Import validates the ZIP as
  untrusted input, remaps identities into a new project/root, downgrades
  permissions/capabilities, and always opens `Ended · view only` in a durable
  quarantine. Conversation, Notebook and files remain readable, while every
  live mutation returns 423 until the user explicitly confirms `Restart fresh`;
  package code, hooks and Kernel generations are never replayed. Exact-version
  completion deliveries travel with the package, but their source ids and URLs
  do not: import verifies the restored snapshots, builds local manifests/URLs,
  and atomically rebinds each local message. A missing or inconsistent
  message/ledger relation rejects the package rather than leaving a plausible
  link that cannot reopen. Stage 2 also carries a closed, sanitized Auto Mode
  audit graph. All run, candidate, audit, finding, repair, and decision
  identities are remapped per owner; the effective selection is forced to
  `off`/`user`, Verified claims become Unverified, and the original claimed
  status/terminal reason remain diagnostic provenance across repeated exports.
  Imported wall-clock timestamps record the import boundary rather than
  trusting source clocks; event cursor order preserves chronology. Raw prompts,
  hidden rationale, permission payloads, and reusable authorization never cross
  the package boundary. Each export also carries optional `runtime/*.json`
  evidence and a `DIAGNOSTICS.md` page: the exporting version, platform and
  posture, the session's resolved model configuration (endpoint class and
  fingerprint, never its URL, plus the capabilities actually applied),
  delegated children with their own ledgers, every activity card, host calls,
  permission requests without payloads, compactions without slices, and
  per-call model telemetry from the ledger. Import restores the activity cards
  with their original times, so an imported transcript reads the way the
  sender saw it; `openai4s inspect-package` prints the same diagnosis without
  a daemon, for packages from older releases too.
- **Customize and research UX** — model profiles, Skills/Specialists,
  connectors (catalog, enable/disable, probe, and a secret-preserving launch
  configuration editor), compute, network, memory, permission rules, plan/explore modes,
  voice dictation, uploads/paste/drag-drop, annotations, and bilingual 中文/EN. The
  connector list keeps launch commands in the editor instead of mixing local
  filesystem paths into descriptions. In-tree Python connectors persist a
  portable runtime token that resolves against the current installation when
  spawned, so moving the data directory does not retain the old server's
  interpreter path.
- **Standard environment readiness (opt-in)** — with the Stage 1 flag enabled,
  persistent dashboard and conversation banners show when the `standard`
  Python/R pair is missing or cannot be verified. Settings → Compute lists all
  missing environments and packages and gives the one instruction the CLI
  banner and `doctor` give: copy-only `openai4s setup` for missing
  environments, single packages through Compute; the browser never installs
  them. A normal task may still use
  native control tools or structured finalization. If it routes a Code Cell,
  that Cell is refused before a pending environment switch, identity/attempt,
  or runtime exists; the terminal event opens the Compute repair card. Direct
  Notebook Cells use the same boundary. Approved/resumed scientific plans are
  refused before their status transition until the check is ready.
- **Read-only Auto Mode status** — the composer's session options menu ends
  with three separate lines: *Availability* (whether Auto Mode storage is on,
  or the session is an imported read-only one), *Saved selection* (the preset
  and sub-modes in force and which source won), and *Run* (the actual Auto Run
  on the active branch, if any). A saved `autonomous` selection never reads as
  running or Verified. Under them, the deployment ceilings with each run's
  used/remaining meters (unknown usage stays "No usage recorded", not zero),
  and an **Audit** view of result and permission reviews with a kind filter
  and paging. It only reads `GET /auto-mode` and `GET /auto-audits` — on
  opening, retry, socket hints, reconnect and reopen — and offers no editor;
  the menu's **Auto review** row is still the old post-answer Reviewer switch.
  See [auto-mode.md](auto-mode.md), *Workbench status surface*.
- **Web sharing (off by default)** — the session menu can publish a read-only
  snapshot to `https://<share-id>.<domain>/` through a relay you run, without
  binding a public port. The recipient views the conversation/Notebook/artifacts,
  downloads a portable bundle, and imports it into their own local install to run
  or continue (quarantined until an explicit fresh restart). See
  [webshare.md](webshare.md).

History reads have separate message, step and run-state outcomes. Failed or malformed reads show a short error and a GET-only retry control; they do not become an empty-session welcome screen. Same-session reloads retain confirmed content. WebSocket gaps clear only after all required reads and message reconciliation complete; anonymous live text stays visible until a stable terminal read can align it safely.

Completed Notebook outputs use confirmed immutable Artifact versions for figures, tables and downloads. Missing historical bindings show an unconfirmed state; unavailable versions show a read failure with a retry for that version. Opening the latest version is a separate explicit action. Fixed and latest tabs can coexist, with fixed content, environment and lineage retaining their version when a new head arrives.

JSON tables use the union of object fields in first-seen order, including keys after the 5000-row display limit; at most 100 columns are shown until **Show all columns** draws every column (rows are then cut to the same 500,000-cell budget). Without the Stage 9 workbench, CSV/TSV/JSON tables still sort by a header click (numbers numerically, blanks last) and filter by a substring or `column:value`, over the rows the preview already read. Version comparison is offered only when the workbench is on, because only its routes serve diffs. Mixed arrays retain their complete original JSON instead of dropping rows. Raw text over 300000 characters starts with a marked preview; expanding uses the already fetched text and the download retains the full version.

Customize Diagnostics opens with a passive status read. Explicit checks show each item's status, detail and remedy, with known model/network/compute settings links. Facts are collapsed and limited to 20 keys and 500 characters per item. Results retain their receipt time across settings tabs; a successful configuration save marks them for rechecking. A failed check keeps prior results visibly marked as previous. Suggestions are never executed automatically.

### Local folder analysis / 本地项目文件夹分析

在“新建项目”或“项目设置”中填写本地文件夹路径，或点击“浏览”逐层选择文件夹。
保存后，从项目菜单打开“项目文件”，或在右侧“文件”面板顶部的“项目文件夹（只读）”分组中，
即可查看子目录和文本预览；在输入框中输入 `@` 也会列出文件夹顶层的匹配文件，选中后插入
`@project:<路径>`，智能体据此用项目工具读取或导入该文件（发送时不读取内容）。
智能体从项目文件夹导入的文件与上传文件一样计为“输入”，不计为“生成”。新建该项目下的会话，
例如输入“找到子目录中的 CSV，统计各组的均值并画图”；智能体会按需查找文件，
把选中的数据导入会话工作区，再执行分析。无需逐个上传整个目录。

本地文件夹中的业务文件是只读数据来源；此功能不会把原始目录作为会话输出目录。
分析产物仍出现在会话的文件面板中，删除项目、会话或回退检查点不会删除原始目录。
文件夹绑定保存后可重新打开，也可以在项目设置中清空路径解除绑定。
目录遍历和读取有资源上限；符号链接、凭据文件及不安全别名会被拒绝或过滤。
目录和文件是按需读取的，不表示全部文件已被模型读取。
文件夹选择器展示运行 OpenAI4S 的电脑上的目录；该入口只适用于本机单用户服务。
项目文件夹须位于主目录、系统临时目录或 `/tmp`（macOS 上即 `/private/tmp`）、
外接卷目录（macOS 的 `/Volumes`，Linux 的 `/media`、`/mnt`、`/run/media`）之下，
或位于 `OPENAI4S_PROJECT_ROOTS` 列出的目录（用 `:` 分隔，Windows 用 `;`）之下；
`/`、`/etc` 等系统目录会被拒绝。文件夹选择器在主目录中把 Documents、Desktop、
Downloads 排在最前，并默认隐藏以 `.` 开头的文件夹，勾选“显示隐藏文件夹”后才列出。

绑定文件夹后，OpenAI4S 会在该文件夹下创建 `.openai4s/`，自动保留对话、
执行代码与输出、会话文件版本以及项目名称、说明和上下文。这个专用目录是
源目录内唯一的自动写入位置；API Key、连接凭据和全局配置不写入项目设置。
项目菜单的“本地历史”显示保存目录、最后保存时间和错误，并提供“立即保存”。
打开历史会话可切换保存版本，查看对话、代码、设置，并下载当时的文件。
文件因安全规则或大小限制未保存时，会显示遗漏清单。

每个内容版本保留独立清单；文件内容和对话记录都按 SHA-256 去重存放，新版本只写入
变化的部分，因此历史目录随对话长度线性增长。只有归档内容变化时才产生新版本；
自动保存发生在一次执行（智能体回合或代码单元）结束、上传或修改文件、重命名和切换分支时，
而不是每个代码单元或文件捕获之后。
每次快照记录当前活动分支的对话、代码单元和工作区；之前已保存的分支版本仍可查看，
尚未激活或保存的分支不保证包含在本地历史中。
删除应用内的会话或项目后，本地历史仍保留；重新绑定原文件夹可再次查看。
“继续对话”仅对当前安装中仍存在的同项目会话显示，并打开其当前状态。
旧版本和另一安装的记录是只读回溯资料，不会自动执行代码、恢复内核变量或授权。
`.openai4s/` 默认带有忽略自身内容的 `.gitignore`，也不会混入智能体的项目输入搜索。
当前保存上限为单文件 32 MiB、每个快照的文件合计 128 MiB、整个历史目录 512 MiB
（至多 20,000 个条目），每个快照至多 1,000 个文件、最近的 5,000 条消息和 5,000 个代码单元，
每个会话至多 1,000 个版本。达到上限会显示失败或遗漏，不会删除旧版本腾空间。
达到历史目录上限后，仍有未归档变更的会话无法完成删除前的最后保存，删除会被拒绝
（最新状态已归档的会话仍可删除）；此时可在项目设置中解除本地文件夹绑定后再删除，
已有历史仍保留在文件夹中。
历史记录是持久化数据库的自动副本，强制终止进程时可能落后于最后一次写入；
再次启动会从仍存在的数据库补存。手动“立即保存”会等待保存结果。
删除前最后保存失败时，会保留原会话并提示重试，避免丢失未归档内容。
从项目设置中删除项目时，对话框会说明没有删除的原因；先解除本地文件夹绑定，
删除时就不再需要这次保存。

Linked projects automatically keep local history in `<project>/.openai4s/`.
The **Local history** menu shows actual save status, supports an explicit save,
and opens saved conversations, code, settings and downloadable file versions.
Project name, description and context are preserved; provider credentials and
global configuration are excluded. Immutable revisions reference deduplicated
SHA-256 objects for both files and conversation records, so each revision
stores only what changed and the archive grows linearly with the conversation;
omissions are shown when a file cannot be retained. A revision is created only
when archived content changes. Autosave runs when an execution (an agent turn
or a cell) ends, after a file upload or edit, a rename or a branch switch, not
after every cell or file capture.
Each snapshot covers the active branch's conversation, cells and workspace.
Previously saved branch revisions remain available; branches never activated
or saved are not guaranteed to appear in local history.
Deleting a project or conversation in the application keeps this directory.
Relinking it in another installation allows read-only inspection; it does not
restore a live kernel or import execution permissions. Continue opens only a
session still present in the current project, at its current state.
Retention is bounded: 32 MiB per file, 128 MiB of files per snapshot, 512 MiB
and 20,000 entries per project archive, 1,000 files and the latest 5,000
messages/cells per snapshot, and 1,000 revisions per session. Limits produce a visible
failure or omission; they never silently prune earlier revisions. Once an
archive limit is reached, a session with unarchived changes cannot complete
its final save before deletion, so the deletion is refused (a session whose
latest state is already archived can still be deleted); unlink the project
folder in Project settings to delete without archiving (the existing history
stays in the folder). Autosave is a secondary copy of
the live database and may lag an abrupt process exit; startup retries from
the retained database. A failed final save blocks deletion while keeping the
original session available for retry. When a project is deleted from Project
settings, the dialog says why it was kept; a project whose folder is unlinked
first is deleted without this save.

The agent uses `project_list_dir`, `project_glob`, `project_grep`, and
`project_read_file` with paths relative to the current session's project.
`project_import_file` copies a chosen file into the managed workspace before
analysis. For example, a Python Cell can run:

```python
import pandas as pd

item = host.project_import_file("data/measurements.csv")
table = pd.read_csv(item["path"])
print(table.describe())
```

R analysis can read the imported workspace file after the agent imports it
through the native tool. A new import reads the source again; an existing
import is a snapshot, not a live filesystem mount. Choosing a project in the
project menu opens that project's conversation, so its source folder matches
the conversation used for analysis.

## Notebook lifecycle and truthfulness

Python and R are lazy, independent persistent slots. A metadata-only or
tool-only turn does not start either kernel. The Notebook shows generation,
branch/revision placeholders, owner/queue, and states such as
`Live / Busy / Ended · view only / Restoring / Partial / Failed` when the
corresponding projections are available.

Stopping/restarting a kernel preserves messages, Cell history, workspace files,
and Artifact versions, but not arbitrary in-memory objects. Stop, in the
Notebook and in the Compute panel, also cancels the messages and Cells waiting
in the session's queue; they do not run after a new start. The question before
it says so, and the message after it gives the number the server cancelled. A
daemon restart must not be described as namespace recovery unless the verified
recovery pipeline actually rebuilds and validates that state.

## Session-domain feature status

The Gateway now exposes the session-domain read/write adapters, while several
product affordances remain intentionally partial:

| Feature | Status |
|---|---|
| Action Ledger and safe Timeline projection | Backend, redacted max-500 latest/older/newer REST windows, UI cards, and an explicit “load earlier actions” control are implemented. Completed recent history reloads from REST; there is no separate durable per-action WS backlog. |
| Durable approval after daemon restart | Pending cards reload directly from SQLite without starting a kernel/runtime. A live decision resumes its exact blocked call; a post-restart approval never replays stored arguments, records the old action as unexecuted, and exposes an explicit “Continue and replan” control. Restart-only `once` grants are exact and expire after 15 minutes. |
| Checkpoint / branch / revert preview | Content-addressed snapshots and public checkpoint/fork/activate/preview/apply/undo routes are implemented. Durable Cells and user messages best-effort capture exact cursor checkpoints; only records with a proven mapping advertise Fork, while old history returns 409. The UI exposes Cell Fork and, on a stored user message that carries an exact cursor checkpoint, a branch-from-this-question control while `fork_from_message` is enabled. That control asks for the same confirmation as a branch switch, because the kernel restarts, then posts once with `from_message_id`, opens the new branch and puts the question back in the composer; a cancel creates nothing. Where the session cannot switch branches, it only creates the branch and leaves it unopened. Internal checkpoints stay collapsed. Activation first keeps the branch it leaves in one of them, and takes the files of the opened branch as they are in its folder. It restores Artifact heads, environment and the checkpoint's full plan/review/memory snapshot, then rebuilds a branch-bound runtime. The session's own permission rules and its own Skill and specialist switches stay as they are; a revert restores the checkpoint's. A file deleted since the checkpoint is named in the answer. Legacy checkpoints without that sidecar report `Partial` and preserve live structured state. Revert/Undo project provider history, chat and Notebook from the same append-only cursors. |
| Recovery Journal and verified recovery pipeline | Status/actions and `restore`/`retry`/`restart_fresh` mutations are implemented for the active branch. Candidate workers publish only after bootstrap, CAS/Artifact validation, replay-safety and state validation. Bootstrap v2 captures the actual worker's complete package set, locale, interpreter prefix and SDK/provenance/Host protocol versions. Skill-load diagnostics never leak into ordinary Cell output, but they share the untrusted Cell interpreter and therefore cannot authorize durable sidecar replay; observing one marks that generation unrecoverable. Arbitrary historical namespaces without a verified recipe still end Partial. |
| Python/R `.ipynb` export | Deterministic export routes are implemented, and the Notebook header and provenance execution view share one download control. Its button saves the clean Notebook (one `.ipynb`, or a `.zip` when both Python and R cells remain in it). Its menu has the raw execution log as a ZIP, the raw Python and R `.ipynb` files, the Markdown form and the executed sources. |
| Standalone Jupyter adapter | Optional `openai4s-python` / `openai4s-r` KernelSpecs and a lazy `ipykernel` wire bridge are available outside the daemon. They use independent namespaces and do not attach to Web-session Host RPC, artifacts, ledger, queue, or recovery. |
| Scientific renderer registry | Safe catalog and version-bound descriptor routes are implemented and drive dedicated 2D chemistry, genome, sequence/MSA, and LaTeX UI components. Descriptors stay bound to immutable Artifact versions and provenance. |
| Variable Inspector | Manual Python/R namespace refresh is implemented through a dedicated idle-only protocol request. It never starts a worker, never runs a Cell, avoids custom repr/active bindings/promises, and fails closed while Busy/Restoring/Ended. Fingerprints are bounded samples, not namespace snapshots. |
| Local model discovery | Settings → Models scans a fixed literal-loopback catalogue with proxies and redirects disabled. Results are suggestions only; a user must explicitly add a profile. Unknown local model capabilities stay conservative until explicitly configured. |
| Context composition / security panels | Safe session-specific REST projections and frontend containers are implemented. Sandbox status aggregates the Python/R workers that actually started and takes the weaker claim when they differ; it remains `not_started` only until neither language has run a self-test. |
| Delegation durability and policy | A session-wide persisted tree owns the spawn budget, child progress/results, cancellation propagation, and turn-boundary steering inbox. Child model/steps/permission/capability restrictions are enforced at both native-tool catalog and Host RPC boundaries and may not widen their parent's ceiling. Daemon restart preserves the tree but truthfully marks unfinished children `stopped: daemon_restart`; it does not claim process continuation. |
| Session export/import | Deterministic hashed packages and the dashboard/session-menu UI are implemented. Packages preserve branch-owned conversation, complete canonical provider groups, Revert projection metadata, Notebook/Artifact/lineage state, evidence-review history and checkpoint plan/review/memory snapshots. The text of memories from outside the session's project is left out unless the session menu's "Export session package with all memories" (`?memories=all`) asks for it. Import rejects traversal, duplicate/symlink entries, tampering, compression/size/secret violations, never overwrites an existing session, never starts a Kernel, and remains durably quarantined until a confirmed fresh restart. |

The frontend deliberately treats absent routes as unavailable: controls are
disabled or show an empty state rather than mutating history or pretending a
backend action succeeded.

## Example session (on demand)

When the session list is empty, the dashboard offers **Run the example
analysis**; it posts `{"confirm": true}` to `POST /api/v1/example/session`. A
fresh boot runs nothing unless `OPENAI4S_SEED_DEMO=1` is set (see
[Configuration](configuration.md)), and either path seeds at most once. The
example is a NIF3/DUF34 protein-family analysis that calls the real UniProt and
RCSB PDB APIs plus a bundled MCP connector, running six deterministic Notebook
Cells without an LLM key:

1. UniProt sequence retrieval.
2. A bundled MCP connector call.
3. A Kyte-Doolittle hydropathy plot.
4. `family_biochemistry.csv`.
5. An RCSB search and `nif3_structure.pdb` download.
6. `nif3_report.md`.

Network-unavailable steps are skipped and reported; demo data is never
fabricated.

### Conditional text editing / 文本条件编辑

The text editor reads a fixed version and verifies its SHA-256 before enabling
Save. Each write carries that baseline version; a concurrent update produces a
conflict instead of overwriting newer content. A lost or malformed save response
keeps the draft and checks version facts using reads only. Even matching current
bytes do not identify which request wrote them, and the UI never resends an
unconfirmed save automatically. Historical version tabs remain read-only.

While a turn, a Cell, a background job or another change holds the session's files,
the server refuses a save with `409 trusted_capture_busy` and writes nothing. The
status line says so, and the draft stays open: it can be edited and saved again, and
Save is refused until that has finished. The page does not save it by itself. If the
file has got a new version meanwhile, the next save reports a conflict.

Drafts live only in the current page's memory, keyed by session, artifact and
baseline version: at most 10 drafts and 8 MiB of original plus edited UTF-8 text.
Oversized files remain read-only. Tab/session changes, real-time refreshes and
failed saves retain drafts. Files → Retained drafts remains available after source
file/session deletion, with selectable text and explicit discard controls.
Closing an editor retains its draft; discard-and-close frees a slot. The page
asks before leaving with unsaved or unconfirmed work. Cancelling a browser reload
preserves memory; accepting it or terminating the browser destroys that memory,
so save or copy first. Nothing is written to browser persistent storage.

文本编辑器先读取固定版本并核对 SHA-256，才允许保存。每次保存携带原始版本；
并发更新会返回冲突，避免覆盖新内容。保存响应丢失或格式错误时保留草稿，只读核对
版本事实；即使当前内容相同，也不能确认是哪次请求写入，因此不会自动重发保存。
历史固定版本标签始终只读。

一轮对话、单元、后台任务或另一处改动占用会话文件时，服务端以
`409 trusted_capture_busy` 拒绝保存，什么都不写入。状态行会说明原因，草稿仍可继续
修改、再次保存；它结束之前保存仍会被拒绝，页面也不会自动补存。如果这期间文件有了
新版本，再次保存会提示冲突。

草稿仅保留在当前页面内存，按会话、产物和基线版本隔离，最多 10 份，原文及修改
文本的 UTF-8 总量最多 8 MiB；超大文件只读。切标签、切会话、实时刷新和保存失败
均保留草稿。Files 中的「保留的草稿」即使在源文件或会话删除后仍可访问，支持选择
复制及明确放弃。关闭编辑器保留草稿，「放弃并关闭」释放名额。有未保存或结果未知
的修改时离开页面会提示；取消浏览器刷新保留内存，明确继续刷新或终止浏览器会清空
内存，须先保存或复制。草稿不写入浏览器持久化存储。

Ship the backend, frontend source and committed Vite dist together, and roll
back that same set together; no schema or migration change is involved.
后端、前端源码与已提交 Vite dist 必须配套交付和整套回退；不涉及 schema 或迁移修改。


### Files filtering and pages / 文件筛选与分页

Files combines filename, a human type (Tables, Images, Reports & documents,
Code, Structures & sequences, Other — the same table on the client and in `GET .../artifact-index?kind=`)
and Uploaded/Generated filters. The cards,
displayed count, empty message and Load more all describe the same result. A
session starts at 50 files and adds 50 per click; changing any filter or the
session/scope starts a new first page. Refresh preserves the number of requested
slots, including a partially filled final page. Session scope lists starred files
first, then newest first, oldest first or by name (the sort control); it used to
fall back to the random artifact id. Hidden files stay excluded unless **Show
hidden** is ticked, which lists them with a **Show in list** button (the Viewer
menu offers the same), and
distinct artifact IDs remain distinct even when their names match. Project scope
keeps the server's artifact-index order and pagination, with hidden rows excluded
before the page limit (or included with `hidden=1`), and groups the loaded rows
by session: one collapsible group per session, headed by its name, file count
and the newest file's time. A **Grid / List** switch lays the files out as
thumbnail cards or as compact rows (name, description, kind and size, time; no
thumbnail reads); the choice is remembered in the browser when storage allows. Rename renames the workspace
file too, keeps the extension when none is typed, stays in the file's folder and
refuses a name already in use (`409 artifact_exists`). The Viewer's single **Copy
link** copies the full URL. Late responses and
artifact events from a previous session cannot replace the current cards.
The Viewer menu's **Show in conversation** scrolls the transcript to the step
that produced the shown version (opening its step group), or to the answer that
links a file no Cell wrote; a file of another session opens that session first.
A file a manual Notebook cell wrote (such a cell never appears in the
conversation) is located in the Notebook instead.
Clicking a file name in an answer opens it in the panel and also scrolls to the
step that produced it. Open file tabs in the right panel reorder by dragging one
onto another, or with Ctrl+Shift+← / → (on the focused tab, or on the active
file tab while focus is outside a text field); the fixed tabs keep their places.
Provenance has a **Review** tab: the automatic or requested reviews that looked
at exactly the shown version, with the findings that name the file first and
each finding's follow-up outcome (Fixed / Not reproduced / Unresolved); a
version made after a review lists that review as one about an earlier version.
Provenance → Code offers a **standalone reproduction script** above the code of
the Cell that wrote the version: only on a click, one model call (counted in the
session's usage) turns the Cells the version depends on (its recorded lineage
and the variables they read) into a script that runs on its own. Only that code
and the file names are sent, never file contents, with credential-shaped values
replaced first. The script is cached with the version, labelled as generated
(model, Cells, time) with Copy and Download; the raw Cell code stays below it.
With no model configured the button is disabled and says so. A variable is taken
from the Cells that had run before in the same kernel: those of the same branch,
and never a background Cell, which counts only for the files it wrote. A script
that an earlier release made from the wrong Cells stays, with a note that names the
right ones and asks for a new script.

Files 可组合文件名、按人能读懂的类型（表格、图片、报告与文档、代码、结构与序列、其他；前端与
`GET .../artifact-index?kind=` 用同一张表）及上传/生成来源筛选。卡片、显示数量、空状态和
「加载更多」基于同一结果。会话首次显示 50 项，每次再加载 50 项；改变筛选、
会话或范围会重置第一页。刷新保留已请求的容量，包括尚未填满的最后一页。
本会话范围先列星标文件，再按排序控件「最新在前 / 最早在前 / 按名称」排列（以前退回到随机的产物 ID）。
隐藏文件默认不显示，勾选「显示已隐藏」后会带「在列表中显示」按钮列出（查看器菜单也提供同一操作）；
同名但不同 ID 的产物不合并；项目范围沿用服务端索引顺序，并在分页前排除隐藏记录（`hidden=1` 时包含），已加载的记录按会话分组：每个会话一个可折叠分组，组标题带会话名、文件数和最新文件的时间。
「网格 / 列表」切换让文件以缩略图卡片或紧凑的行（名称、说明、类型和大小、时间；不读缩略图）显示，浏览器允许时记住选择。
重命名会同时重命名工作区里的文件，未写扩展名时保留原扩展名，只能在原文件夹内改名，名称已被占用时拒绝（`409 artifact_exists`）。
查看器只保留一个「复制链接」，复制的是完整 URL。
上一会话的迟到响应和产物事件不能覆盖当前卡片。
查看器菜单的「在对话中定位」会把对话滚动到生成当前版本的步骤（并展开它所在的步骤组）；没有单元写过的文件则定位到链接它的回答；其他会话的文件会先打开那个会话；手动 Notebook 单元写出的文件（这类单元不出现在对话里）改为在 Notebook 中定位。
点击回答里的文件名会在右侧打开文件，同时滚动到生成它的步骤。
右侧打开的文件标签页可以拖到另一个标签页上重排，或按 Ctrl+Shift+← / →（在获得焦点的标签页上；焦点不在文本框时也作用于当前文件标签页）；固定标签页位置不变。
溯源有「审阅」页签：列出检查过当前显示版本的自动或请求的审阅，先列提到该文件的发现，并显示每条发现的跟进结果（已修复 / 无法复现 / 未解决）；审阅之后生成的版本会把那次审阅列为对较早版本的审阅。
溯源 → 代码在生成该版本的单元代码之上提供**独立运行的复现脚本**：只有点击才会调用一次模型（用量计入本会话），把这个版本依赖的单元（已记录的血缘及其读取的变量）整理成可以单独运行的脚本。只发送这些代码和文件名，从不发送文件内容，疑似凭据的值会先被替换。脚本按版本缓存，标明为模型生成（模型、单元、时间），可复制和下载；单元的原始代码仍在下方。没有配置模型时按钮禁用并说明原因。变量只取自同一个内核里先前运行过的单元，也就是同一个分支的单元；后台单元只因它写出的文件而计入，不作为变量的来源。早先版本用错单元生成的脚本会保留，并注明正确的单元，提示重新生成。
