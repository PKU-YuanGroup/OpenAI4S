# 原生工具

模型可以直接调用的 JSON 工具，以提供方原生的工具调用形式发出。它们是控制面：能力发现、文件、权限、工作流状态和对外部服务的调用。每个工具都是一个结构化请求，Host 按工具页面上列出的 schema 校验。

## 工具和 Cell

每一步里，模型要么发起工具调用，要么运行一个 Cell。一次回复里两者都有时，执行的是工具调用，Cell 不执行。

很多工具和 Cell 通过 `host` 做的是同一个 Host 操作：[`web_fetch`](std:tools.web_fetch) 工具和 [`host.web_fetch`](std:host.web_fetch)，[`save_artifact`](std:tools.save_artifact) 和 [`host.save_artifact`](std:host.save_artifact)。有对应的 `host` 函数时，工具页面会链接过去。单独的一步用工具；这一步属于某段计算，或者结果要直接交给后面的代码时，用 Cell。

## 分组

会话开始时，模型的工具列表里并没有全部工具。标为「始终可用」的分组从第一轮就提供。其余分组在这两种情况下加入：对话里出现了该分组的关键词，或者模型用匹配的查询调用了 [`search_capabilities`](std:tools.search_capabilities)。分组一旦加入，就保留到会话结束。

## 怎么读工具页面

- **行为**：这个工具是只读还是会修改状态；调用是否经过权限闸门（由规则决定放行、拒绝，或者询问用户）；是否访问网络、是否写入工作区文件。
- **副作用类别**：`read_only`、`workspace_write`、`runtime_mutation`、`external_write`、`high_risk` 之一。Host 在每次调用时都会记录它。
- **参数**：交给提供方的 JSON Schema。schema 里没有的参数会被拒绝。

## 没有列出的工具

有两个工具属于引擎，不在本章读取的注册表里：结束一次运行的 `finalize_response`，以及 `run_cell`。有些模型习惯调用工具而不是写围栏代码块，引擎会向它们提供 `run_cell`。会话里用 [`define_dynamic_tool`](std:tools.define_dynamic_tool) 定义的工具，以及来自 MCP 连接器的工具，都只属于各自的会话，这里也不列出。
