<div align="center">

<img src="assets/readme-gifs-hd/openai4s_penta.gif" alt="OpenAI4S · 面向科学家的开源 AI" width="480"/>

### 面向科学家的开源 AI

## 💸 9.9 元豆包 API 复刻 Claude Science

**一个开源的混合式科研智能体。**<br/>
<sub>原生 JSON 工具负责编排与权限；持久 Python/R 内核负责科学执行。</sub>

**由北京大学—元空AI联合实验室推出。**<br/>
<sub>Launched by the Peking University–YuanKong Intelligence AI Joint Research Laboratory.</sub>

<p>
  <a href="LICENSE"><img alt="License: MIT" src="https://img.shields.io/badge/License-MIT-d97706.svg"></a>
  <img alt="Python" src="https://img.shields.io/badge/Python-3.11%2B-3fb950.svg">
  <img alt="Core deps" src="https://img.shields.io/badge/core-pure%20stdlib-58a6ff.svg">
  <img alt="Paradigm" src="https://img.shields.io/badge/paradigm-Code--as--Action-bc8cff.svg">
  <img alt="Tests" src="https://img.shields.io/badge/tests-offline%20suite-3fb950.svg">
</p>
<p>
  <a href="https://github.com/PKU-YuanGroup/OpenAI4S/stargazers"><img alt="Stars" src="https://img.shields.io/github/stars/PKU-YuanGroup/OpenAI4S?style=social"></a>
  <a href="https://github.com/PKU-YuanGroup/OpenAI4S/network/members"><img alt="Forks" src="https://img.shields.io/github/forks/PKU-YuanGroup/OpenAI4S?style=social"></a>
  <a href="https://github.com/PKU-YuanGroup/OpenAI4S/issues"><img alt="Issues" src="https://img.shields.io/github/issues/PKU-YuanGroup/OpenAI4S"></a>
  <a href="https://github.com/PKU-YuanGroup/OpenAI4S/pulls"><img alt="PRs Welcome" src="https://img.shields.io/badge/PRs-welcome-3fb950.svg"></a>
</p>

[English](README.md) · **简体中文**

</div>

---

> [!TIP]
> **为什么是 9.9 元?** 不需要昂贵的前沿模型 Key —— OpenAI4S 跑在**豆包**上,用的是 **火山方舟** 最便宜的**「Small」套餐:¥9.9 / 月**。在 UI 里把供应商选成 `ark`,你就用不到一杯咖啡的钱得到了一个 Claude Science 级的智能体。

<div align="center">
<img src="docs/ark-agent-plan-9.9.png" alt="火山方舟 · Agent Plan —— Small 套餐 ¥9.9/月" width="760"/>
<br/>
<sub>火山方舟 · Agent Plan(个人版)—— 入门的 <b>Small</b> 套餐仅 <b>¥9.9 / 月</b>。</sub>
</div>

---

## 🧬 JSON 编排，Code-as-Action 科学执行

OpenAI4S 刻意保留两个动作平面。供应商原生 **JSON tool call** 处理确定性编排、权限、元数据、外部服务和人工审批；**Python/R Code-as-Action** 在持久内核中执行计算、探索、分析、仿真与长时任务。Python Cell 运行期间可以同步调用内核中的 `host` API；R 是独立的持久分析通道。

工具和代码并非二选一，它们各自承担适合的职责。纯工具或对话型任务可以通过 Engine 自有、严格结构化的 `finalize_response` 完成。科学 Python Cell 保留 `host.submit_output(...)` 契约，包括结构化 Artifact 与指标。`host.submit_output` 是唯一能从 Cell **内部**发出的完成信号；先执行过 Cell 后，后续单独且有效的 `finalize_response` 仍可关闭 Engine。

<table>
<tr><th></th><th>JSON 控制平面</th><th>Python/R 科学平面</th></tr>
<tr><td align="right"><b>适用场景</b></td><td>工作流、权限、元数据、服务</td><td>计算、分析、仿真</td></tr>
<tr><td align="right"><b>动作单元</b></td><td>一个有序原生工具批次</td><td><b>一个完整代码 Cell</b></td></tr>
<tr><td align="right"><b>组合方式</b></td><td>可审计 schema 与资源策略</td><td><code>for</code>、<code>if</code>、库；Python 还支持 Cell 中途 Host RPC</td></tr>
<tr><td align="right"><b>状态</b></td><td>追加式 Action Ledger</td><td>内核内存 + 版本化 Artifact</td></tr>
<tr><td align="right"><b>完成方式</b></td><td>Engine 自有 <code>finalize_response</code></td><td>Python：<code>host.submit_output(...)</code>；R：无 Cell 内完成信号</td></tr>
<tr><td align="right"><b>扩展方式</b></td><td>具名 <code>Tool</code> 子类</td><td>导入库或加载 Skill</td></tr>
<tr><td colspan="3">

```python
# ReAct 需约 14 次往返(read → … → filter → sort → plot)。   OpenAI4S:一个代码 cell。
hits   = [f for f in files if pattern in host.read_file(f)]
top3   = sorted(hits, key=os.path.getsize, reverse=True)[:3]
frames = [pd.read_csv(f) for f in top3]      # 10 万行的 DataFrame 留在内核里……
host.save_artifact(plot(frames))             # ……上下文里只留 "<DataFrame 100000×20>"
```

</td></tr>
</table>

---

## 📣 更新

- **`2026-12-29`** 🛡️ **[`v1.0.5`](https://github.com/PKU-YuanGroup/OpenAI4S/releases/tag/v1.0.5) —— 修复两个安全通告；远程任务、分支和“停止”说到做到** —— GHSA-2wch-q7vm-2cqf：在团队模式的服务器上，成员可以把文件写进别人的会话和服务器数据目录；请先升级这样的服务器，并照公告逐项检查。GHSA-xr4v-9pr3-j383：从别处安装的计算服务，可以经由与守护进程共用的文件夹越出沙箱。取消远程任务会真正结束它，macOS 上可以运行沙箱任务。“停止”总会返回，切换分支后文件都在，变量只在能恢复出原值时才恢复。新增四个材料数据分析 Skill 和 TinyFish 搜索。数据库从 schema 52 升到 54，之后 1.0.4 不能再打开它；首次启动前请阅读 **[升级到 1.0.5](docs/upgrading_zh.md)**。
- **`2026-12-14`** 🛡️ **[`v1.0.4`](https://github.com/PKU-YuanGroup/OpenAI4S/releases/tag/v1.0.4) —— 修复三个安全通告** —— GHSA-gj57-hvww-qg9w：团队成员可经改大小写的 `users/` 路径读他人的个人文件。GHSA-9929-wv86-522v：实验性 LLM 判断可能把守护进程的云端 API 密钥发给无密钥会话的端点。GHSA-hxjv-ph95-4fjp：检查点恢复与委派输出可能顺着单元建的链接写入。另有 39 项加固修复。打开自动评审时，输入框随回答一起可用，不必等评审结束（实测 143 秒 → 46 秒）。Linux 上内核经 vfork 启动；`host.stop_child` 在单元里可用。641 个过往修复已写成属性测试，它们查出的 49 个 bug 已修复。双语标准库参考见 [openai4s.org/std](https://openai4s.org/std/)。数据库仍为 schema 52，无迁移；请阅读 **[升级到 1.0.4](docs/upgrading_zh.md)**。
- **`2026-12-06`** 🔒 **[`v1.0.3`](https://github.com/PKU-YuanGroup/OpenAI4S/releases/tag/v1.0.3) —— 安全版本** —— 本版修复了守护进程自身网络请求中的安全问题：地址检查与实际发出请求的客户端可能把同一个 URL 读成不同的主机。联网批准现在只对提出请求的那个会话生效；单元的网络流量经过受检查的出口代理，默认模式为 `ask`。自动提取提出的记忆要经你确认后才生效，回答会被自动检查；在 Linux 上，团队模式的内核现在能在 bubblewrap 里启动，不再被拒绝。通过 PyPI 或源码安装需要 Python 3.11 或更新版本，桌面安装包与容器自带 Python。数据库从 schema 45 升到 52；首次启动前请阅读 **[升级到 1.0.3](docs/upgrading_zh.md)**。
- **`2026-11-27`** 🧪 **[`v1.0.2`](https://github.com/PKU-YuanGroup/OpenAI4S/releases/tag/v1.0.2) —— 可靠性版本** —— 四轮以真实模型、真实科研任务进行的可用性评审共提出 345 个问题，本版全部修复。消息现在带有提交回执：应答丢失或刷新页面后，浏览器会查询结果，而不是把这一轮再发一次。模型反复宣布要运行代码却不发出代码时，会得到由引擎负责的 `run_cell`；与未执行的单元同时发出的最终回答会被拒绝。安装软件包每次都会询问，并装进内核实际使用的解释器。历史打开的是每一步当时产生的确切产物版本；对话失败时会说明原因，并给出模型设置的入口。本版还新增离线只读 HTML 导出、可选的 **SpecStream** 搜索和中文 CLI 输出，并且首次在发布前实测升级路径（1.0.1 写入的数据，迁移后逐字节回读）。数据库从 schema 43 升到 45；首次启动前请阅读 **[升级到 1.0.2](docs/upgrading_zh.md)**。
- **`2026-11-17`** 🛠️ **[`v1.0.1`](https://github.com/PKU-YuanGroup/OpenAI4S/releases/tag/v1.0.1) —— 跟上方舟 Agent Plan，并带来智能体强化学习运行时** —— 方舟 Agent Plan 已下线 1.0.0 的默认模型，全新的方舟配置因此在第一条消息就失败；默认模型改为 `doubao-seed-2.1-pro`，预设与套餐模型表一致。默认输出预算从 4096 提高到 16384 token，给推理模型留出作答空间；连续两次空回复即以 `no_progress` 停止，不再空转。失败的子代理现在会作为失败返回给父任务；本地登录有效期改为 30 天，不再随浏览器会话结束。本版同时带来智能体强化学习运行时、可选的匿名 **Parallel Search**，以及首次设置中的**接入点模型发现**。数据库从 schema 36 升到 43，首次启动前请先阅读 **[升级到 1.0.1](docs/upgrading_zh.md)**。
- **`2026-11-12`** 🤖 **Agentic RL runtime** —— OpenAI4S 现在也可以作为强化学习的环境：外部 Trainer 负责采样策略，Agent 用真实的工具、权限与内核执行，新增的 `openai4s/rl` 包把每次 rollout 记录成版本化的 Science Trajectory，并导出确定性的 JSON/JSONL 训练数据，以及 Harbor 使用的 ATIF-v1.8 交换格式。Reward、Cost、准入与预算保持为独立的追加式记录；中断的 rollout 会 fail closed，而不是被重放。→ [RL runtime](openai4s/rl/README_zh.md)
- **`2026-11`** 🔭 **`main` —— `v1.0.0` 之后** —— 新增可选的匿名 **Parallel Search**，作为免密钥的备用联网搜索引擎（默认关闭；`openai4s init --search parallel`）；**首次设置**新增**接入点模型发现**：「从端点获取模型」会列出 Ark/OpenAI 兼容、Responses、Anthropic、Gemini 或 Ollama 接入点实际提供的模型 id，不再靠猜默认值。两者都已随上方的 `v1.0.1` 发布。→ [配置](docs/configuration.md)
- **`2026-11-09`** 🔬 **[`v1.0.0`](https://github.com/PKU-YuanGroup/OpenAI4S/releases/tag/v1.0.0) —— OpenMHS 实验室** —— 一次大版本更新：OpenAI4S 以 git 子模块的形式内置 [OpenMHS](https://mhs.openai4s.org)（开源的 Model Hardware Standard）。Notebook 旁新增 **实验室** 标签页：模拟仪器在端点强制的限值、急停与哈希链回执下运行；[OpenMHS 市场](https://mhs.openai4s.org/market/) 的 **746 台设备** 一键（或一条命令 `openai4s lab add <id>`）即可安装，可选原生 MHS 工具或 MCP 连接器接入。本版还新增 **Ollama** 模型与网页工具、可选的 **You.com** 搜索、分子动力学 Skill（共 **612 个 Skill**），以及有读取上限的只读预览。Apple Silicon **DMG** 以 ad-hoc 签名镜像的形式回归，与 Linux、Windows/WSL2、PyPI 和 GHCR 渠道并列。数据库 schema 从 35 升到 36，首次启动前请阅读 **[升级到 1.0.0](docs/upgrading_zh.md)**。→ [OpenMHS 指南](docs/openmhs_zh.md)
- **`2026-10-18`** 📁 **[`v0.3.1`](https://github.com/PKU-YuanGroup/OpenAI4S/releases/tag/v0.3.1) —— 本地项目文件夹与可携带的历史记录** —— 绑定源文件夹、浏览已保存的会话历史、导入带校验的科学数据集，并使用 **611 个内置 Skill**。Linux 与 Windows/WSL2 安装包通过 GitHub 发布，Python 包通过 PyPI 发布，公开容器镜像通过 GHCR 发布。macOS 签名与公证暂缓，当前请使用 PyPI。数据库 schema 从 32 升到 35，首次启动前请阅读 **[升级到 0.3.1](docs/upgrading_zh.md)**。
- **`2026-09`** 🧭 **`v0.3.0` —— 新工作台，以及第一个 Windows 安装包** —— Preact/TypeScript 工作台取代 `app.js` 单体成为默认 UI，本次 release 也在 Linux tarball 之外首次发布 **Windows/WSL2 zip**。每个本地守护进程现在都要求访问令牌：`OPENAI4S_REQUIRE_TOKEN=0` 这个 loopback 豁免已被移除。交互式 HTML 报告运行在独立的沙箱源上；Notebook cell 保留自己产出的精确 Artifact 版本；长上下文压缩真正落地，并能在重启后恢复；委派的子代理继承父会话的环境，并留下持久、可导出的 cell 记录；Auto Mode 以原子方式准入预算，并会停下没有进展的运行。单细胞 RNA 分析 Skill 让总数达到 604。Apple Silicon 的 **macOS 镜像**是 ad-hoc 签名的预览版，未经公证。数据库 schema 从 27 升到 32，首次启动前请先阅读 **[从 0.2.x 升级](docs/upgrading_zh.md)**。
- **`2026-08-24`** 🚀 **`v0.2.0` —— 多平台发布** —— 一个 release，两个桌面安装包：Apple Silicon **`.dmg`** 与内嵌同一套 Python 与科学栈的可移动 **Linux `x86_64` tarball**（Windows/WSL2 zip 已构建、正在稳定化，将随后续版本发布）。底层新增：带 Guardian 审查边界的 **Auto Mode**、诚实的**完成证据对账**（崩溃的 cell 不再可能渲染成干净的成功）、**MCP Streamable HTTP** 传输（含火山引擎 DataPro 连接器与豆包联网搜索）、**Anthropic Messages SSE 流式**、锁定的 **561 个 bioSkills 配方集合**（共 603 个 Skill，可用 `npx` 装到任何地方）、工作台的轨迹账本视图、Docker/Kubernetes 部署、`openai4s --version`，以及让运行中的 R cell 在每个平台都能可靠中断的信号修复系列。
- **`2026-08-04`** 🔭 **`main` —— 通往 `v0.2.0` 的路上** —— **只读会话共享**（经出站 relay 隧道，`openai4s share` / `openai4s relay`）、**七个规范化的公共数据库连接器**（检索结果自带来源与时间）、带版本的 **`/api/v1`** 接口（keyset 分页、统一错误信封、可续传的 WebSocket 游标）、**环境即事务**（`openai4s env plan|apply|rollback`）、脱敏的 `doctor` / `diagnostics` 支持包、默认关闭且可撤销的遥测、逆合成规划 Skill，以及一套 **10 workflow / 20 case 的基准**——它跑在真实的 Store、内核与 dispatcher 上。Linux 与 Windows 桌面包在此构建并验证——Linux 包随上面的 `v0.2.0` 发布，Windows 包将随后续版本发布。
- **`2026-07-15`** 🍎 **`v0.1.0` —— macOS 应用** —— 一键、免工具链的 Apple Silicon `.dmg`，内嵌 Python 与完整默认内核科学栈（rdkit · scanpy · 单细胞栈），并支持 PyPI 安装（`pip install openai4s`）与自动化发布。**第一次用？→ [上手指南](docs/startup-guide.md)。**
- **`2026-07-06`** 🎉 **代码开源** —— 纯标准库 Code-as-Action 引擎、科研 Web 应用、24 个科学 Skill、BYOC 远程计算。

---

## 😮 亮点

- **🧬 混合动作引擎** —— 基于类的原生 JSON 工具负责编排，持久 Python/R 内核执行科学任务。CLI/Web 中的前台语言 slot 惰性启动；tool/finalize 路由本身不会启动它，但个别工具仍可管理专用 worker。
- **📒 Ledger-first 运行时** —— action group/event 和终止事实以追加方式记录；执行尝试、generation 生命周期、用量与 completion record 可持久和重建。
- **🤖 Agentic RL runtime** —— 外部 Trainer 可以把 OpenAI4S 当作 RL 环境：它负责采样策略，Agent 用真实工具与内核执行，`openai4s/rl` 把过程记录成只追加的 Science Trajectory。导出为确定性 JSON/JSONL/ATIF 并带字节哈希；reward 与 cost 是独立的版本化记录，重新打分不会改写执行历史，中断的 rollout 会被如实报告而不是重放。
- **🐍 纯标准库核心** —— 引擎**和** Web 服务器都是纯标准库(`http.server` + 手写 WebSocket，无框架、无依赖)。LLM 客户端仅用 `urllib` 直接对接 OpenAI / Anthropic / Gemini。
- **🔌 一行切换多供应商** —— `ark`（doubao · glm · kimi · deepseek）、`stepfun`（阶跃星辰 Step Plan）、官方 `chatgpt` · `openai_responses` · `claude` · `gemini`，以及 `ollama`（云端或本地），都由一个 `host.llm` 统一封装；在 UI 里即可切换。
- **🔬 OpenMHS 模拟实验室** —— 实验室标签页面向 OpenMHS 市场的 799 台设备：315 台硬件设备跑在 fake 后端上，484 个是仿真，经原生 MHS 工具或 MCP 连接器接入，并受端点强制的限值、急停与哈希链回执约束。其中 221 个仿真还可以在容器里跑它们真实的上游模拟器（先 `python3 -m mhs sim build <id>`，再 `openai4s lab add <id> --backend sim`）。安装、启停与急停始终由人操作。→ [OpenMHS 指南](docs/openmhs_zh.md)
- **🖥️ 科研工作台** —— 实时流式事件、版本化 Artifact、溯源、Action Timeline，以及**默认只读的 Notebook**。只有显式开启开发标志后，才能对共享 Python/R 内核输入多行代码。
- **🔐 分层本地执行防护** —— 严格子进程环境 allowlist、持久审批、与 generation 绑定的一次性 `host.bash` capability，以及 macOS Seatbelt/Linux bubblewrap 沙箱适配器；降级与 fail-closed 状态会显式呈现。
- **🔬 618 个内置 Skill** —— 57 份由 OpenAI4S 筛选维护的 GPU/模型科学、科研工作流与平台操作配方，加上固定版本、MIT 许可的 GPTomics/bioSkills 全部 561 份配方。Skill 是**代码配方**,不是 JSON schema；大型第三方集合按需搜索，在常驻 prompt 中只占一行。用户自撰的 Skill 只落在数据目录里，无法顶替内置 Skill 的信任等级。
- **☁️ BYOC 远程计算** —— 在 provider 已配置且可达时，可通过 `ssh:<alias>` 或内置 **NVIDIA NIM** 集成投送 GPU 作业。通用远程计算仍属 Prototype；`host.fold` 遵守严格的不伪造策略。
- **🔗 只读会话共享** —— 把一个会话发布成快照，拿到链接的人可以查看并导入自己的本地实例，全程经由**你自己运行**的 relay。守护进程从不监听公网端口，只向外拨号。记忆、权限状态与 Key 一律不外流，残留密钥会让发布 fail closed。→ [Web 共享](docs/webshare.md)
- **🔎 带来源的科学检索** —— 十八个规范化的公共数据库连接器（Zenodo · UniProt · RCSB PDB · Ensembl · ChEMBL · PubChem · arXiv · OpenAlex · STRING · BindingDB · Crossref · Europe PMC · bioRxiv · medRxiv · GEO · ClinVar · PubMed · ClinicalTrials.gov）。检索到的记录自带来源与时间，但不带取回它的 API Key。
- **🧰 不止能跑，还能运维** —— 带版本的 `/api/v1`（keyset 分页、统一错误信封、correlation ID、可续传的 WebSocket 游标）、启动即要求本地凭据、脱敏的 `doctor` / `diagnostics` 支持包，以及默认关闭、一撤销就连同身份一起销毁的遥测。

---

## 📦 当前已交付的能力

当前代码树的能力地图——按平面列出已实现且可达的部分。

| 平面 | 已实现 |
|---|---|
| **控制与编排** | 基于类的原生 `Tool` · 追加式 Action Ledger · 带持久状态机的 plan/review · 会归档原始切片的上下文压缩 · 可中途叫停的并发子代理委派（fanout 48、depth 4）· 子代理无法自行放宽的 Specialist 白名单 · MCP 连接器 · 跨会话记忆 |
| **科学执行** | 持久的 Python **与** R 内核 · cell 执行中途的同步 `host` RPC · 对象级数据血缘 · 版本化 Artifact · 按内核 *generation* 记录的环境溯源（绝不借用守护进程的）· 后台执行 · 618 个 Skill（57 个精选维护 + 561 个固定版本 bioSkills）· 带 ABA 安全看门狗恢复的 FIFO 执行协调器 |
| **数据与检索** | 十八个规范化公共数据库连接器（Zenodo · UniProt · RCSB PDB · Ensembl · ChEMBL · PubChem · arXiv · OpenAlex · STRING · BindingDB · Crossref · Europe PMC · bioRxiv · medRxiv · GEO · ClinVar · PubMed · ClinicalTrials.gov），记录自带来源与时间 · 覆盖其中三个的每日金丝雀 · 以 Agent Plan Key 授权的**豆包搜索 Custom 版**作为联网搜索主选 · 可调整顺序的备用引擎：Tavily、You.com、内置免密钥引擎，以及需手动开启的匿名 Parallel、需 Key 的 SpecStream 和 TinyFish · 使用独立 Key 的 Ollama 联网搜索与抓取 · 托管的 DataPro 专业数据集检索 |
| **实验室** | 自动发现的 OpenMHS 子模块 · 按 MHS/MCP 分组、带实时状态、急停锁存与回执图表的实验室标签页 · 799 台设备的设备市场（315 台硬件设备跑在 fake 后端上，484 个仿真；其中 221 个还可以跑在真实上游模拟器上）· `openai4s lab`（`setup`、`add`、`remove`、`search`、`show`、`list`、`status`、`up`、`down`、`reset`）· 自动维护的 **OpenMHS Lab** 项目 |
| **工作台** | 实时流式 · Action Timeline · 默认只读的 Notebook · 分支 fork/激活/revert · 带明确 Partial/Failed 状态的验证式恢复 · 锁定到所指版本的 `@file` 引用 · 2D 化学/基因组/序列/MSA/LaTeX 渲染器 · Markdown 与 `.ipynb` 导出 |
| **Agentic RL** | 外部 Trainer 驱动真实的 Agent 循环 · 只追加的 Science Trajectory 记录 · 确定性 JSON/JSONL/ATIF（Harbor ATIF-v1.8）导出并带字节哈希 · 逐决策训练样本（含 prompt token ID 与 loss mask）· verifier、cost、准入与预算账本与执行事实分离 |
| **共享与可移植** | 经由你自己运行的 relay 的只读会话共享 · 隔离的可移植 Session 包 · 可选的、接到同一批内核上的 Jupyter KernelSpec 桥 |
| **运维、安全与发布** | `/api/v1` 与启动凭据 · Seatbelt/bubblewrap 沙箱适配器，降级与 fail-closed 状态显式呈现 · 无人值守时默认拒绝的持久审批 · 脱敏诊断 · 可撤销遥测 · 环境即事务 · 跑在真实 Store、内核与 dispatcher 上的 13 workflow/46 case 基准 · 公开前先验证产物的分阶段发布流水线 |

### 实验特性

默认关闭的**语义判断层**（TypeSafe Jev）可以做 Skill 推荐、文献结论核验、
文本特征工程，以及只记录、不改判决的安全 / 任务模式影子。未打开时不生效，
需要自备 TypeSafe key，发送的文本会到托管在美国的服务。
→ [实验性语义判断层](docs/experimental-judgment_zh.md)

---

## 🎬 效果演示

<table>
<tr>
  <td width="50%"><b>Live API 工作流</b>:从 UniProt / RCSB 到 3D 结构和报告<br/><img src="assets/readme-gifs-hd/demo-01-hd.gif" alt="Live API 工作流:从 UniProt / RCSB 到 3D 结构和报告"></td>
  <td width="50%"><b>真实数据分析</b>:人胰岛素 INS 从 UniProt / RCSB 到可复现报告<br/><img src="assets/readme-gifs-hd/demo-05-hd.gif" alt="真实数据分析:人胰岛素 INS 从 UniProt / RCSB 到可复现报告"></td>
</tr>
<tr>
  <td width="50%"><b>可视化 Artifact 编辑</b>:一句话把 confidence 阈值线抬到 75<br/><img src="assets/readme-gifs-hd/demo-02-hd.gif" alt="可视化 Artifact 编辑:一句话把 confidence 阈值线抬到 75"></td>
  <td width="50%"><b>注释驱动图表编辑</b>:圈选区域并重绘图例配色<br/><img src="assets/readme-gifs-hd/demo-06-hd.gif" alt="注释驱动图表编辑:圈选区域并重绘图例配色"></td>
</tr>
<tr>
  <td width="50%"><b>计划模式科研分析</b>:青蒿素与紫杉醇溶解度预测<br/><img src="assets/readme-gifs-hd/demo-03-hd.gif" alt="计划模式科研分析:青蒿素与紫杉醇溶解度预测"></td>
  <td width="50%"><b>蛋白质工程</b>:从序列到突变候选与结构解释<br/><img src="assets/readme-gifs-hd/demo-04-hd.gif" alt="蛋白质工程:从序列到突变候选与结构解释"></td>
</tr>
</table>

---

## ⚡ 快速开始

**当前版本：[1.0.5](https://github.com/PKU-YuanGroup/OpenAI4S/releases/tag/v1.0.5)。** 请按下表选择安装渠道。已有数据时，请先停止守护进程并备份整个数据目录，再安装；要回退，就恢复这份备份。1.0.5 首次启动会把数据库升到 schema 54（1.0.4 和 1.0.3 为 52，1.0.2 为 45），更早的版本会拒绝打开升级后的数据库。详见[升级指南](docs/upgrading_zh.md)。

| 渠道 | 1.0.5 下载 |
| --- | --- |
| macOS Apple Silicon | [DMG](https://github.com/PKU-YuanGroup/OpenAI4S/releases/download/v1.0.5/OpenAI4S-1.0.5-macos-arm64.dmg)（[SHA-256](https://github.com/PKU-YuanGroup/OpenAI4S/releases/download/v1.0.5/OpenAI4S-1.0.5-macos-arm64.dmg.sha256)），ad-hoc 签名，未经公证 |
| Linux x86_64 | [独立 tarball](https://github.com/PKU-YuanGroup/OpenAI4S/releases/download/v1.0.5/OpenAI4S-1.0.5-linux-x86_64.tar.gz) |
| Windows x86_64，需 WSL2 | [完整 ZIP](https://github.com/PKU-YuanGroup/OpenAI4S/releases/download/v1.0.5/OpenAI4S-1.0.5-windows-x86_64.zip) |
| Python，包括 Intel Mac | [PyPI：openai4s 1.0.5](https://pypi.org/project/openai4s/1.0.5/) |
| 容器（linux/amd64） | [GHCR：openai4s](https://github.com/orgs/PKU-YuanGroup/packages/container/package/openai4s)，标签 `1.0.5` |
| 下载验证 | [SHA256SUMS](https://github.com/PKU-YuanGroup/OpenAI4S/releases/download/v1.0.5/SHA256SUMS) · [构建与验证资料](https://github.com/PKU-YuanGroup/OpenAI4S/releases/download/v1.0.5/openai4s-1.0.5-evidence.zip) · [macOS 验证记录](https://github.com/PKU-YuanGroup/OpenAI4S/releases/download/v1.0.5/OpenAI4S-1.0.5-macos-arm64-validation.json) · [Windows 验证记录](https://github.com/PKU-YuanGroup/OpenAI4S/releases/download/v1.0.5/OpenAI4S-1.0.5-windows-x86_64-validation.json) |

从已发布的源码运行（`--recursive` 会一并拉取 OpenMHS 实验室子模块）：

```bash
git clone --recursive --branch v1.0.5 https://github.com/PKU-YuanGroup/OpenAI4S && cd OpenAI4S
./setup.sh     # 一次性:用 uv 创建环境
./start.sh     # 启动 Web UI(http://127.0.0.1:8760/)
```

`setup.sh` 用 **uv** 创建轻量控制面 `.venv`。如需完整的 Python + R 科学计算内核，请先安装 `micromamba`、`mamba` 或 `conda`，然后改用 `./setup.sh --with-kernel-envs`；已有环境可用 `./setup.sh --update-kernel-envs` 同步，且不会删除用户自行安装的包。`start.sh` 从环境中启动守护进程 + Web UI，并打印实际监听的地址。`setup.sh` 会把 `openai4s` 命令链接到 `~/.local/bin`，除非加了 `--no-link`，或那里已有不是它创建的同名文件。这个目录在 `PATH` 上时，任何终端里都能直接运行 `openai4s <命令>`（例如用 `openai4s url` 获取登录链接）；否则在本目录下用 `uv run openai4s <命令>` 运行，或先 `source .venv/bin/activate`。启动无需 API Key —— **在 UI 里设置你的模型**（侧栏 **设置**，或左下角 ⚙ → **模型**）。不启动 UI 跑单个任务:`uv run openai4s run "Compute the mean of [4,8,15,16,23,42] and submit it." -v`。

### macOS

> [!NOTE]
> **1.0.5 提供 ad-hoc 签名的 Apple Silicon DMG。** 它没有 Developer ID 签名，也未经 Apple 公证，所以首次启动会被 macOS 拦下，需要手动放行。Intel Mac，以及更想用虚拟环境的用户，请改用 [PyPI 1.0.5](https://pypi.org/project/openai4s/1.0.5/)。

**Apple Silicon 应用。** 把 [OpenAI4S-1.0.5-macos-arm64.dmg](https://github.com/PKU-YuanGroup/OpenAI4S/releases/download/v1.0.5/OpenAI4S-1.0.5-macos-arm64.dmg) 和它的 [SHA-256 文件](https://github.com/PKU-YuanGroup/OpenAI4S/releases/download/v1.0.5/OpenAI4S-1.0.5-macos-arm64.dmg.sha256)下载到同一目录，然后校验：

```bash
shasum -a 256 -c OpenAI4S-1.0.5-macos-arm64.dmg.sha256   # 必须输出：OpenAI4S-1.0.5-macos-arm64.dmg: OK
```

打开 DMG，把 **OpenAI4S** 拖进「应用程序」，推出磁盘镜像后启动应用。如果首次启动被拦截，到「**系统设置 → 隐私与安全性**」点 **仍要打开**。应用内嵌 Python 3.13 与默认科学栈，会启动本地守护进程并在浏览器里打开工作台。

**PyPI（Apple Silicon 与 Intel）。** 安装到一个单独的虚拟环境中，需要 Python 3.11 或更新版本：

```bash
python3 -m venv ~/.venvs/openai4s && source ~/.venvs/openai4s/bin/activate
python -m pip install --upgrade "openai4s[science]==1.0.5"   # 需要 RDKit 时用 "openai4s[science,chemistry]==1.0.5"
openai4s serve                    # 启动守护进程，并用访问令牌打开工作台
```

数据写在 `~/.openai4s`。如果关掉了标签页，`openai4s url` 会再打印一个登录链接。R 内核需要一个 Conda 家族管理器（`micromamba`、`mamba` 或 `conda`），运行一次 `openai4s setup` 即可构建。

**首次运行 —— 先配模型，再配搜索。** 启动不带任何 Key，所以打开工作台之后：

1. **模型 API** —— **首次设置**向导会一步步引导；之后也可以在 **设置（⚙）→ 模型** 里修改。选协议（**ark 兼容协议** 对应豆包/GLM/Kimi/DeepSeek，或 **OpenAI 兼容协议**、**OpenAI Responses 协议**、**Anthropic 兼容协议**、**Gemini 兼容协议**，以及对应云端或本地模型的 **Ollama**），粘贴 **API Key**，保存并设为当前配置。在向导里点「从端点获取模型」，会列出你的接入点实际提供的模型 id。最省钱：用火山方舟 ¥9.9/月 套餐的 `ark` 协议。
2. **搜索 API** *（可选、推荐）* —— 打开 **设置（⚙）→ 网络**，保持 **允许联网** 打开，把火山方舟 **Agent Plan Key** 粘进主选的**豆包搜索**卡片 → **保存凭证**。当前模型是火山方舟 **Agent Plan** 时可以跳过这一步：OpenAI4S 会把它的 Key 自动设为豆包搜索和 DataPro 专业数据库的默认凭证，之后换用别的模型也无需重新设置。Tavily、You.com 与内置免密钥引擎仍是可调整顺序的备用引擎，匿名 Parallel 以及需 Key 的 SpecStream 和 TinyFish 可以手动开启；豆包专用健康检查不会把备用结果冒充豆包成功。

1.0.5 完整流程（安装 → 模型 → 搜索 → R 内核）见：**[上手指南](docs/startup-guide.md#zh)**。

### Linux 应用（无需任何工具链）

将 [1.0.5 Linux tarball](https://github.com/PKU-YuanGroup/OpenAI4S/releases/download/v1.0.5/OpenAI4S-1.0.5-linux-x86_64.tar.gz) 与 [SHA256SUMS](https://github.com/PKU-YuanGroup/OpenAI4S/releases/download/v1.0.5/SHA256SUMS) 下载到同一目录，校验后解包到任意位置运行。它内嵌自带的 Python 和预装科学栈，形态是一个可任意移动的目录：

```bash
sha256sum --ignore-missing -c SHA256SUMS   # Linux tarball 必须显示 OK
tar -xzf OpenAI4S-1.0.5-linux-x86_64.tar.gz
cd OpenAI4S-1.0.5-linux-x86_64
./OpenAI4S          # 启动守护进程并打开 http://127.0.0.1:8760/
./install.sh        # 可选：把 `openai4s` 挂到 PATH，并注册应用菜单项
```

`install.sh` 是单用户级的、不需要 root——它只往 `$HOME` 里写；`./uninstall.sh` 会撤销这些改动，而 `~/.openai4s` 里的数据原样保留。建议装上 `bubblewrap`（`apt install bubblewrap`）让 cell 在沙箱里跑；没有它，默认的 `OPENAI4S_KERNEL_SANDBOX=auto` 会明确报告内核处于降级、未隔离状态。目前只发布 `x86_64`——arm64 Linux 请使用虚拟环境和上面固定版本的 PyPI 安装命令。

### Windows（经由 WSL2）

下载[完整的 1.0.5 Windows ZIP](https://github.com/PKU-YuanGroup/OpenAI4S/releases/download/v1.0.5/OpenAI4S-1.0.5-windows-x86_64.zip) 与 [SHA256SUMS](https://github.com/PKU-YuanGroup/OpenAI4S/releases/download/v1.0.5/SHA256SUMS)，按 [Windows/WSL2 指南](docs/windows-wsl.md#中文)校验 ZIP 后，完整解压并双击 `OpenAI4S.cmd`，无需合并分卷。首次运行会检查 WSL2 与可工作的 bubblewrap 0.8.0+ 沙箱，校验并安装随包 Linux payload，创建 `~/.local/bin/openai4s`，在 WSL 中启动守护进程，再用 Windows 浏览器打开带本地登录引导的安全 URL。应用本体不下载、不 `pip`、不装工具链；支持基线是 Ubuntu 24.04，启动器可配置国内 PyPI/Conda 镜像以及 WSL 可访问的代理。

**Windows 验证范围：**在批准发布之前，发布它的那次 workflow 产出的 1.0.5 x86_64 ZIP 通过了 [Windows 宿主验收](docs/release-validation.md#windows-host-acceptance-before-approval)：经随包启动器安装并启动、在 Windows 浏览器中通过认证打开工作台、离线 Python 样例、WSL 内重启后与停止再启动后的数据读回，以及 status/stop。包内不含 R，R 不在这次验收之内。验收记录附在 release 上，即 [OpenAI4S-1.0.5-windows-x86_64-validation.json](https://github.com/PKU-YuanGroup/OpenAI4S/releases/download/v1.0.5/OpenAI4S-1.0.5-windows-x86_64-validation.json)。验收在 Windows Server 2025 Datacenter（build 26100）、WSL 3.0.5 与 Ubuntu 24.04.5 上进行，对象是[发布运行 52476658669](https://github.com/PKU-YuanGroup/OpenAI4S/actions/runs/52476658669) 产出的 ZIP，bubblewrap 隔离强制启用，未使用模型凭据。1.0.4 和 1.0.3 的 ZIP 在 Windows Server 2025 Datacenter（build 26100）、WSL 3.0.5 与 Ubuntu 24.04.5 上通过了同一验收，对象分别是[发布运行 49301479964](https://github.com/PKU-YuanGroup/OpenAI4S/actions/runs/49301479964) 和[发布运行 47628549137](https://github.com/PKU-YuanGroup/OpenAI4S/actions/runs/47628549137) 产出的 ZIP。1.0.2 的 x86_64 ZIP 在发布后于 Windows Server 2025 + Ubuntu 24.04 WSL2 上通过了运行验收：随包启动器、在 Windows Chromium 浏览器中通过认证打开工作台、九项科学与运行时检查（包括绘图、不可变 Artifact 与重启后回读）、status/stop，以及强制启用的 bubblewrap 隔离。这次验收没有使用模型凭据，启动器也仍未签名。Windows on ARM 与完整的 Windows 10/11 主机矩阵未经测试。1.0.0 的 ZIP 通过过同一验收。1.0.1 的启动器与之相同，其 ZIP 通过了发布 workflow 的 `verify_windows_zip.py`，但没有做这次 Windows 主机验收。

`v0.3.0` 是第一个发布这个安装包的版本，它的验收证据只覆盖 x86_64 上的 WSL2 和测试所用的 Ubuntu 24.04 发行版。[WSL2 一致性审计](docs/windows-wsl-parity-audit_zh.md)的最后一节（「修复验收记录 — 2026-09-07」）列出以下尚未验证的范围：

- 与 macOS 并排运行的一致性对比。对比中的 macOS 一侧来自源码阅读，并未实际运行。
- Windows on ARM、其他发行版，以及测试所用之外的 WSL 网络模式。
- 真实的供应商登录与推理。科学家流程是在 `OPENAI4S_NOTEBOOK_REPL=1` 下运行的，没有调用真实模型。
- Conda 环境准备，因此 Windows 上的 R 和其他命名环境都未经验证。R 只是作为测试前提装进了测试发行版。
- 全部领域配方。
- Windows 整机重启。只测试了重启 WSL 发行版，重启后能重新打开已保存的结果和已存的凭据。
- 冷启动性能。未经修改的完整浏览器 smoke 未通过：它超过了 20 秒的排队准入等待。并发负载下还出现过 WSL 服务连接超时。

**原生 Windows 不受支持，而且程序会直接拒绝在那里启动内核**，不是「先警告再照跑」——内核要拉起 POSIX 子进程，R 通道靠 shell 重定向走文件描述符 3 和 4，沙箱也没有 Windows 后端。WSL2 报告自己是 Linux，所以这个包跑的就是其他平台跑的同一个构建。如果你还没有 WSL2，启动器会停下来并给出那条确切的命令（管理员 PowerShell 里的 `wsl --install`）。详见：**[平台支持矩阵](docs/platforms.md)**。

### 🔬 OpenMHS 实验室：799 台设备

```bash
git clone --recursive https://github.com/PKU-YuanGroup/OpenAI4S.git && cd OpenAI4S
./setup.sh && source .venv/bin/activate
openai4s lab add labs/tiagocoutinho__julabo   # 任意设备 id，见 https://mhs.openai4s.org/market/
openai4s serve                               # 实验室 → 设备市场 → 安装
```

`third_party/OpenMHS` 子模块会被自动发现（无需 `PYTHONPATH`），固定在提交 `dcf2719f6cb3e241a5a5012a2749b900a8abd4ab`。PyPI 与桌面安装包不内置 OpenMHS：需在装有 Git、能访问 GitHub 的环境里运行一次 `openai4s lab setup`，把同一个提交下载到 `~/.openai4s/openmhs`。市场有 799 台设备：315 台硬件设备跑在 fake 后端上，484 个是仿真。其中 221 个仿真还可以在容器里跑它们真实的上游模拟器（先 `python3 -m mhs sim build <id>`，再 `openai4s lab add <id> --backend sim`）。在 fake 后端或模拟器上通过检查都不是硬件资质认证；驱动真实硬件仍需操作员明确决定。详见 [OpenMHS 指南](docs/openmhs_zh.md)。

### 🐳 Docker 与 Kubernetes

[公开 GHCR 包](https://github.com/orgs/PKU-YuanGroup/packages/container/package/openai4s)无需登录即可拉取。安装本版请固定 `1.0.5`；`latest` 会随后续版本移动。镜像为 **linux/amd64**，ARM 主机需要 amd64 模拟支持。

```bash
docker pull --platform linux/amd64 ghcr.io/pku-yuangroup/openai4s:1.0.5
docker run -d --name openai4s --platform linux/amd64 \
  -p 127.0.0.1:8760:8760 \
  -v openai4s-data:/data \
  -e OPENAI4S_SECRET_LLM_LLM_API_KEY="$OPENAI4S_LLM_API_KEY" \
  ghcr.io/pku-yuangroup/openai4s:1.0.5
docker exec openai4s openai4s url   # 登录链接：只能用一次，三分钟内有效
```

镜像包含 Debian-slim 上的 CPython、wheel 与 `science` extra，以非特权用户运行，只有一个挂在 `/data` 的卷。命令把当前 shell 的 `OPENAI4S_LLM_API_KEY` 传给容器的 `OPENAI4S_SECRET_LLM_LLM_API_KEY`；供应商和模型配置见[容器指南](docs/docker.md#zh)。凭据从环境读取。需要从检出的源码构建时，使用 `docker compose up -d --build`。使用 Kubernetes 时，先把 `deploy/kubernetes.yaml` 中的 `image: openai4s:local` 改为 `image: ghcr.io/pku-yuangroup/openai4s:1.0.5`，再部署到 amd64 节点；Secret、持久卷和访问 URL 也见指南。镜像既不含 OpenMHS 也不含 Git；要在容器里使用实验室，请挂载一份 OpenMHS 检出，并把 `OPENAI4S_OPENMHS` 指向它。

发布版镜像通过 `container_smoke.sh` 后才会上传。在容器内绑定 `0.0.0.0` 会强制要求访问令牌，并关闭防 DNS 重绑定的 `Host` 白名单，因此请把对外发布的端口限制在 loopback。非特权容器无法给 bubblewrap 提供所需命名空间，内核沙箱会可见地降级，由容器充当边界；具体限制见**[容器指南](docs/docker.md#zh)**。

### 🧩 把 Skills 带去任何地方（`npx`）

内置的 618 个 Skill 是配方——文字、代码，以及跑通它们所需的操作知识——其中没有任何东西是 OpenAI4S 专属的。npm 上最新的发布版 **`@pku-yuangroup/openai4s-skills@0.3.0`** 包含 **604 个 Skill：43 个精选 + 561 个固定版本 bioSkills**。以下命令固定安装该发布版本：

```bash
npx @pku-yuangroup/openai4s-skills@0.3.0 install --all                  # v0.3.0：43 个精选 Skill
npx @pku-yuangroup/openai4s-skills@0.3.0 install --collection bioskills # v0.3.0：561 个固定版生信配方
npx @pku-yuangroup/openai4s-skills@0.3.0 install alphafold2 boltz --target claude
npx @pku-yuangroup/openai4s-skills@0.3.0 list
npx @pku-yuangroup/openai4s-skills@0.3.0 uninstall --all
```

`npx @pku-yuangroup/openai4s-skills <command>` 使用 npm 上的最新发布版。若要使用当前仓库目录（618 个 Skill：57 个精选 + 561 个 bioSkills），可直接从 GitHub 运行；这种写法跟随默认分支：

```bash
npx github:PKU-YuanGroup/OpenAI4S install --all                  # 57 个精选 Skill
npx github:PKU-YuanGroup/OpenAI4S install --collection bioskills # 561 个固定版生信配方
```

两种来源使用相同的目标目录与覆盖规则。`--target claude` 写入 `~/.claude/skills`，`--target openai4s` 写入 `<data_dir>/user-skills`，`--dir <path>` 则写入你指定的任意位置；在往目标写任何东西之前，解析出的绝对路径都会先打印出来，而 `--dry-run` 到此为止、不再写入。每个已安装文件的 SHA-256 都会记进 Skills 旁边的清单，因此重装会拒绝覆盖你改过的、或不是它自己装的 Skill，卸载也只删它自己写下的文件。[`skills/`](skills/) 下每个精选 Skill 页面和集合根目录页面都带一节**安装**，命令里已经填好它自己的名字，所以你跳到哪一页，就可以在哪一页直接装。

如果你本来就在用本检出源码运行 OpenAI4S，那 618 个你已经全有了——同名时自带 Skill 优先于数据目录里的那个。这条命令是为反方向准备的。

---

## 📚 文档

中英双语的标准公开文档发布在 **[openai4s.org/docs](https://openai4s.org/docs/)**。文档源码与 issue 追踪位于 [Nobody-Zhang/openai4s-docs](https://github.com/Nobody-Zhang/openai4s-docs)；下表链接指向与源码仓库同步保留的代码就近文档。

| 文档 | 内容 |
|---|---|
| [**上手指南**](docs/startup-guide.md#zh) | macOS 1.0.5 全流程：ad-hoc 签名的 Apple Silicon DMG，或在 Apple Silicon 与 Intel 上通过 PyPI 安装，再配置模型与豆包搜索 |
| [**升级**](docs/upgrading_zh.md) | 新的在前。1.0.5（schema 52 → 54）：先备份；可能需要你修改脚本的四处变化，以及要在有分支的会话里核对的权限规则。1.0.4（schema 52，无迁移）：先备份；为什么回退仍要用那份副本，以及有哪些变化，例如联网请求、命令批准、沙箱和 API 客户端。1.0.3（schema 45 → 52）：先备份；需要 Python 3.11 或更新版本，以及升级成功后现在会保留的那份升级前数据库副本。1.0.2（schema 43 → 45）：先备份；单元所运行的脚本，以及消息的提交回执。1.0.1（schema 36 → 43）：先备份；智能体强化学习运行时新增的 `rl_*` 表。1.0.0（schema 35 → 36）：先备份；数据集校验回执，以及需主动启用的实验室。0.3.1（schema 32 → 35）：首次启动前先停守护进程并复制数据目录，因为不支持退回。从 0.2.x 升级：在 schema 27 → 32 迁移之前备份数据库、为什么不支持退回 0.2.x，以及现在总是必需的访问令牌 |
| [**OpenMHS 实验室**](docs/openmhs_zh.md) | 模拟实验室：安装配置、设备市场、MHS 与 MCP 两种接入面、实验室文件与操作员动作 |
| [**架构**](docs/architecture.md) | 混合动作路由、Action Ledger、`host` RPC 与惰性内核 |
| [**RL runtime**](openai4s/rl/README_zh.md) | 把 OpenAI4S 作为 agentic RL 环境：rollout 生命周期、JSONL Trainer 传输、轨迹导出与训练数据投影 |
| [**后端扩展指南**](docs/backend-extension-guide.md) | 新 Tool、Host service、repository 与 session 行为应归属的位置 |
| [**模型后端 bring-up**](docs/model-backend-bringup_zh.md) | 本地/远程 GPU 选择、checkpoint staging、真实推理 canary 准入与 connector 可移植性 |
| [**Skills**](docs/skills.md) | 57 个精选 Skill + 561 个固定版本 bioSkills + 如何自撰 |
| [**Skill 开发记录**](docs/skill-development_zh.md) | 我们开发的实证分析 Skill、方法选择、实现与验证记录 |
| [**研究实验**](experiments/README_zh.md) | 独立保存数据与结果，使用面板预处理 Skill 复现范围明确的 DiD 官方示例 |
| [**远程计算**](docs/compute.md) | BYOC GPU 作业、`host.fold`、自动预置 |
| [**科学连接器**](docs/science-connectors.md) | 十八个公共数据库、各自的过滤条件与检索溯源 |
| [**Web 应用**](docs/webapp.md) | UI 功能、Action Timeline、只读 Notebook、Artifact 与实现状态 |
| [**Web 共享**](docs/webshare.md) | 只读会话共享、信任模型，以及如何运行自己的 relay |
| [**Jupyter 适配器**](docs/jupyter.md) | 可选的独立 Python/R KernelSpec、安装命令与兼容边界 |
| [**配置**](docs/configuration.md) | 模型供应商、环境变量、conda 环境、CLI |
| [**Docker / Kubernetes**](docs/docker.md) | 镜像、`compose.yaml`、集群清单，以及通配绑定究竟改变了什么 |
| [**平台支持**](docs/platforms.md) | 各操作系统的支持等级，以及原生 Windows 为何拒绝启动内核 |
| [**Windows / WSL2**](docs/windows-wsl.md) | Ubuntu 24.04 安装、沙箱自检、生命周期命令、国内镜像与 localhost 代理说明 |
| [**安全**](docs/security.md) | 纵深防御安全层与远程访问说明 |
| [**实验性语义判断层**](docs/experimental-judgment_zh.md) | 默认关闭的 TypeSafe Jev 层：如何开关、每项能力会发送什么、kill switch、doctor / 审计状态 |

---

## 🗺️ 路线图

### 已交付

- [x] 交付下一代工作台地基：分支激活与追加式 Revert/Undo 投影、带明确 Partial/Failed
  状态的验证式恢复、依赖级过期传播、持久化委派、隔离的可移植 Session 包、检查点化的
  plan/review/memory 状态，以及专用的 2D 化学/基因组/序列/MSA/LaTeX 渲染器。内存中的
  任意命名空间对象有意不做序列化；除非有安全配方能重建并验证它们，否则恢复始终是
  Partial，而且只有带可证明检查点映射的记录才提供 Fork，更早的历史会返回 409。
- [x] 经由你自己运行的出站 relay 实现只读会话共享：守护进程从不监听公网端口，残留密钥
  会让发布 fail closed。
- [x] 端到端科研工作流的**可执行**基准 —— 13 workflow / 46 case 跑在真实的 Store、内核
  管理器、host dispatcher 与计算管理器上；声明为 `failure` / `permission_denied` /
  `recovered` / `provenance` 的用例，一旦运行*成功*即判定失败。对外发布可横向比较的
  公开成绩仍在后面。
- [x] 环境即事务（`openai4s env plan|apply|rollback`）：generation 全新构建、验证通过后
  才被原子地指向，因此 Artifact 的溯源可以指名一个不可变的环境。
- [x] 模拟仪器实验室（`v1.0.0`）：OpenMHS 子模块、实验室标签页，以及 799 台设备的
  市场（315 台硬件设备跑在 fake 后端上，484 个仿真）。其中 221 个仿真还可以在容器里
  跑它们真实的上游模拟器，并受端点强制的限值、急停与哈希链回执约束。模拟器上的通过
  不是硬件资质认证。
- [x] DuckDuckGo 之外的免密钥 `web_search`：You.com 免费档与需手动开启的匿名 Parallel
  Search，与内置引擎一起作为可调整顺序的备用引擎。

### 下一步

- [ ] **经过公证的 macOS 镜像与 arm64 安装包。** Linux 安装包自 `v0.2.0` 起发布，Windows/WSL2 安装包自 `v0.3.0` 起发布。1.0.5 的 Apple Silicon DMG 是 ad-hoc 签名、未经公证的镜像，Linux 与 Windows 也只发布 `x86_64`。有了 Developer ID 签名并经过公证的 `.dmg`，再加上 arm64 Linux 与 Windows on ARM 安装包，每个受支持的平台才都能免工具链安装。
- [ ] **NVIDIA 科学计算套件** —— 在现有 NVIDIA NIM 集成之外，把 **BioNeMo**（生物分子基础模型）与 **Parabricks**（GPU 加速的基因组学流水线）作为一等公民接入 Skill 与 BYOC 后端。
- [ ] 本地 GPU 模型服务,让结构/设计类 Skill 无需远程计算即可运行。
- [ ] SSH、NVIDIA NIM 与 Modal 之外的更多 BYOC 提供方(SLURM),以及在真实服务上跑通 Modal 提供方。
- [ ] 在可用平台上加强 bubblewrap 之外的 Linux 隔离（例如 seccomp），并扩展打包后沙箱冒烟验证。

---

## 💡 如何贡献

OpenAI4S 是一个让 **Code-as-Action** 范式保持开源的社区项目。

提 PR 前请先阅读 [`.github/CONTRIBUTING.md`](.github/CONTRIBUTING.md) —— 它定义了分支命名、PR 检查清单([`.github/pull_request_template.md`](.github/pull_request_template.md))、评审与发布政策,以及离线测试政策。贡献者无需写权限即可 fork 仓库并提交 PR。由 Nobody-Zhang 评审并决定合并，不自动请求其他评审人。

### 开发环境配置

需要 **Python ≥ 3.11** 与 [**uv**](https://docs.astral.sh/uv/)。

```bash
git clone https://github.com/PKU-YuanGroup/OpenAI4S && cd OpenAI4S
./setup.sh                          # uv sync --locked --extra science + pre-commit hook
./setup.sh --with-kernel-envs       # 可选：完整 Python + R 内核环境
uv run pytest                       # 离线测试套件(LLM 被 mock)
uv run pre-commit run --all-files   # 全量格式化 + lint
```

代码风格由 **pre-commit** 强制执行 —— `black`、`isort`(`--profile black`)、`ruff`(版本锁定在 [`.pre-commit-config.yaml`](.pre-commit-config.yaml))。运行时依赖:核心**零依赖**(纯标准库);可选 `science` extra 锁定 `numpy>=1.24 · pandas>=2.0 · matplotlib>=3.7`。

### 欢迎的贡献

- **新 Skill** —— 在 `skills/` 下放一个 `SKILL.md`(+ 可选 `kernel.py`)—— 代码配方,而非 schema。
- **新供应商** —— 在 [`openai4s/llm/providers/`](openai4s/llm/providers/) 添加 wire adapter 并更新 provider definition/registry，或添加 BYOC 计算提供方。
- **引擎与 UI** —— 核心是纯标准库、可读性强；工作台是 [`frontend/`](frontend/) 下的 Preact + TypeScript，构建产物提交在 `openai4s/server/webui/dist/`。

请保持核心零依赖,把可选科学库导入包在 `try/except ImportError` 里,并在提 PR 前确保 `uv run pytest` 与 `uv run pre-commit run --all-files` 通过。

---

## 👍 致谢与相关工作

- **Claude Science**(Anthropic)—— 作为闭源参考架构,OpenAI4S 以开源方式独立复现了它的 Code-as-Action 设计、持久内核、宿主 RPC 协议与安全层。
- **CodeAct** —— *「Executable Code Actions Elicit Better LLM Agents」* —— 以代码作为统一动作接口。
- **ReAct** —— *「Synergizing Reasoning and Acting in Language Models」* —— 本项目刻意背离的 `tool_use` 基线。
- 各科学 Skill 站在 **ColabFold / AlphaFold、ESM、OpenFold、Boltz、Chai、ProteinMPNN、DiffDock、Evo2、Borzoi、scGPT、scVI-tools** 以及开放数据服务(NCBI、UniProt、RCSB PDB、EBI、OpenAlex、Crossref)之上。

---

## 🔒 许可证

以 **MIT License** 发布 —— 见 [`LICENSE`](LICENSE)。

---

## ✏️ 引用

```bibtex
@misc{zhang2026openai4scodeactionscience,
      title={OpenAI4S: Code as Action, Science as Sessions},
      author={Gongbo Zhang and Hao Li and Yu Wang and Mujie Lin and Liuzhenghao Lv and Yicheng Mao and Yimi Wang and Jun Zhu and Minhan Tang and Zhengxiang Jiang and Yusong Wang and Jiayu Yao and Kunpeng Ning and Dawei Pang and Yonghong Tian and OpenAI4S Community and Yuyang Liu and Li Yuan},
      year={2026},
      eprint={2609.15096},
      archivePrefix={arXiv},
      primaryClass={cs.AI},
      url={https://arxiv.org/abs/2609.15096},
}
```

---

## 🤝 社区贡献者

<!-- CONTRIBUTORS:START -->
<a href="https://github.com/Nobody-Zhang" title="Nobody-Zhang"><img src=".github/contributors/Nobody-Zhang.png" width="64" height="64" alt="Nobody-Zhang" /></a>
<a href="https://github.com/Linmj-Judy" title="Linmj-Judy"><img src=".github/contributors/Linmj-Judy.png" width="64" height="64" alt="Linmj-Judy" /></a>
<a href="https://github.com/wangyu-sd" title="wangyu-sd"><img src=".github/contributors/wangyu-sd.png" width="64" height="64" alt="wangyu-sd" /></a>
<a href="https://github.com/dvd233" title="dvd233"><img src=".github/contributors/dvd233.png" width="64" height="64" alt="dvd233" /></a>
<a href="https://github.com/HowardLi1984" title="HowardLi1984"><img src=".github/contributors/HowardLi1984.png" width="64" height="64" alt="HowardLi1984" /></a>
<a href="https://github.com/cursoragent" title="cursoragent"><img src=".github/contributors/cursoragent.png" width="64" height="64" alt="cursoragent" /></a>
<a href="https://github.com/YuyangSunshine" title="YuyangSunshine"><img src=".github/contributors/YuyangSunshine.png" width="64" height="64" alt="YuyangSunshine" /></a>
<a href="https://github.com/difficulttopickaname" title="difficulttopickaname"><img src=".github/contributors/difficulttopickaname.png" width="64" height="64" alt="difficulttopickaname" /></a>
<a href="https://github.com/Grace-xyx" title="Grace-xyx"><img src=".github/contributors/Grace-xyx.png" width="64" height="64" alt="Grace-xyx" /></a>
<a href="https://github.com/Weifeng2Wu" title="Weifeng2Wu"><img src=".github/contributors/Weifeng2Wu.png" width="64" height="64" alt="Weifeng2Wu" /></a>
<a href="https://github.com/georgeatparallel" title="georgeatparallel"><img src=".github/contributors/georgeatparallel.png" width="64" height="64" alt="georgeatparallel" /></a>
<a href="https://github.com/Lyu6PosHao" title="Lyu6PosHao"><img src=".github/contributors/Lyu6PosHao.png" width="64" height="64" alt="Lyu6PosHao" /></a>
<a href="https://github.com/JunkaiWang-TheoPhy" title="JunkaiWang-TheoPhy"><img src=".github/contributors/JunkaiWang-TheoPhy.png" width="64" height="64" alt="JunkaiWang-TheoPhy" /></a>
<a href="https://github.com/CyrusAuyeung" title="CyrusAuyeung"><img src=".github/contributors/CyrusAuyeung.png" width="64" height="64" alt="CyrusAuyeung" /></a>
<a href="https://github.com/Devin-jun" title="Devin-jun"><img src=".github/contributors/Devin-jun.png" width="64" height="64" alt="Devin-jun" /></a>
<a href="https://github.com/WenyuLiang" title="WenyuLiang"><img src=".github/contributors/WenyuLiang.png" width="64" height="64" alt="WenyuLiang" /></a>
<a href="https://github.com/muzimu217" title="muzimu217"><img src=".github/contributors/muzimu217.png" width="64" height="64" alt="muzimu217" /></a>
<a href="https://github.com/ClarenceYC" title="ClarenceYC"><img src=".github/contributors/ClarenceYC.png" width="64" height="64" alt="ClarenceYC" /></a>
<a href="https://github.com/brainsparker" title="brainsparker"><img src=".github/contributors/brainsparker.png" width="64" height="64" alt="brainsparker" /></a>
<a href="https://github.com/ChampionZhong" title="ChampionZhong"><img src=".github/contributors/ChampionZhong.png" width="64" height="64" alt="ChampionZhong" /></a>
<a href="https://github.com/yusowa0716" title="yusowa0716"><img src=".github/contributors/yusowa0716.png" width="64" height="64" alt="yusowa0716" /></a>
<a href="https://github.com/riiiiiiin" title="riiiiiiin"><img src=".github/contributors/riiiiiiin.png" width="64" height="64" alt="riiiiiiin" /></a>
<a href="https://github.com/jiangzx25" title="jiangzx25"><img src=".github/contributors/jiangzx25.png" width="64" height="64" alt="jiangzx25" /></a>
<a href="https://github.com/stau-7001" title="stau-7001"><img src=".github/contributors/stau-7001.png" width="64" height="64" alt="stau-7001" /></a>
<a href="https://github.com/EQSTLab" title="EQSTLab"><img src=".github/contributors/EQSTLab.png" width="64" height="64" alt="EQSTLab" /></a>
<a href="https://github.com/Pandasama2025" title="Pandasama2025"><img src=".github/contributors/Pandasama2025.png" width="64" height="64" alt="Pandasama2025" /></a>
<a href="https://github.com/Specstreamai" title="Specstreamai"><img src=".github/contributors/Specstreamai.png" width="64" height="64" alt="Specstreamai" /></a>
<!-- CONTRIBUTORS:END -->

<sub>由 <code>scripts/update_contributors.py</code> 每日根据 GitHub <a href="https://github.com/PKU-YuanGroup/OpenAI4S/graphs/contributors">贡献者图谱</a>与维护中的公开署名名单自动生成。</sub>

---

<div align="center">
<sub><b>OpenAI4S</b> · 代码即行动,内核即环境。 · <a href="README.md">English</a> · 友情链接 https://linux.do </sub>
</div>
