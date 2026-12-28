# 与代码同行的文档

[English](README.md)

随 OpenAI4S 源码一起分发的文档放在这里，历史遗留的兼容链接也保留在这里。公开的双语网站由
[`Nobody-Zhang/openai4s-docs`](https://github.com/Nobody-Zhang/openai4s-docs)
单独维护；本目录里的内部计划不会发布到那个网站。

## 文件

| 文件 | 职责与状态 |
| --- | --- |
| `windows-wsl-parity-audit.md` | bca1183f 基线的 WSL2/macOS 对齐调查：已复现缺口、脚本/进程盘点、用户流程验收及修复顺序，不代表发版认证。 |
| `windows-wsl-parity-audit_zh.md` | WSL2/macOS 对齐调查的中文正文。 |
| `windows-wsl-parity-evidence.json` | 真实 WSL 下使用合成数据的探针回执，包含 Windows 互操作边界与安全密钥存储观察。 |
| `windows-wsl-shell-inventory.json` | 基线逐文件脚本清单、Ubuntu Bash 语法结果、生成模板及可识别的 Python 进程调用。 |
| `skill-development.md` / `skill-development_zh.md` | 实证分析 Skill 开发记录、已实现 API 与验证边界。 |
| `architecture.md` | 当前的双循环架构与 Host API 概览，也是贡献者使用的兼容入口。 |
| `openmhs.md` / `openmhs_zh.md` | OpenMHS 模拟实验室：自动发现的固定版本 `third_party/OpenMHS` 子模块（安装包用户运行 `openai4s lab setup`）、`openai4s lab` 命令行、实验室标签页及其设备市场、MHS 与 MCP 两种接入面、受治理的 MCP 调用与可信停止边界。 |
| `ark-agent-plan-9.9.png` | 源码仓库根 README 展示的火山方舟 Agent 套餐价格截图。 |
| `auto-mode.md` | 冻结的 Stage 0 Auto Mode 产品契约与当前 Stage 1–12 实现契约：无矛盾预设与优先级、有限预算上限、候选/终态真值、持久证据、恢复、投影规则，以及各阶段互相独立且默认关闭的渐进开启边界。 |
| `auto-mode-stage12-evidence.md` | Stage 12 证据表：Stage 0–12 对应的集成实现、定向验证、回滚条件与可复现的完整门禁。 |
| `backend-extension-guide.md` | 当前的扩展接缝：新增一个 Tool、Host 服务、存储仓储、provider、Skill 或 Web 会话服务时，各自该接在哪里。 |
| `backend-refactor-architecture.md` | backend refactor 的历史设计记录。它记的是当时定下的方案，不能用来证明当前已经端到端实现。 |
| `compute.md` | 远程计算、BYOC provider 与 `host.fold` 的行为和限制。 |
| `configuration.md` | provider、环境、daemon、内核与数据目录分别怎么配置。 |
| `docker.md` | 双语容器指南：公开 GHCR 1.0.4 镜像、固定版本的拉取与运行命令、`compose.yaml`、Kubernetes 清单，以及通配绑定究竟改变了什么。它把容器与内核沙箱之间的取舍说清楚，而不是暗示容器能替代沙箱；写明镜像期望的 `OPENAI4S_SECRET_<SCOPE>_<NAME>` 推导变量名；也列出了今天真实存在的限制——没有 R、不挂载检出就没有 OpenMHS 实验室、不支持 IPv6、没有访问日志。启动日志不含访问令牌；`docker exec … openai4s url` 会打印登录链接。 |
| `jupyter.md` | 可选的 Jupyter 适配器：它对外暴露什么、执行边界划在哪里，以及相关的兼容说明。 |
| `model-backend-bringup.md` | 模型 backend bring-up 与准入指南的英文版。 |
| `model-backend-bringup_zh.md` | 框架级加速器路由、checkpoint staging、真实推理 canary 准入、connector 可移植性，以及依赖 checkpoint 的模型工具扩展契约。 |
| `package-architecture.md` | 分解工作期间使用的历史清单，记录包与归属关系。 |
| `platforms.md` | 代码实际强制执行的平台支持矩阵：macOS 稳定、Linux beta、Windows **拒绝启动**而不是仅仅警告。它点名尚未满足的门槛（Developer ID 签名与公证，这也是 1.0.4 的 DMG 只做 ad-hoc 签名、并在发布 workflow 之外手动挂载的原因）而不是暗示已经满足，并解释各层级差异的来源——不是代码不同，而是被证明的程度不同。此外还回答了另一个问题：每个平台真正发出去的是什么，以及为什么「有 Windows 下载」和「Windows 平台被拒绝」并不矛盾。 |
| `plan-corecoder-refactor.md` | 内部的历史重构计划；不进入公开网站的内容。 |
| `refactor-plan.md` | 为保留决策上下文而留存的历史迁移计划。 |
| `release-validation.md` | 发布要过的几道关卡：本地关卡、证据包、被强制的契约、macOS app image、Linux app bundle、Windows 包、可信发布、draft-first 流水线，以及有意留在 CI 之外的外部关卡。它还把 macOS 的签名状态收敛成一个具名取值，由证据而不是由配置算出，并且直说本版本里 `verified` 不可达——不需要任何读者从「没有声明」里去推断一条限制。 |
| `rl/` | Agentic RL 轨迹契约：版本化 Science Trajectory 包络、Action Ledger 关联、委派命名空间、Segment/Host 事实，以及运行时证据与外部 Reward/Trainer 的边界。 |
| `std/` | 发布在 openai4s.org/std/ 的标准库参考手册里手写的那部分：`host` 函数怎么分组、每个条目的中文说明、示例、各章正文和主题。签名、说明、工具 schema 和命令选项不放在这里：[`scripts/build_std_book.py`](../scripts/build_std_book.py) 在构建站点时从包里读取。 |
| `science-connectors.md` | `science_search` 背后的十八个公开科学数据库（ClinVar、PubMed 和 ClinicalTrials.gov 自 G-116 起默认开启；设置 `OPENAI4S_STAGE10_SCIENTIFIC_CONNECTORS=0` 可去掉这三个）：各自的接口、学科范围，以及归一化后返回的记录字段。另有并列记述的两个火山引擎托管面 —— 豆包搜索 Custom（首选的托管网页搜索，其产品检查刻意不设兜底）和固定的 `volcengine-datapro` MCP Streamable HTTP 专业数据集连接器 —— 二者共用的 Agent Plan Key 都经 SecretBroker 保管，仅在拼装每个出站请求的那一刻才解析出来。 |
| `security.md` | 威胁模型、信任边界、各层防护与已知的覆盖缺口。 |
| `skills.md` | 内置与用户 Skill 的格式、加载方式、sidecar 与生命周期。 |
| `startup-guide.md` | 双语 macOS 1.0.4 上手全流程：ad-hoc 签名的 Apple Silicon DMG 及其 Gatekeeper 首次启动，或在 Apple Silicon 与 Intel 上通过 PyPI 安装；首次设置向导、模型协议，以及豆包搜索和备用引擎。 |
| `upgrading.md` | 升级指南，新的在前。1.0.5（schema 52 到 54）：先备份、后台单元现在记下的所在分支、可能需要你修改脚本的四处变化（空的子代理列表、写明 `/work` 或到了时限的沙箱任务、删除仍有远程任务的内容），以及远程任务、分支、停止、上传、表格和 API 客户端的行为变化。1.0.4（schema 52，无迁移）：先备份、为什么回退仍要用那份副本，以及联网请求、命令批准、沙箱、模型端点、限定 Skill 名单的子代理、会话包和 API 客户端的行为变化。1.0.3（schema 45 到 52）：先备份、需要 Python 3.11 或更新版本、升级成功后现在会保留的那份升级前数据库副本、按规则保存形式改写的已存联网规则，以及 API 客户端能看到的变化。1.0.2（schema 43 到 45）：先备份、新记录的单元所运行脚本与普通消息提交回执、改名的模型失败码，以及每次都要询问的软件包安装。1.0.1（schema 36 到 43）：先备份、Agentic RL 运行时新增的 `rl_*` 表，以及为什么回到 1.0.0 只能恢复自己做的那份副本。1.0.0（schema 35 到 36）：先备份、绑定到精确字节的数据集校验回执，以及需主动启用的 OpenMHS 实验室。0.3.1（schema 32 到 35）：先停 daemon 并复制数据目录，因为 judge 审计改写成功后会删除自己的升级前副本，且不支持降级；然后是出口 allowlist 关卡、令牌不再进日志、后台 Cell 收据，以及 `GET /frames/{fid}/delegations` 的形状变化。0.2.x 到 0.3.0：首次启动前备份 `openai4s.db`（schema 从 27 升到 32）、为什么不支持退回 0.2.x、现在总是必需的访问令牌，以及升级用户会遇到的其他变化。 |
| `upgrading_zh.md` | 升级指南的中文版。 |
| `team-server.md` / `team-server_zh.md` | 多用户模式的运维页：开什么、按什么顺序开、每个开关到底暴露了什么。里面所有东西默认都是关的，所以默认安装仍是它一直以来的那个单用户工作台（INV-1）。它对两件最容易搞错的事说得很直白——团队模式加的是账号而不是"可以暴露"；relay 也不是访问实验室服务器的第三条路（它发布的是单个会话的脱敏投影，不是工作台）。 |
| `team-server-plan.md` | 多用户 Team Server 模式的冻结执行计划（M1 多租户 → M2 治理 → M3a/M3b Slurm 编排 → M4）：产品决策、约束性不变量、逐里程碑工作项与门禁，以及为自主执行代理写就的非阻塞规则。该计划是意图记录；执行期间只允许追加其「偏差记录」附录。 |
| `TODO.md` / `TODO_zh.md` | 双语「未了事项」台账：仓库已决定要做但还没做的后续项，每一条都写明「做完」长什么样。已规划的 v0.3 工作在 `next-version-progress.md` 里；这份文件收的是待办项，通常其负责主体在代码库之外。 |
| `webapp-api.md` | REST/WebSocket 功能面的详细契约与兼容行为。 |
| `windows-wsl.md` | 双语 Windows/WSL2 安装与运维指南：Ubuntu 24.04、bubblewrap 安装前自检、校验后离线安装、安全浏览器 URL、后台生命周期、国内镜像，以及 localhost:7897 在 NAT/镜像网络下的区别。 |
| `response-schemas.json` | 离线套件触达的每条 HTTP 响应的形状，从真实响应里抓取固化，不是手写的。由 [`scripts/capture_response_schemas.py`](../scripts/capture_response_schemas.py) 生成；这里出现 diff 就意味着某条 route 改变了它的返回。覆盖率是部分的，而且刻意可见：文件里没有的 route，就是没有任何离线测试触达的 route。描述宿主机而非 API 的子树——内核的 `sandbox` 块，它的字段**类型**在能强制 sandbox 的机器和不能的机器上本就不同；以及 `default_host`，compute registry 把它定义为 `"<alias>" \| null`，于是配了 ssh alias 的机器与没配的机器对它的类型看法不同——记为 `machine_state`，不予固化。把这类字段钉住并不能抓到漂移，只会把抓取这份文件的那台机器冻结下来，然后把其他每一台机器都报成 API 的破坏性变更。带 `stubbed_backend` 标记的测试不贡献任何形状：把服务换成桩之后，路由返回的是编造出来的东西，把它作为契约发布比让这条路由没有形状更糟，因为读的人会当真。这些路由改由单元测试看守。 |
| `response-contract.json` | 有哪些 route，以及每条 route 给出的是**哪一类**答案——调用方据以分支的状态码与 content type。它和上面那份一样是抓取出来的、不是手写的，只是方法不同：[`scripts/capture_response_contract.py`](../scripts/capture_response_contract.py) 不带任何参数地把每条已知 route 打到真实 handler 上，所以大多数条目记录的是调用方写错时拿到的那个 4xx，而不是成功响应体。这也是它无需重跑整个套件、因而足够便宜的原因。当某条可路由的 route 在这里根本没有条目时，`--check` 判定失败——一条驱动不到的 route 是测试的缺口，不是可以容忍的缺席。两份文件里它更粗：这份说的是「route 会应答，以及以什么形式」，`response-schemas.json` 说的是「里面那个 JSON 长什么样」。 |
| `plan-crosswalk.json` | 综合报告中 56 条原始提案各自的真实去向，以可机器校验的数据形式存在，而不是散文里的一张表。每个 `(source, original_id)` 一行，记录整合去向、来自受限词汇表的状态、证明它的测试，以及——对任何未验证项——缺失的那次运行。`tests/test_plan_crosswalk.py` 强制 56 个唯一 key 各出现一次，因此重复行、丢失行，或者一个指不到任何现存测试的 `closed`，都会失败而不是被忽略。状态来自一次只读的生产调用链审计，不继承 [`next-version-progress.md`](next-version-progress.md)。 |
| `v02-decisions.md` | nextgen 改进提案第 8 节里那些待定决策的所有者签署答复，2026-07-20 冻结。依赖其中任何一条的工作，在答案被记录到一个 reviewer 查得到的地方之前不得启动。每一行还写明这个选择放弃了什么——代价看不见的决策，后来会被悄悄推翻。|
| `v020-linux-release-prep.md` | v0.2.0 Linux 半边的维护者材料：发布说明草稿，以及产出桌面 tarball、wheel、sdist 所需的系统软件包与完整命令。它不发布。中文对应文件是 `v020-linux-release-prep_zh.md`。 |
| `v020-linux-release-prep_zh.md` | v0.2.0 Linux 桌面发布准备材料的中文对应文件。 |
| `v03-decisions.md` | v0.3 的所有者签署答复，2026-07-26 冻结，包含推翻 v0.2「每个 Phase 一个大 PR」的那一条，以及本版本据以衡量的验收口径。它还用一张表列出所有无法从工作副本验证的事项——GitHub Actions 的真实执行、Developer ID 证书、公证、PyPI OIDC、实机浏览器、Linux CI——好让它们不出现在「已验证」一栏是有意为之，而不是疏漏。2026-09-14 的修订记录了 v0.3.0 发布相关的决策：不发布 DMG（D11；2026-09-17 改为附带 ad-hoc 签名的预览镜像）、把 crosswalk 中唯一处于 open 状态的 P0 行 R2/P0-03 作为已声明的已知限制予以豁免（D12-W1）、发布 Windows/WSL2 zip（D13），以及发布 npm Skills 包 0.3.0（D14）。 |
| `next-version-progress.md` | v0.3 的逐项事实记录：什么落地了、在哪个提交、以及那一列真正承重的内容——为证明每个新测试确实会失败，把什么缺陷放了回去。不会失败的测试什么也没测，而存在一个同名的类不构成完成证据。凡是证明所需的那次运行需要本仓库没有的机器，一律标 `Implemented but unverified` 并写明缺的是哪一次运行。|
| `next-improvements-20260914.md` | 本轮 next 分支 T0–T9 顺序执行记录、验收状态与真实 Ark 请求及用量证据。 |
| `pre-upgrade-snapshot-design.md` / `pre-upgrade-snapshot-design_zh.md` | P2-01 准备：一份已校验预升级 DB 快照、私有有界发布、独立目录恢复边界及未来故障验收；不改变运行时或迁移。 |
| `inbound-connection-design.md` / `inbound-connection-design_zh.md` | P2-02 准备：HTTP／请求头／上传／WS 分阶段预算、有界准入与状态余量、真实连接释放和本地故障验收；不启用新配额或期限。 |
| `delegation-continue-design.md` / `delegation-continue-design_zh.md` | D1 准备，**本版明确不实现**：基于现有请求／尝试行的只读可继续性投影与拒绝原因码、按 root/child/request/attempt 绑定的幂等准入键、异步受理与观察超时语义、与执行协调器和可信捕获限制的关系、同步接口兼容性，以及使用真实 runner 的后续验收矩阵。 |
| `compute-observation-design.md` / `compute-observation-design_zh.md` | D2 准备，**本版明确不实现**：单任务、只读观察的 provider 契约（可观察或不支持观察、最后观察时间、unknown、超时、身份绑定）与 `result()` 显式取回的分离、与 C1 列表字段的关系、零文件写入与不重提约定，以及后续验收用例；不新增路由、轮询器、持久字段、provider 操作，也不改变 `result()`。 |
| `webapp.md` | Web workbench 的概念、投影、状态与面向运维的行为。 |
| `webshare.md` | Web 分享：只读快照 + 出站 relay 隧道、部署方式与信任模型。 |
| `experimental-judgment.md` | 默认关闭的实验性语义判断层（TypeSafe Jev）操作说明：它是什么、每项能力会发送什么、如何开关、doctor/审计状态、已知限制、毕业标准、FAQ。 |
| `experimental-judgment_zh.md` | 实验性判断层操作说明的中文正文。 |
| `experimental-judgment-removal.md` | 逐步移除清单：要删的文件和目录、每个挂载点（文件 + 函数 + 钩子）、UI、设置 key、egress（无）、计数位点、README 行。按它做完后离线套件应当是绿的。 |
| `release-notes-judgment.md` | 下一份 GitHub Release 可粘贴的 **Experimental** 条目。面向用户的变更记录仍是根 README 的 News；本树没有未发布的 `v0x-*.md` 槽位。 |

## 在架构中的位置

可执行行为与测试优先于文字描述。历史计划若与 `openai4s/` 或 `tests/` 冲突，以实现和契约测试为
当前事实，并去更新独立的文档仓库。
