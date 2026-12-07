# host 库

每个 Python Cell 的命名空间里都有一个 `host` 对象。对它的每次调用，都是对 OpenAI4S 守护进程（Host）的一次同步请求：Cell 阻塞，Host 在会话的权限和网络策略之内完成工作，Cell 拿到结果后继续执行。

## 调用约定

- `host` 已经定义好了。Cell 不需要导入它，也不需要构造它。
- 调用会阻塞到 Host 返回为止。一个 Cell 里可以调用任意多次，放在循环或推导式里也可以。
- Host 拒绝或无法完成的调用，会在 Cell 里抛出 `RuntimeError`，消息以 `host.<method> error:` 开头。Cell 里在它之前的语句已经执行过了。
- 参数和结果以 JSON 的形式跨越边界。返回一条记录的函数返回 `dict`；下面列出的类型是轻量句柄，只保存一个 id，再回调 Host。
- R Cell 里没有 `host`。R 内核只用于分析，R 和 Python 的 Cell 通过工作区里的文件交换数据。

## 只在控制面内核里的名字

有十个名字只存在于以控制面模式启动的内核里，OpenAI4S 给会话启动的 Python 内核就是这种模式：[`host.delegate`](std:host.delegate)、[`host.collect`](std:host.collect)、[`host.children`](std:host.children)、[`host.send_message`](std:host.send_message)、[`host.stop_child`](std:host.stop_child)、[`host.delegation_stats`](std:host.delegation_stats)、[`host.frames`](std:host.frames)、[`host.query`](std:host.query)、[`host.mcp`](std:host.mcp) 和 [`host.compute`](std:host.compute)。以分析模式启动的内核里没有它们：属性本身不存在，所以在那里 `hasattr(host, "delegate")` 为 False，而不是调用时被拒绝。

## 结束一个任务

一次运行在这两种情况下才算完成：Cell 调用了 [`host.submit_output`](std:host.submit_output)，给出结果和一到四条说明做了什么的要点；或者模型发起了 `finalize_response` 工具调用。把答案打印出来，或者直接停下，都不算完成。
