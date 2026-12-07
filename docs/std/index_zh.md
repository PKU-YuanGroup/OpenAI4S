# OpenAI4S 标准库

这是一份参考手册，写的是 OpenAI4S 交给一次研究会话使用的东西：Python Cell 调用的 `host` 库、模型调用的原生 JSON 工具、`openai4s` 命令，以及这个包读取的环境变量。

## 各部分在哪里运行

OpenAI4S 让模型做两种动作。每一步里，模型要么发起原生 JSON 工具调用，要么写一个 Python 或 R 的 Cell，在内核里执行；内核的状态在整个会话期间保留。工具调用是控制面：文件、权限、工作流状态、外部服务。计算发生在 Cell 里，Python Cell 在执行过程中还能回调守护进程。

| 模块 | 调用方 | 是什么 |
|---|---|---|
| [`host`](std:host) | Python Cell 里的代码 | `host` 对象上的函数；每次调用都是对守护进程的一次同步请求 |
| [`tools`](std:tools) | 模型，以提供方原生的工具调用形式 | 每次一个结构化请求，按 JSON Schema 校验 |
| [`cli`](std:cli) | 终端前的人 | `openai4s` 命令及其子命令 |
| [`config`](std:config) | 守护进程和命令行，启动时读取 | `OPENAI4S_*` 环境变量 |

## 第一个 Cell

`host` 已经在 Cell 的命名空间里。下面这个 Cell 用普通的 Python 做一步分析，把结果登记为产物，请模型写一段摘要，然后结束任务。

```python
import pandas as pd

counts = pd.read_csv("data/counts.csv")
top = counts.nlargest(20, "tpm")
top.to_csv("top20.csv", index=False)

host.save_artifact("top20.csv", description="The 20 most expressed genes")
summary = host.llm("Summarise this table in two sentences:\n" + top.to_string())
host.submit_output(
    {"top_genes": top["gene"].tolist(), "summary": summary},
    ["Ranked genes by TPM and saved the top 20 as top20.csv"],
)
```

## 这本书是怎么生成的

书里的每个签名、说明、参数 schema 和命令选项，都是在构建时从包里读出来的。示例和中文说明是手写的；构建时会把每个示例和它调用的签名对一遍，把每段译文和它依据的英文对一遍，任何一边落后，仓库里的测试就会失败。

每页底部写着生成它的版本和提交，每个条目都链接到该提交下的源码定义。按 `/` 搜索。
