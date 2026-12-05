# frontend/src/components/onboarding

[English](README.md)

M-01 首次运行向导视图。四个决策步骤、skip，以及三态能力 badge。API key 是非受控 password 输入，绝不写入向导状态或文本节点。

## 文件

| 文件 | 职责 |
| --- | --- |
| [`CapabilityBadges.tsx`](CapabilityBadges.tsx) | `true` / `false` / `unknown` 胶囊；unknown 原因原样展示。 |
| [`ReadinessPanel.h52.test.tsx`](ReadinessPanel.h52.test.tsx) | H-52：找到同名环境却没有对应解释器时，经过清洗后仍保留独立的 `runtime_mismatch` 状态；卡片用自己的文案说明，不列缺包，也不提供重新构建。 |
| [`index.ts`](index.ts) | 再导出 host、badge 与 readiness 面板。 |
| [`onboarding.css`](onboarding.css) | 车道本地遮罩；≤900px 时触控目标 ≥40px。G-31：项目步骤里折叠的描述 / 项目指令区块。 |
| [`ProvisionPanel.tsx`](ProvisionPanel.tsx) | G-16 / G-25：一键构建托管环境——珊瑚色按钮（失败后变为「重试」）、它做什么和装在哪里、每个环境的构建状态、失败命令的最后几行以及日志尾部。任务属于守护进程（`/environments/provision`），刷新页面后状态不变；团队成员看到的是「只有管理员可以构建」。出现在环境卡片里（首次设置和「设置 → 计算」），R 那一行只针对 `r`。R1-UIC-2：已结束或失败的任务（标题、各环境结果、失败的最后几行、日志）只在构建其中某个环境的那一栏里显示；正在运行的任务仍会在另一栏里写明自己。 |
| [`ProvisionPanel.r1.test.tsx`](ProvisionPanel.r1.test.tsx) | R1-UIC-2：深度学习环境构建失败只在深度学习那一栏里说明，不出现在 Python 和 R 下面；Python 和 R 构建完成只在 Python 和 R 那一栏里说明，不出现在深度学习下面；正在运行的构建仍会在另一栏里写明自己。 |
| [`provision.css`](provision.css) | 环境卡片里「构建托管环境」区域的样式：日志和失败尾部会自动换行，不会把页面撑宽。 |
| [`ReadinessPanel.h53.test.tsx`](ReadinessPanel.h53.test.tsx) | H-53：Python 和 R 就绪后，环境卡片提供「加装深度学习环境」，只构建 `deep-learning`；任务状态保留这个名字，成功提示说明要在 Notebook 里选中它；加装失败不会让 Python 和 R 那一栏提供重建。 |
| [`ReadinessPanel.r1.test.tsx`](ReadinessPanel.r1.test.tsx) | R1-UIC-9：按环境卡片实际绘制的附加环境面板，构建失败时显示失败的最后几行、日志和重试按钮；尚未构建时仍是“加装”，没有日志。 |
| [`ReadinessPanel.test.tsx`](ReadinessPanel.test.tsx) | 就绪卡片的复制在纯 http 下通过选区复制完成，没复制成功时如实提示；卡片头部带上宿主传入的操作按钮。 缺失的环境只列一次，不列其清单；缺少的软件包写明所属环境；联网卡片区分应用联网与内核联网，并说明域名限制是否开启；缺少环境时唯一给出的命令是 `openai4s setup`。 |
| [`ReadinessPanel.tsx`](ReadinessPanel.tsx) | 来自 GET `/onboarding` 的 standard-profile + 网络姿态。`EnvironmentCard` / `CopyCommand` 与「设置 → 计算」共用；复制走 `copyText`。 尚未创建的环境只列一次并说明它是什么，不再把它的整份清单列成缺少的软件包；卡片说明这些环境是可选的、什么时候才会阻止运行代码，缺少环境时只给一条指引（`openai4s setup`；单个软件包在 设置 → 计算 里安装），并说明终端找不到 `openai4s` 时怎么运行；不再显示守护进程给出的 `env plan`/`env apply` 两条命令。联网卡片区分应用联网（智能体的网页搜索、读取网页、科学数据库；不影响模型服务）和内核联网（单元里的代码，默认被沙盒阻止）。 每张卡先给出状态；环境的说明和终端命令收在「显示终端命令」后面，位于一键构建（`ProvisionPanel`，G-16）下方，网络卡的域名限制和内核联网说明收在「联网的更多说明」后面（M-5）。 R1-UIC-9：深度学习附加环境的面板不再是 `compact`（那是给“由另一个面板报告同一任务”的第二处用的）：没有别的面板报告它的任务，所以构建失败时在这里显示失败命令的最后几行、构建日志和“重试”。 |
| [`ResearchProfileCard.tsx`](ResearchProfileCard.tsx) | G-30：向导最后一步上可选的三个「关于你的研究」问题（研究领域、常用数据、回答语言），每个都是带标签、从「不填」开始的 `<select>`。向导在创建或打开项目之前保存这些回答。 |
| [`SearchSetupCard.test.tsx`](SearchSetupCard.test.tsx) | 引导里的搜索选项与 `openai4s init` 一致（包括 Parallel）；选择免 key 的 Parallel 时不显示 key 输入框，只提交 `primary`。 当前顺序对应的选项被选中且无需应用；选择豆包时显示 Key 说明、Key 输入框和「应用」。 ONB-2：「继续」的句柄会应用未应用的选择；缺少 Key 或保存失败时在卡片里说明原因（不再显示到弹窗下面的状态行），服务器报告 `model_key_available` 时豆包提供「使用当前模型的 Key」。 |
| [`SearchSetupCard.tsx`](SearchSetupCard.tsx) | 「环境与网络」一步里可选的网页搜索选项（豆包 / Tavily / You.com / 仅内置 / Parallel）；向导仍然只有四个必需步骤。 当前顺序对应的选项显示为已选中（`currentSearchChoice`）；只有改选时才显示 Key 输入框和「应用」；选择豆包时说明为什么环境变量里的模型 Key 不会被搜索复用。 `pendingRef` 让向导的「继续」应用尚未应用的选择，结果在卡片里说明。`GET /doubao-search/config` 报告 `model_key_available` 时，豆包提供「使用当前模型的 Key」（`{"use_model_key": true}`）。 |
| [`Wizard.tsx`](Wizard.tsx)NV-04：配置档保存成功之后、请求激活之前，向导写入同一标签页的续接标记；`load()` 据此续接（已保存配置档为当前激活项时回到测试连接，未激活时回到选择模型步骤），而不是按已完成处理；跳过或完成时清除标记。 | `#onboarding` 对话框；路径 / Test / readiness / 项目。云端路径可以按所选协议明确获取端点的模型 id，在模型为空时填入端点确实提供的协议默认模型（否则第一个候选），并把这次获取计入供应商请求数，也仍允许手填；模型为空直接点「继续」时会先做同样的获取再保存。Test 运行时只禁用它自己的按钮：Skip 和 Continue 仍可使用，离开该步骤后，probe 迟到的结果会被丢弃。向导已保存过的云端或本机路径再点「继续」，会更新那个配置档，而不是再新建一个。守护进程通过环境变量运行的模型（`has_api_key` 为真、且没有对应的已保存配置档，`environmentPath`）会列在第 1 步；点「继续」或在没选别的模型时点「测试连接」，会把它保存为不含 Key 的配置档（Key 仍留在环境变量里）；云端表单的 Key 输入框会说明环境变量里的 Key 何时适用。 步骤条上的每一步都是按钮，点击即转到该步，显示序号，完成后显示对勾；文案讲模型和服务，不再讲协议、目录和套接字。 没有任何模型时直接进入云端表单，字段顺序为：服务商（按名称列出的预设，带注册表里的地址和默认模型）、名称、Base URL、API Key（附文档写明的获取页面）、模型；缺少名称时在名称字段下方提示。标题行带语言切换；步骤条是唯一的步骤列表（单独的“清单”视图已去掉）。 第 1 步默认选中当前在用的模型（或唯一一个已配置的，`defaultPath`）；副标题只在第 1 步显示；从第 2 步起有「上一步」；测试成功显示「连接成功」（M-5）。 G-28：第 1 步默认选中的模型已经有凭据（`autoTestPath`）时，向导会像点「继续」那样保存/激活它，自己测试连接（`runProbe`，与「测试连接」共用），只有连接成功才进入下一步；失败则停在测试步骤，不打对勾。G-31：项目步骤（`ProjectStep`，为测试而导出）把可选的描述和给智能体的项目指令折叠在 `<details>` 里，创建项目时一并提交。 |
