# frontend/src/features/onboarding

[English](README.md)

M-01 首次运行向导内核。四个必需决策步骤、skip，以及 B-04 `capability_receipt` badge 行。`GET /onboarding` 脱敏且零出站；只有 Test 会探测供应商。

## 文件

| 文件 | 职责 |
| --- | --- |
| [`api.test.ts`](api.test.ts) | 现有配置档激活先于引导状态刷新的回归覆盖；端点模型获取返回端点确实提供的协议默认模型（否则取第一个 id），失败时以抛出的 `ApiError` 呈现。 |
| [`api.ts`](api.ts) | `GET /onboarding`、`POST /onboarding/complete`、配置档保存/更新/激活/probe。 G-30：`saveResearchProfile`（`PUT /onboarding/profile`）保存回答，并以服务器返回的副本更新 `researchProfile` 信号。 |
| [`badges.test.ts`](badges.test.ts) | 三态 badge 行，以及 `CapabilityBadges` 据此渲染的标签；unknown 原因原样保留。 |
| [`badges.ts`](badges.ts) | `capability_receipt` → `true` / `false` / `unknown` 行 + stale。 每行是界面语言的一句话（「支持工具调用 ✓」「不支持工具调用 ✗」「工具调用：未确定」）；`unknown` 永远不会写成不支持。 |
| [`boot.ts`](boot.ts) | `bootOnboarding()` 只在首次设置未完成且当前用户可以保存它（`can_configure`；团队成员永远不会看到向导）、读不到其状态，或本标签页的向导留下了一个状态仍能证实的续接标记时，才加载并挂载向导（`#onboarding-root`，见 `startOnboarding`、`wizardWanted`，NV-04）。 G-30：同一次状态读取会填入 `researchProfile`，用于给起始提示和示例排序。 |
| [`boot.test.ts`](boot.test.ts) | 首次设置已完成时不加载向导代码块；未完成、状态读取失败，或本标签页保存配置后刷新（无论是否已激活）时才加载。已完成/已跳过、配置档不在列表中、或守护进程没有 `completed_explicitly` 时清除标记且不打开。 |
| [`copy.ts`](copy.ts) | 车道本地 zh/en 文案（`ot`）。不改生成的 i18n。`copyLookup(table)` 是 `ot` 与 `judgmentT` 共用的查表函数。 |
| [`copy.test.ts`](copy.test.ts) | `copyLookup`：先查当前语言，再查英文，最后返回 key；已加载的词典优先；按位置填充占位符。`ot` 与 `judgmentT` 都基于它。 |
| [`index.ts`](index.ts) | 对外 re-export。 |
| [`machine.test.ts`](machine.test.ts) | skip / 步骤条跳转 / 带 request id 的错误；Test 前 providerRequests=0，获取模型列表会计入请求数但不算作 Test 决定；模型身份变化时清除回执和测试决定；为其他配置档测得的 probe 结果会被丢弃。NV-04：续接标记只含 `{step, profile_id}`，其他形状一律丢弃，存储被拒绝时不做任何事；`resolveResume` 仅在已保存配置档是当前激活项时回到测试连接，未激活时回到选择模型步骤，其余情况清除标记；`resume` 从零请求计数的全新向导开始。 |
| [`machine.ts`](machine.ts) | 四步 reducer。模型身份改变时清除旧能力回执和测试决定；仅展示字段变化时保留。`testResult` 带上它实际测的配置档，若不是当前所选路径则忽略。凭据不进入向导状态。NV-04：同一标签页的续接标记（sessionStorage，只存 `{step, profile_id}`）与 `resolveResume`，后者用已认证的配置档列表和 `completed_explicitly` 核对标记。 |
| [`mount.ts`](mount.ts) | `mountOnboarding()`：把 `WizardHost` 渲染到 `#onboarding-root`。它是唯一导入向导 UI 的模块，构建时因此被拆出首屏包。 |
| [`profile.ts`](profile.ts) | G-30：「关于你的研究」的词表（研究领域、常用数据、回答语言）及其中英文说法（`profileT`），`startOnboarding` 从 `GET /onboarding` 填入的 `researchProfile` 信号，以及 `rankByProfile`：把适合研究者领域、其次适合其数据的内容排在前面（稳定排序；没有回答时顺序不变）。不引入向导和 API 模块，因为空会话会引用它。 |
| [`presets.ts`](presets.ts) | 向导云端表单的服务商预设：`readProviderPresets` 读取 `GET /onboarding` 的 `provider_presets`（注册表里每个协议自己的地址和默认模型），`presetLabel` 给出服务商名称，`keyPage` 只在 `docs/startup-guide.md` 写明了的地方给出获取 Key 的页面。界面不自造任何 URL。 |
| [`profile.test.ts`](profile.test.ts) | G-30：只保留词表内的回答；先按领域、再按数据排序且保持原有顺序；空会话的起始提示按回答排序；启动时读取的状态会填入信号；向导的三个问题都从「不填」开始，在创建项目之前保存（没动过就不保存），保存被拒时会说明且不创建项目。 |
| [`provision.ts`](provision.ts) | G-16：页面眼中的托管环境构建任务。`sanitizeProvisionStatus` 清洗 `GET /environments/provision`；一个 `provisionStatus` signal 加一个轮询器（构建进行中且有组件在看时每 2 秒一次）供所有显示它的地方共用；`startProvision` 发起请求，遇到已在进行的构建（`409 provision_running`）就沿用它；`provisionHeadline` / `provisionResultLines` 用界面语言描述状态。 |
| [`provision.test.ts`](provision.test.ts) | 清洗、措辞、开始构建（以及沿用已在进行的构建）、轮询到构建结束并通知观察者，以及读取失败时保留上次的状态。 |
| [`status.ts`](status.ts) | 清洗 GET 载荷；丢掉凭据形状的键。`completed_explicitly` 为布尔值；守护进程早于该字段时为 `null`。 G-30：`research_profile` 按词表清洗。 |
| [`wizard-integration.test.ts`](wizard-integration.test.ts) | 现有配置档的 Continue 会等待激活完成，并刷新已编辑配置的模型身份后再进入下一步。就绪状态原位刷新保留步骤/路径/回执/providerRequests，双击产生的两次本地读取只有最新响应会写入四个状态字段。NV-04：新用户保存后刷新，回到测试连接，配置档只出现一次，点击前没有任何 probe；未激活的配置档在选择模型步骤中供用户确认；继续前进保留标记，跳过或完成时清除；已配置的安装、已完成的设置、丢失的配置档、旧守护进程和被禁用的存储都沿用原流程。 |
| [`wizard-autotest.test.ts`](wizard-autotest.test.ts) | G-28：由环境变量配置的模型会以不含 Key 的配置档保存、激活并自动测试，连接成功后向导直接进入环境步骤；当前激活的已保存配置档直接测试，不保存也不激活；测试失败或请求出错时停在测试步骤并给出原因，不打对勾、不显示「连接成功」（沿用的旧回执的 `reachable` 会被清掉）；没有配置模型时不发任何请求；探测等待期间点「暂时跳过」，之后到达的结果不会推动向导。`autoTestPath` 只挑第 1 步本来就会选中、并且有凭据可用的模型。 |
| [`wizard-cloud-form.test.ts`](wizard-cloud-form.test.ts) | FR-2：没有任何模型时向导直接进入云端表单；API Key 排在模型之前；服务商按名称列出，带注册表里的地址和文档写明的获取 Key 页面（文档没写的只给文字、不给链接）；“请输入名称”出现在名称字段下方；模态框里有语言切换，且不再有第二份步骤清单。 |
| [`wizard-project.test.ts`](wizard-project.test.ts) | G-31：项目步骤把可选的描述和项目指令折叠起来（`<details>` 默认收起，并说明描述不属于指令），创建项目时提交去掉首尾空白的值；只填名称也能创建。 |
| [`wizard-save.test.ts`](wizard-save.test.ts) | 保存新配置档或激活已有配置档后，重新读取输入框旁的模型列表。已保存过的路径再点「继续」会更新那个配置档（key 输入框为空时保留原 key）；已有完全相同的配置档时直接复用；期间被删除的则重新保存。模型留空点「继续」时，保存端点确实提供的协议默认模型；获取失败或期间端点被改过时都不保存；获取进行中「继续」保持禁用，期间改过的名称会被保存。环境变量配置的模型会被列出（仅当没有对应的已保存配置档时），点「继续」时保存为不含 Key 的配置档并激活；没选别的模型时，「测试连接」测的就是它。 |
| [`wizard-skip.test.ts`](wizard-skip.test.ts) | Test 或就绪状态刷新还在等待时 Skip 仍然可用，并且能在 probe 返回前完成跳过；Skip 或 Continue 之后才到达的 probe 结果会被丢弃；用户等待期间 probe 失败，仍然会报告出来。旧模型迟到的结果/错误不能覆盖新选模型的测试（属刻画性测试：离开 test 步骤的各出口本就已作废该 probe）。Test 只探测所选路径，绝不以当前激活的配置档顶替：未保存的选择会提示先选配置档；完全没有路径时，先选中激活配置档再探测。已保存的 local 模型一旦改了模型名就重新变回未保存，Test 不会拿旧模型的结果挂在新名字下。 步骤条标出已完成的步骤，点击即转到对应步骤。 |
| [`wizard-steps.test.ts`](wizard-steps.test.ts) | M-5：第 1 步默认选中当前在用的模型或唯一一个已配置的模型；副标题只在第 1 步出现一次；从第 2 步起有「上一步」，点击回到前一步；测试成功时用文字说明连接成功；环境的终端步骤收在「显示终端命令」后面。 |
