# 属性测试

[English](README.md)

工作台的 Vitest 属性测试，使用 fast-check 编写。每个测试在生成的输入上陈述一条规则，并注明它所泛化的修复提交，使曾经只针对某个输入修好的 bug 对整类输入都保持修复。它们随其余测试一起运行：`npm test --prefix frontend`。

| 文件 | 内容 |
| --- | --- |
| [`fc.ts`](fc.ts) | 为本目录统一配置的 fast-check：固定种子、100 次运行，因此门禁每次运行结论相同。`OPENAI4S_FC_RUNS` 与 `OPENAI4S_FC_SEED`（数字或 `random`）可扩大搜索范围，时限随运行次数同比放宽。 |
| [`fc.test.ts`](fc.test.ts) | 校验该配置：两次运行抽到相同的样例，种子与运行次数即门禁所用的值。同时校验工作台测试里的每个 `fc.assert` 都有 `await`：漏掉时，失败不会记在任何测试名下。 |
| [`ws.prop.test.ts`](ws.prop.test.ts) | 套接字序号门：每个位置按序只应用一次。 |
| [`plan.prop.test.ts`](plan.prop.test.ts) | 计划完成判定、要点截断与级别徽标措辞。 |
| [`cellOutput.prop.test.ts`](cellOutput.prop.test.ts) | 任意分块下的 Cell 输出行数与终端摘要。 |
| [`steps.prop.test.ts`](steps.prop.test.ts) | 计数步骤标题为中文；重启与拒绝的措辞。 |
| [`cardState.prop.test.ts`](cardState.prop.test.ts) | 运行中的 Cell 卡片按自身首个结束信号只定格一次。 |
| [`sessions.prop.test.ts`](sessions.prop.test.ts) | 标签标题、状态词、# 选择器、Markdown 导出围栏。 |
| [`tokenChip.prop.test.ts`](tokenChip.prop.test.ts) | 令牌徽章由本会话时间线累加。 |
| [`attention.prop.test.ts`](attention.prop.test.ts) | 首页看板：决策只列一次，排在已结束轮次之上。 |
| [`autocomplete.prop.test.ts`](autocomplete.prop.test.ts) | / 与 @ 选择器、消息固定项、光标处触发。 |
| [`timeline.prop.test.ts`](timeline.prop.test.ts) | 远程任务分页与回退预览的保留。 |
| [`turnStatus.prop.test.ts`](turnStatus.prop.test.ts) | 运行中轮次的状态行跟随最新事件。 |
| [`messages.prop.test.ts`](messages.prop.test.ts) | 步骤分组折叠并可累加；失败的唯一出路。 |
| [`permission.prop.test.ts`](permission.prop.test.ts) | 审批卡默认范围与建议规则。 |
| [`md.prop.test.ts`](md.prop.test.ts) | Markdown 渲染：行内 TeX 与正文美元符、词内下划线、嵌套上限、任务列表、脚注、链接目标与基础路径，以及手打的渲染器占位字符。 |
| [`artifacts.prop.test.ts`](artifacts.prop.test.ts) | 文件查看器与停靠栏：文本解码、表格单元、列顺序与排序、文件列表排序与计数、版本深链、标签页名称与顺序、igv 弹窗、结构式、相对图片。 |
| [`csv.prop.test.ts`](csv.prop.test.ts) | 分隔符表格与 JSON 表格逐格读回；文件卡片的形状与之一致；重名的列取第一个空着的后缀；首条记录就是表头，不带入下面的行；第一个列名含换行时，紧跟在它后面的就是分隔符；单元格里的引号是普通字符，游离的开头引号不会藏起任何一行；分隔符表格或 JSON 表格只有前缀时，给出其中完整的行，不多也不少；JSON 表格的列按记录里写的顺序排列；分享页自带的读取函数画出同样的行。 |
| [`scrub.prop.test.ts`](scrub.prop.test.ts) | 各家密钥形态均被隐藏；模型 id 原样显示。 |
| [`genome.prop.test.ts`](genome.prop.test.ts) | BED 始终按 BED 读；轨道显示文件自身的坐标。 |
| [`shell.prop.test.ts`](shell.prop.test.ts) | 基础路径、API 请求路径、搜索链接协议、页面语言。 |
| [`notebook.prop.test.ts`](notebook.prop.test.ts) | 仅当代码相似时才把单元归为重试。 |
| [`customize.prop.test.ts`](customize.prop.test.ts) | 权限规则：发送的模式、分组与分组标题。 |
| [`onboarding.prop.test.ts`](onboarding.prop.test.ts) | 首次向导只勾选已决定的步骤；测试过的模型不显示为未测试。 |
| [`dismiss.prop.test.ts`](dismiss.prop.test.ts) | 对话框只在背景上按下并点击时才关闭。 |
| [`filesPanel.prop.test.ts`](filesPanel.prop.test.ts) | 文件面板只统计并列出当前列表匹配的文件。 |
| [`editor.prop.test.ts`](editor.prop.test.ts) | 编辑器草稿不含 BOM、读取有上限、不留失效草稿，会话正忙时草稿仍可编辑。 |
| [`reads.prop.test.ts`](reads.prop.test.ts) | 产物读取如实标注前缀、保留状态码、按内容判断二进制。 |
| [`notebookKernel.prop.test.ts`](notebookKernel.prop.test.ts) | 内核描述一致；Cell 回执；按会话读取内核；沙箱写入。 |
| [`notebookCells.prop.test.ts`](notebookCells.prop.test.ts) | 单元格涉及的每个文件只显示一次。 |
| [`team.prop.test.ts`](team.prop.test.ts) | 团队登录后回到原页面；审计时间按时刻解读。 |
| [`i18nLabels.prop.test.ts`](i18nLabels.prop.test.ts) | 缺译标签保留可读文本；复制按钮用文字标注。 |
| [`executionErrors.prop.test.ts`](executionErrors.prop.test.ts) | 被拒绝的分支、派生、恢复或文件夹操作按错误码以界面语言说明。 |
| [`messagesHistory.prop.test.ts`](messagesHistory.prop.test.ts) | 重新打开的对话：每个 Cell 只出现一次、条目按时间排序、显示用户输入的原话。 |
| [`messagesReplay.prop.test.ts`](messagesReplay.prop.test.ts) | 重新打开运行中的会话，无论重放多少，每个步骤只画一次。 |
| [`messagesFold.prop.test.ts`](messagesFold.prop.test.ts) | 长文件列表保留开头与置顶条目，其余折叠。 |
| [`sendDelegation.prop.test.ts`](sendDelegation.prop.test.ts) | 同类子代理在卡片与步骤上按各自任务命名。 |
| [`sendPlanTurn.prop.test.ts`](sendPlanTurn.prop.test.ts) | 计划审批只出现在计划轮次自身末尾，且仅在其完成后。 |
| [`sendQuestionCard.prop.test.ts`](sendQuestionCard.prop.test.ts) | 提问卡片一次只发送一个回答。 |
| [`sessionsShare.prop.test.ts`](sessionsShare.prop.test.ts) | 分享链接的到期时间按其时刻显示；计数仅在已发送时显示。 |
| [`timelineEvidence.prop.test.ts`](timelineEvidence.prop.test.ts) | 溯源记录只声明已记录的内容：校验和、包数量、工具耗时。 |
| [`mdAttr.prop.test.ts`](mdAttr.prop.test.ts) | 链接目标或替代文字里写了代码、公式或脚注时仍是文本：每个标签都完整。 |
| [`scrubJoined.prop.test.ts`](scrubJoined.prop.test.ts) | 用下划线接在名称后的密钥会被隐藏；仅以密钥前缀结尾的单词照原样显示。 |
