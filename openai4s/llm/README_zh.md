# Provider 中立的 LLM 层

[English](README.md)

这里的客户端只用标准库，会说四种 wire：OpenAI-compatible Chat Completions、OpenAI Responses、Anthropic Messages 和 Gemini `generateContent`。消息、原生工具调用、流式 delta、usage 计数和错误，都以同一套标准化形状返回。

## 在架构中的位置

[`../agent/`](../agent/) 的外层循环只经由这个包访问模型。它负责组装 provider 的 wire 请求，再把标准化后的 reply 数据交回去。它不挑选下一个动作，不执行工具，不启动内核，也不定义什么算完成；回复拿到之后，这些全部由 `AgentEngine` 路由决定。

能力元数据描述的是 OpenAI4S adapter 目前支持什么，不能当成供应商自家 SDK 全部能力的说明。

## 文件

| 文件 | 职责 |
| --- | --- |
| [`usage.py`](usage.py) | 内部原始用量证据与严格计量，保持公开 JSON 字段形状。证据里还带着 `unanswered_sends`：同一次调用中没有得到回答、随后重发的那几次发送；由 `llm.chat` 写入，每次复制和计量判定都会保留，会话计量据此把每一次都记成一次独立的调用。 |
| [`__init__.py`](./__init__.py) | 包的 facade，也是当初从单模块拆成包却没弄坏任何调用方的原因。它对外导出配置、能力、registry、`LLMError` 和 `chat`。`_post_json` 和 `_post_sse` 是有意留在模块全局的：离线测试和其他集成正是替换这两个名字来拦截 wire 的。它们会把一份调用上下文——这次在跟哪个 provider 说话、用户是否已经按下停止——经 `bind_call_context` 往下传，而后者只绑定目标真正接受的关键字参数，所以那些集成注入进来的四参数 transport 依旧照常工作，而不是让一次本该成功的调用抛 `TypeError`。 |
| [`capabilities.py`](./capabilities.py) | 每个 provider 和模型被声明支持什么。provider 基线、部署级 override 和精确到模型的 override 会解析成一条带缓存的记录；`validate_model_request` 会直接拒掉那些模型根本没声明过的能力请求，而不是把它送到 wire 上等着失败。同一条记录还负责把各家的 usage 字段映射成统一的 token 计数，成本也由此估算。模型是否从第一次调用起就得到 Engine 的 `run_cell`（`cell_tool`）也记在这里。override 只存在于当前进程，这个模块不碰任何文件。 |
| [`catalog.py`](./catalog.py) | 模型 profile preset，线程安全，只存在于当前进程。它不关心底层是哪种 wire。 |
| [`client.py`](./client.py) | provider 中立的唯一入口。它把配置和 provider 定义合成出 base URL 与模型名，拦下发往纯文本 provider 的图片内容，然后把请求交给已注册的 wire adapter。如果解析出的模型没有声明工具调用能力，原生工具声明会被直接丢掉而不是发出去——这一轮退回 Code-as-Action 路径，而不是因为 schema 不受支持整轮失败。缺 API key 只对远端端点是致命的；本地端点的「鉴权」本来就是外面连不到它。`supports_vision_for` 回答的是一次调用真正会用到的 provider／端点／模型三元组，因为按 provider 给的答案说的是那个 provider 的*默认*模型：一个钉在纯文本模型上、provider 本身却支持 vision 的会话，会先通过预检，再被下面那道 guard 拒掉——本该优雅退回纯文本，结果整轮失败。回来时再把 usage 标准化。 |
| [`images.py`](./images.py) | G-98：模型通过 `host.view_image` 看过的图片。会话历史只在该单元的观察结果或 `run_cell` 结果上保存引用（路径、SHA-256、裁剪框），从不保存字节；`materialize` 在每次请求前把引用变成图片内容，会重新读取文件，摘要变了就拒绝。裁剪和缩小需要 Pillow，只在使用处导入；没有它时，不超过字节上限的 PNG、JPEG、WebP 原样发送。上限：每个单元的图片数（`OPENAI4S_MODEL_IMAGES_PER_TURN`）、每次请求的图片数（`OPENAI4S_MODEL_IMAGES_IN_CONTEXT`，更早的变成一句说明）、单张和单次请求的字节数。纯文本模型改为收到一句说明。 |
| [`messages.py`](./messages.py) | 会话历史的翻译，每种 wire 一个函数。OpenAI 把 `system` 当普通消息留在序列里；Anthropic、Gemini 和 Responses 则要求把它单独提出来，并把连续的工具结果并成一轮。原生调用、工具结果和 multipart 图片内容都从这里过一遍，原始参数不会丢。 |
| [`models.py`](./models.py) | 定义 `LLMError`：所有 transport 和 provider 抛出的唯一标准化错误；以及它下面的 `TransportError`——一次证据完整的 HTTP 失败：状态码、provider 的 error code、header、request id、`Retry-After`，还有那个不论状态码看起来多可重试都能一票否决重试的 `output_committed`。以前每个失败都被压成一句 f-string，于是不去解析英文就分不出 429 和 401，什么都重试不了。它继承 `LLMError`，因此已有的 `except LLMError` 不用改，想要细节的调用方自己取。`llm_failure_code` 只把精确、封闭的结构化供应商信号映射为本地公开错误码；它既不解析供应商文案，也不把供应商原始 code 对外发布。`status_is_retryable` 与 `parse_retry_after`（秒数或 HTTP-date，绝不返回负值）也一并放在这里。`ResponseHeaderTimeoutError` 表示请求按时一个字节的响应都没收到；它没有自己的失败码（`llm_error_kind` 读作 `llm_network`），显示这次重试的地方按类来判断。`llm_error_kind` 是面向用户（而非重试记录）的更宽词表：NV-05 把 401 记为 `llm_authentication_failed`，403 记为 `llm_access_denied`，供应商错误码在显式白名单 `_MODEL_UNAVAILABLE_CODES`（`model_not_found`）中的 404 记为 `llm_model_unavailable`，其余 404 记为 `llm_request_target_not_found`；`llm_endpoint_unreachable` 只来自 transport 内部的 `endpoint_unreachable` 事实；`llm_setup_message` 为每一种给出各自的中英文说明。 |
| [`registry.py`](./registry.py) | 当前进程里有哪些 provider，以及每个 provider 是什么：wire、base URL、API key 的环境变量名、默认模型、能力绑定。注册要过校验（`base_url` 必须是绝对的 http(s) 地址，且不能把凭据写在里面），内置 provider 既不能被替换，也不能被删除。 |
| [`reasoning.py`](./reasoning.py) | G-44：同一个推理强度选择（`low` / `medium` / `high`，位于 `LLMConfig.reasoning_effort`）只在能力表标记模型会推理时，按协议映射为各自的参数：Chat 的 `reasoning_effort`、方舟低和高用 `thinking.type`（中用 `reasoning_effort`，GLM 系列的低也用它）、Responses 的 `reasoning.effort`、Anthropic 的 `output_config.effort` 或思考预算、Gemini 的 `thinkingLevel` / `thinkingBudget`。`effort_support` 说明是否支持、用哪个参数或为何不支持；`OPENAI4S_LLM_REASONING_EFFORT` 仍是 Chat 与 Responses 上优先级最低的默认值。`with_least_thinking` 给出调低思考后的配置副本，供标题、审阅器、记忆提取和上下文摘要使用，从不调高思考预算。 |
| [`tooling.py`](./tooling.py) | 原生工具的契约集中在这里，好让任何 wire adapter 都不必去 import 工具 registry。声明先被规范成统一的 name/description/schema 形式，再渲染成各 wire 的工具 schema 和 tool choice。回传的调用会被标准化成共用形状；参数解不出来时，会以 `parse_error` 挂在这次调用上，而不是被丢掉。 |
| [`transport.py`](./transport.py) | 基于 urllib 的标准库 JSON/SSE 传输。拒绝重定向，避免 LLM 的 Authorization 请求头跟随 3xx 响应发往其他来源。由 LLM 配置构建的 CallState（client.chat 或 Agent 运行时为每轮创建）在流式与至多一次兼容 POST 之间共享配置的发送上限（`OPENAI4S_LLM_MAX_RETRIES` + 1，不低于两次，默认三次）、重试次数上限、重试预算、单次等待上限、退避开销和取消状态；未带正数 Retry-After 的 429 慢速退避，正数 Retry-After 原样遵守；错误会记录实际重试次数，以及是否因预算、总时限或单次请求发送上限而停止；只有记录了重试，提示才声称已重试；每次发送前检查取消。只有结构化连接拒绝，或尚无语义输出的可重试拒绝允许重发；不确定读取失败不重发。流内错误保留响应头、请求编号和 Retry-After；非空非法 JSON 事件显式失败。旧四参数 JSON、五参数 SSE 注入保持兼容。`_url_error` 还会记录 `endpoint_unreachable`——这次逻辑调用尚未写出任何字节时连接被拒绝或域名无法解析——它只说明原因，从不改变能否重试；`_give_up` 会把它带过去。请求在读超时内连一个字节的响应都没收到时（`ResponseHeaderTimeoutError`），每次逻辑调用重发一次，和流已建立却一直没有数据时一样，并且只在重试策略允许时才重发；被放弃的那次发送在重发的请求写出后计入 `CallState.unanswered_sends`。 |
| [`resolve.py`](./resolve.py) | 「用哪个模型、哪个 key、哪个端点」的唯一答案，请求路径与 `openai4s doctor` 用的是同一份。进程配置先叠上 store 里设置 → Models 的设置，再叠上会话自己钉住的模型，因此诊断不会把一个真实 turn 能正常解析的配置报成坏的——daemon 是刻意不带 key 启动的。一旦 provider 被覆盖，上一个 provider 那份具体的 base URL、模型和 key 会被清掉而不是继承下来，否则请求就会带着错的凭据发到错的端点。`is_loopback_endpoint` 也在这里：Ollama、LM Studio、vLLM 和 llama.cpp 都在 loopback 上说 OpenAI-compatible wire，它们的「鉴权」就是外面根本连不到，所以要求它们给出 key 等于把一套能用的安装报成故障——而且只认字面上的 loopback 地址，因为一个今天恰好解析到 127.0.0.1 的主机名，并不构成稳定的授权依据。 `keyless_endpoint` 让模型 profile、钉住的 revision 和委派子 Agent 共用 `chat()` 的本地端点规则，避免继承的云端 key 被发给本地服务器。 |

## 子目录

| 目录 | 职责 |
| --- | --- |
| [`providers/`](./providers/) | wire adapter 本体：OpenAI-compatible Chat、Responses、Anthropic Messages 和 Gemini `generateContent`。 |

## 供应商扩展契约

- provider 定义与 wire adapter 分开注册；协议兼容时复用现成的 wire，不要再写一个。
- 每个原生调用在回到 Engine 之前，都要标准化成共用的 ID/name/raw-arguments/parsed-arguments/error 形状。
- secret 只留在 Host 配置和请求 header 里。provider key 绝不能进入科学 worker 的环境。
- adapter 一旦开始声明新的输入、工具、vision、streaming 或 usage 行为，就在同一次改动里更新能力校验和离线 mock 测试。
