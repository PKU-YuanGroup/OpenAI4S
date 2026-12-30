# Configuration

Config is via env vars (all have working defaults), read from the environment or a git-ignored `.env` at the repo root. **You rarely need to touch files** — set your model from the UI (**Settings → Models**). To configure by env instead, copy `.env.example` to `.env`. `OPENAI4S_SKIP_DOTENV=1` skips the `.env` loader entirely — the offline test suite sets it so a developer's real `.env` can never configure the tests.

## Model providers

One `OPENAI4S_LLM_PROVIDER` selects a wire adapter; each ships a default `base_url` and `model`, so usually you only set the key. Four wire formats live behind one normalized `host.llm`: OpenAI-compatible `/chat/completions`, OpenAI `/responses`, Anthropic `/v1/messages`, and Gemini `generateContent`.

| provider | name in the UI | wire | default model | vision |
|---|---|---|---|:---:|
| `ark` | Ark-compatible | openai | `doubao-seed-2.1-pro` (+11 more via plan/v3) | ✅ |
| `stepfun` | StepFun (Step Plan) | openai | `step-5-preview` | ✅ (not `step-3.5-flash*`) |
| `chatgpt` | OpenAI-compatible | openai | `gpt-5` | ✅ |
| `openai_responses` | OpenAI Responses | responses | `gpt-5` | — |
| `claude` | Anthropic-compatible | anthropic | `claude-sonnet-4-5` | ✅ |
| `gemini` | Gemini-compatible | gemini | `gemini-2.5-flash` | ✅ |
| `ollama` | Ollama | openai | `gemma4:31b` (cloud) | ✅ |

The provider id is what `OPENAI4S_LLM_PROVIDER` and `openai4s init --provider` take; `chatgpt` is the id of the OpenAI-compatible `/chat/completions` protocol, so it is also the one for DeepSeek, vLLM, OpenRouter and similar endpoints (set the base URL). `openai4s init` lists each id with its UI name and accepts either.

`ark` is Volcengine's Agent Plan gateway (the provider's default endpoint) — one endpoint + key serving the plan's text models: `doubao-seed-2.1-pro`, `doubao-seed-evolving`, `doubao-seed-2.1-lite`, `doubao-seed-2.0-mini`, `glm-5.3`, `glm-5.3-flash`, `kimi-k3.1-pro`, `kimi-k2.8-preview`, `deepseek-v4-{pro,flash}` and `deepseek-v4.1-flash` (plus its `-economy` variant), as listed in [the plan's model table](https://www.volcengine.com/docs/82379/2366394). The gateway answers any other id with HTTP 404 `UnsupportedModel`; 1.0.0's `doubao-seed-2.0-{pro,code,lite}` and `minimax-*` presets are no longer served. These are catalog presets, not saved profiles: no profile is pre-registered, so save one for each model you want to switch to. The plan gateway has no model-listing route, so First-run setup's **Fetch models** offers this catalog for it; other endpoints are asked for the ids they actually serve. Without a key the daemon still starts; the UI shows a *"configure your API key"* banner until you set one.

Each of api_key / base_url / model resolves **per-provider var → generic var → provider default** (e.g. `OPENAI4S_CLAUDE_API_KEY` → `OPENAI4S_LLM_API_KEY` → default). **A saved setting wins over all three:** whatever Settings → Models or `openai4s init` stored in the settings database (provider, model, base URL, key) is used before any environment variable is read, so editing `.env` does not change a model that was saved once — change it where it was saved, or run `openai4s init --model <id>`. `openai4s doctor` says where the model it reports came from and names an environment variable that a saved value overrides. The `openai_responses` provider uses the stateless Responses API wire and preserves function-call/reasoning output items across turns; its current adapter is text/tool-only.

The `openai` and `anthropic` wires stream token by token whenever the caller supplies a delta callback, and allow one blocking compatibility request only after HTTP 400/422 explicitly reports `streaming_not_supported`, or `unsupported_parameter` / `unknown_parameter` with structured `param: "stream"`. Authentication failures, empty streams, timeouts and uncertain read failures do not trigger compatibility requests. All transports share one send ceiling (`OPENAI4S_LLM_MAX_RETRIES` + 1, never below two, three by default) and one backoff budget per logical call; the compatibility POST itself is attempted only once, and because it is a fallback rather than a retry, `OPENAI4S_LLM_MAX_RETRIES=0` still leaves room for it. Cancellation before a send prevents it, and received text, reasoning, tool fragments or usage veto transparent replay. `responses` is always SSE; `gemini` is always blocking. `OPENAI4S_LLM_STREAM=0` (also `false`/`no`/`off`) forces the blocking path on the two that choose — worth reaching for behind a proxy that mishandles SSE, at the cost of the reply arriving as one blob per turn.

### StepFun Step Plan / 阶跃星辰 Step Plan

`stepfun` is StepFun's [Step Plan](https://platform.stepfun.ai/docs/en/step-plan/overview)
subscription. In **Settings → Models** (or First-run setup) choose **StepFun
(Step Plan)**, leave Base URL and model empty, and paste a key from
[platform.stepfun.ai/interface-key](https://platform.stepfun.ai/interface-key).
By environment: `OPENAI4S_LLM_PROVIDER=stepfun` and `STEP_API_KEY` (or
`STEPFUN_API_KEY` / `OPENAI4S_STEPFUN_API_KEY`).

| model | context | images |
|---|---|:---:|
| `step-5-preview` (default), `step-5` | 1M | ✅ |
| `step-3.7-flash` | 256K | ✅ |
| `step-3.5-flash`, `step-3.5-flash-2603` | 256K | — |

- **Channel.** The default Base URL is the subscription channel,
  `https://api.stepfun.ai/step_plan/v1`. Pay-as-you-go is
  `https://api.stepfun.ai/v1`: it bills a separate quota, and a plan-only
  account is answered HTTP 402 `quota_exceeded` there.
- **Site.** A key belongs to one site. For a key from `platform.stepfun.com`,
  set Base URL to `https://api.stepfun.com/step_plan/v1`; the other site
  answers it with HTTP 401.
- **Fetch models** lists the ids that can chat; the plan's speech models, which
  the endpoint lists beside them, are left out.
- **`run_cell`.** Given tools, these models call one instead of writing a
  fenced code cell, so the Engine offers its own `run_cell` beside the tools
  from the first call. It runs the code as the same cell a fenced block would.
  Volcengine Ark models get the same standing offer (they showed the same
  behaviour on a real data-analysis task). Other providers are offered it only
  after they announce a cell twice without sending one.
- **Images.** Switching a session that holds an annotated figure to a text-only
  model keeps the conversation going: that model is told an image was left out,
  and the history keeps it for the next model that can see it.
- `OPENAI4S_LLM_REASONING_EFFORT` takes `low`, `medium` or `high`.
- The [Step Plan service agreement](https://platform.stepfun.ai/docs/en/step-plan/paid-service-agreement)
  limits the plan to the subscriber's personal use and to access methods
  StepFun supports. Check it before sharing one key across a team server.

`stepfun` 对应阶跃星辰的 Step Plan 订阅。在 **设置 → 模型**（或首次设置）选择
**阶跃星辰 StepFun（Step Plan）**，Base URL 和模型留空，粘贴在
[platform.stepfun.ai/interface-key](https://platform.stepfun.ai/interface-key)
创建的 key 即可。环境变量写法：`OPENAI4S_LLM_PROVIDER=stepfun` 加 `STEP_API_KEY`
（或 `STEPFUN_API_KEY` / `OPENAI4S_STEPFUN_API_KEY`）。

- **通道**：默认 Base URL 是订阅通道 `https://api.stepfun.ai/step_plan/v1`。按量付费是
  `https://api.stepfun.ai/v1`，额度独立；只买了套餐的账号在那里会收到 402
  `quota_exceeded`。
- **站点**：key 只属于一个站点。`platform.stepfun.com` 的 key 请把 Base URL 设为
  `https://api.stepfun.com/step_plan/v1`，用错站点会收到 401。
- **从端点获取模型**：只列出能对话的模型，接口一并返回的语音模型会被过滤。
- **`run_cell`**：这些模型在有工具可用时会去调用工具，而不是写代码块，因此 Engine 从第一次
  调用起就把自己的 `run_cell` 与其余工具一并提供；它运行的单元与代码块完全相同。其他服务商
  仍只在连续两次宣布要运行代码却没有发出单元之后才会得到它。
- **图片**：含有标注图片的会话切换到纯文本模型后可以继续对话；该模型会得知有图片未发送，
  历史里仍保留图片，换回支持图片的模型即可再次看到。
- `OPENAI4S_LLM_REASONING_EFFORT` 可取 `low`、`medium`、`high`。
- Step Plan 服务协议把套餐限定为订阅者个人使用，且限于 StepFun 支持的接入方式；在团队服务器上
  共用一个 key 之前请先核对协议。

### Ollama models and web tools / Ollama 模型与网页工具

In **Settings → Models**, choose **Ollama (cloud or local)**. For cloud
inference, leave Base URL and model empty to use `https://ollama.com/v1` and
`gemma4:31b`, and enter your Ollama API key. Environment configuration uses
`OPENAI4S_LLM_PROVIDER=ollama` and `OLLAMA_API_KEY` (or
`OPENAI4S_OLLAMA_API_KEY`). The cloud model list is published at
`https://ollama.com/api/tags`; direct API names differ from CLI names such as
`gemma4:cloud`. No local Ollama installation or model download is needed for
direct cloud inference.

For a local model, start Ollama, download the model yourself, and set Base URL
to `http://127.0.0.1:11434/v1` and the model to its installed name, for example
`gemma4:e2b`. The existing local-model scan also discovers Ollama. Local model
requests carry no cloud credential; unknown local tool capabilities remain
conservative until a successful capability probe.

To use Ollama web tools with **any main model**, open **Settings → Network →
Ollama web tools**, enter the API key once and choose **Save key**. This
independent credential enables `host.web_search` and `host.web_fetch`,
including their native tool equivalents, without switching the main model or
setting environment variables. It is saved through SecretBroker, survives
restarts, and is read afresh by existing sessions. The UI can replace or remove
it and never returns the saved value.

Credential priority is the independent saved key, then the active Ollama cloud
profile's key, then `OPENAI4S_OLLAMA_API_KEY` / `OLLAMA_API_KEY`. Removing the
saved key restores those existing fallbacks; the UI reports their source.
The status follows the active model profile, including switches made after
startup. With the SecretBroker environment backend, an independent credential
can instead be injected as `OPENAI4S_SECRET_OLLAMA_WEB_OLLAMA_WEB_API_KEY`
(or its namespaced equivalent); it needs no settings row and is reported as
environment-provided. Change or remove injected keys in the environment.
Credentials from local model servers and custom proxies are never reused for
Ollama's cloud web APIs. In team mode, only admins may change this instance-wide
credential. `GET`/`PUT /api/v1/ollama-web/config` return credential state only.
Configured Ollama search takes precedence over Doubao and built-in engines,
caps each request at 10 results, and reports authentication/quota/provider
failures without silently switching sources.

Ollama fetch handles GET requests for markdown/text. Requests for raw HTML,
JSON, HEAD, or a custom User-Agent retain the direct fetch path. The requested
target and Ollama API origin must pass network, egress and SSRF checks.
Ollama performs the remote page retrieval; OpenAI4S cannot attest its internal
redirect hops or original-page bytes. So where the egress mode is `ask` (the
default) or `allowlist`, or a deny rule for `web_fetch` or for
`request_network_access` applies to the session (its conversation, its
project or global, a rule written for every tool included), the daemon
fetches the page itself instead and checks every redirect hop as it checks
its own fetches: against the `web_fetch` deny, and under `ask` or
`allowlist` against the network rules. Under the mode `off` nothing asks a
`request_network_access` deny about the page or its redirects (the network
rules are asked about no fetch in that mode, and of each hop only the
`web_fetch` deny is asked), so there that deny changes only who fetches the
page. Ollama fetches a page only under the mode `off` with no such deny. A page the daemon fetches is converted to
markdown by OpenAI4S, not by Ollama. Results from Ollama carry `source: "ollama"`, and
`raw_sha256` / `raw_bytes` describe the Ollama API response. All returned
page prose stays inside the existing untrusted-content screening boundary.
The provider accepts automatic function calls but does not support forcing
`tool_choice`; capability probes request a tool in the prompt and verify the
actual response. No Ollama or OpenAI SDK dependency is added.

在 **自定义 → 模型** 中选择 **Ollama（云端或本地）**。云端配置只需输入
Ollama API key，Base URL 和模型留空时使用 `https://ollama.com/v1` 与
`gemma4:31b`。环境变量配置为 `OPENAI4S_LLM_PROVIDER=ollama` 加
`OLLAMA_API_KEY` 或 `OPENAI4S_OLLAMA_API_KEY`。直连云端使用
`https://ollama.com/api/tags` 中的模型名，与 CLI 的 `gemma4:cloud` 写法不同；
直连无需安装 Ollama 或下载权重。

本地模型需先启动 Ollama 并自行下载，Base URL 使用
`http://127.0.0.1:11434/v1`，模型填写实际安装名，例如 `gemma4:e2b`；
也可使用现有的本地扫描。本地推理不发送云端密钥，未知工具能力在探测成功前
保持保守处理。

要让**任意主模型**使用 Ollama 网页工具，在 **自定义 → 网络 → Ollama 网页工具**
输入一次 API key 并点击**保存密钥**即可。无需切换主模型或设置环境变量；
独立密钥通过 SecretBroker 保存，重启后仍然有效，已有会话的下一次工具调用
也会重新读取。支持替换和移除，界面不会返回已保存的密钥明文。
优先级为：独立保存的密钥 → 当前 Ollama 云端模型的密钥 →
`OPENAI4S_OLLAMA_API_KEY` / `OLLAMA_API_KEY`。移除独立密钥后恢复后两项，
界面会显示实际来源；团队模式下只有管理员可以修改这项实例级配置。
状态跟随当前启用的模型配置，启动后切换也会生效。使用 SecretBroker 环境后端时，
可通过 `OPENAI4S_SECRET_OLLAMA_WEB_OLLAMA_WEB_API_KEY`（或带命名空间的变量）
注入独立凭据，无需数据库设置行，界面显示其来源为环境变量；修改和移除需在环境中完成。
`GET`/`PUT /api/v1/ollama-web/config` 只返回配置状态。
本地服务器及自定义代理的凭据不会转交给 Ollama。Ollama 搜索优先于豆包和
内置引擎，每次最多返回 10 条；鉴权、额度或服务错误直接报告。
Ollama 抓取负责 markdown/text 的 GET，HTML、JSON、HEAD 和自定义
User-Agent 保留直接抓取。目标 URL 与 API 均遵守网络、egress 和 SSRF
检查；服务商内部跳转及原站字节无法由本地确认。因此，出网模式为 `ask`（默认）或
`allowlist` 时，或会话适用 `web_fetch` 或 `request_network_access` 的拒绝规则时
（本对话、本项目或全局的，包括为所有工具写的规则），改由守护进程自己抓取网页，
每一跳重定向都按它检查自己抓取的方式检查：对照 `web_fetch` 的拒绝规则，`ask` 或
`allowlist` 模式下还对照联网规则。出网模式为 `off` 时，没有任何检查会拿
`request_network_access` 的拒绝规则去问这个网页或它的重定向（这个模式下联网规则不问
任何抓取，每一跳只问 `web_fetch` 的拒绝规则），所以那条拒绝规则在这里只改变由谁去抓取。
只有出网模式为 `off` 且没有这样的拒绝规则时，才由 Ollama 抓取网页。守护进程自己抓取的网页由 OpenAI4S 而不是 Ollama 转成 markdown。来自 Ollama 的结果标记 `source: "ollama"`，
哈希与字节数描述 API 响应，全部网页正文进入现有不可信内容筛查。
支持自动函数调用，不支持强制 `tool_choice`；探测通过提示请求工具并校验
实际返回。核心仍为纯标准库。

See [Ollama API compatibility](https://docs.ollama.com/api/openai-compatibility)
and [web search/fetch](https://docs.ollama.com/capabilities/web-search).

### Model resource limits / 模型资源边界

`LLMConfig.total_timeout_s` / `OPENAI4S_LLM_TOTAL_TIMEOUT` defaults to 900 seconds and accepts finite values from 1 to 3600. Each logical call shares one absolute deadline across sends, backoff, headers, body, stream processing, text backpressure and cancelled-call usage draining. `OPENAI4S_LLM_TIMEOUT` remains the network idle limit; each phase uses the smaller idle/remaining budget. Child configurations inherit the duration and each child call starts its own deadline. A blocked system DNS resolver can outlive the owner; it retains its detached-call slot until it returns and cannot start an expired or cancelled connection.

JSON bodies are capped at 32 MiB and error bodies at 64 KiB. SSE limits are 1 MiB per line, 4 MiB per event and 64 MiB total, including heartbeats. Queued text is capped at 1 MiB UTF-8 bytes. Local failures use `llm_deadline_exceeded` or `llm_response_too_large`. Complete provider usage is retained separately from display defaults: missing or invalid counters are unknown, not zero. Auto Mode keeps unknown reservations charged. Existing team-quota-protected call paths record unknown-call counters and refuse further calls under the affected quota window until that window expires; installations without team quotas are unaffected. Stopping a metered call discards its output while draining final usage within the same deadline, attributed once to its original call.

总期限默认 900 秒，仅接受 1–3600 秒的有限值；同一次逻辑调用的发送、退避、响应头、正文、流式处理、文本背压和停止后的计费排空共用一个绝对期限。原网络空闲超时保持独立，各阶段取空闲上限与剩余总时间的较小值。子任务继承期限长度，每次调用独立计时。系统 DNS 若仍阻塞，继续占用遗留调用名额；返回后不会建立已经过期或取消的连接。

### Retries / 重试

A failure is replayed only when it is retryable (HTTP 408/425/429/500/502/503/504, a structured capacity error inside a stream before any output, or a connect, including a TLS handshake the peer dropped, that failed before the request was sent) **and** nothing has reached the caller yet. Two more cases are replayed, each at most once per call: a request that got no byte of a response, not even a status line, within `OPENAI4S_LLM_TIMEOUT`, and a stream that opened and then delivered no event for that whole time. A response that stalls after its first byte is not asked again: the provider has started to answer, and a second request would buy that answer again. The provider may have worked on a request that got no byte back as well, so such an abandoned request is metered as a model call of its own whose usage is unknown, beside the call that answered: the Usage page counts it under `unknown_calls`, and in team mode it writes the meter's unknown rows (`llm_*_unknown` for the agent's own calls) as a call whose usage the provider did not report does. Three settings shape every replay, these two included (`OPENAI4S_LLM_MAX_RETRIES=0` turns them off too); like the timeouts they are read at startup, so restart the daemon after changing them:

| env | default | range | meaning |
|---|---|---|---|
| `OPENAI4S_LLM_MAX_RETRIES` | `2` | integer 0–20 | retries after a failed send (0 disables retrying; a stream refused outright still makes its one compatibility request) |
| `OPENAI4S_LLM_RETRY_BUDGET` | `30` | 0–3600 s | total seconds one logical call may spend waiting between sends |
| `OPENAI4S_LLM_RETRY_MAX_DELAY` | `8` | 1–600 s | ceiling on one computed backoff wait |

A positive server-sent `Retry-After` is honoured exactly: it is never shortened to the per-wait ceiling, because re-sending inside the window the server just named only spends an attempt. On a 429, `Retry-After: 0` (or a date already past) is treated as absent. When it does not fit in the retry budget, or the next wait does not fit in what is left of `OPENAI4S_LLM_TOTAL_TIMEOUT`, the call gives up immediately with the provider's error (`llm_rate_limited` for a 429) instead of sleeping, and the message names the setting that stopped it. Otherwise a 429 waits `U(b/2, b)` with `b = min(RETRY_MAX_DELAY, 4 × 2^(n−1))` seconds — about 2–4 s, then 4–8 s by default — and other failures wait `U(0, min(RETRY_MAX_DELAY, 0.5 × 2^(n−1)))`. Behind a relay with a requests-per-minute limit, `6 / 180 / 60` lets one call ride out a whole minute window. Auto Mode budgets and team quotas reserve one full request per possible send, so a larger `MAX_RETRIES` reserves proportionally more. A per-request attempt limit (including the one-shot compatibility POST) is reported separately from the configured retry limit. For a relay that refuses streaming, set `OPENAI4S_LLM_STREAM=0` to let blocking calls use the full retry policy. The TypeSafe judgment backend keeps its own retry policy.

仅当失败可重试（HTTP 408/425/429/500/502/503/504、尚无输出时的流内结构化容量错误，或请求发出前的连接失败，含对端中断的 TLS 握手）**且**尚未向调用方交付任何内容时才会重发。另有两种情况每次调用各至多重发一次：请求发出后在 `OPENAI4S_LLM_TIMEOUT` 内连一个字节的响应（包括状态行）都没有收到；流已建立，但在这整段时间内没有收到任何事件。响应在第一个字节之后才停住的不会重发：提供方已经开始回答，再发一次只会再买一次同样的回答。提供方也可能处理了那次一个字节都没有返回的请求，所以这样被放弃的请求会和得到回答的那次分开，单独计为一次用量未知的模型调用：用量页把它计入 `unknown_calls`，团队模式下它像提供方没有报告用量的调用一样写入该计量的未知记录（智能体自己的调用是 `llm_*_unknown`）。三项设置决定所有重发方式，这两种也不例外（`OPENAI4S_LLM_MAX_RETRIES=0` 同样会关闭它们）；与超时设置一样在启动时读取，修改后需重启守护进程：`OPENAI4S_LLM_MAX_RETRIES`（默认 2，整数 0–20，发送失败后的重试次数，0 表示不重试；流式请求被直接拒绝时仍会发出那一次兼容请求）、`OPENAI4S_LLM_RETRY_BUDGET`（默认 30，0–3600 秒，一次逻辑调用在各次发送之间累计等待的上限）、`OPENAI4S_LLM_RETRY_MAX_DELAY`（默认 8，1–600 秒，单次计算退避的上限）。服务端给出的正数 `Retry-After` 原样遵守、不会被截短到单次上限（429 上的 `Retry-After: 0` 或已过去的日期视为未给出）；若它超出重试预算，或下一次等待超出 `OPENAI4S_LLM_TOTAL_TIMEOUT` 的剩余时间，调用会立即以供应商错误结束（429 对应 `llm_rate_limited`），而不是先睡到期限，提示中会指明是哪项设置限制了它。其余情况下，429 按 `U(b/2, b)`、`b = min(RETRY_MAX_DELAY, 4 × 2^(n−1))` 秒退避（默认约 2–4 秒、再 4–8 秒），其他失败按 `U(0, min(RETRY_MAX_DELAY, 0.5 × 2^(n−1)))` 退避。使用限制 RPM 的中转或公益服务时，可设为 `6 / 180 / 60`，让一次调用撑过完整的一分钟窗口。Auto Mode 预算与团队配额按每次可能的发送预留一次完整请求，因此 `MAX_RETRIES` 越大预留越多。单次请求的发送上限（包括仅发送一次的兼容 POST）与配置的重试次数上限分别报告。若中转服务拒绝流式响应，可设置 `OPENAI4S_LLM_STREAM=0`，让非流式调用使用完整重试策略。TypeSafe 判定后端保留自己的重试策略。

JSON / 错误体分别上限 32 MiB / 64 KiB；SSE 单行 / 单事件 / 总输入分别为 1 MiB / 4 MiB / 64 MiB，心跳也计入总输入；文本队列最多 1 MiB UTF-8 字节。错误码分别为 `llm_deadline_exceeded` 与 `llm_response_too_large`。原始完整用量独立于显示补零保留，缺失或畸形计量按未知处理。Auto Mode 保留未知预算预留；现有接入团队 token 配额的调用路径记录未知调用，受影响的配额窗口到期前拒绝继续调用。未启用团队配额的安装不受这一配额限制影响。停止后的计费排空仍受原期限限制，晚到用量只记一次且归属原调用。

### Reasoning effort / 推理强度

A session's **Reasoning effort** (session options menu: Default, Low, Medium, High) wins over the instance default `default_reasoning_effort` (Settings → General → Model, `PUT /settings/model-defaults`), which wins over `OPENAI4S_LLM_REASONING_EFFORT`. The choice is sent only where the model's capability entry says it reasons, mapped per wire (`openai4s/llm/reasoning.py`): OpenAI-compatible Chat `reasoning_effort`; Volcengine Ark Low `thinking: {type: disabled}` (GLM ids refuse `disabled` and get `reasoning_effort: "low"`), Medium `reasoning_effort: "medium"` (Doubao refuses `thinking.type: auto`), High `thinking: {type: enabled}`; OpenAI Responses `reasoning.effort`; Anthropic `output_config.effort` (Opus 4.5, Claude 4.6 and later) or a thinking budget of 2k / 8k / 16k tokens (older Claude models; not with a forced tool choice); Gemini 3 `thinkingLevel`, Gemini 2.5 `thinkingBudget`. A local Ollama server, a model not marked as reasoning, or a Claude or Gemini id the mapping cannot place shows the control disabled with the reason, and nothing is sent. The environment variable still reaches only the two wires it always did (Chat and Responses). The automatic Reviewer, memory capture and context summary always ask for the least thinking the wire can lower to (Low where the parameter lowers thinking, nothing on a Claude thinking budget, which would turn thinking on); the agent's own calls keep the session's choice.

会话的 **推理强度**（会话选项菜单：默认、低、中、高）优先于实例默认值 `default_reasoning_effort`（设置 → 通用 → 模型，`PUT /settings/model-defaults`），后者优先于 `OPENAI4S_LLM_REASONING_EFFORT`。只有模型能力表标记为推理模型时才发送，并按协议映射（`openai4s/llm/reasoning.py`）：OpenAI 兼容 Chat 用 `reasoning_effort`；火山方舟的低为 `thinking: {type: disabled}`（GLM 系列拒收 `disabled`，改发 `reasoning_effort: "low"`）、中为 `reasoning_effort: "medium"`（豆包拒收 `thinking.type: auto`）、高为 `thinking: {type: enabled}`；OpenAI Responses 用 `reasoning.effort`；Anthropic 用 `output_config.effort`（Opus 4.5、Claude 4.6 及以后），较早的 Claude 模型用 2k / 8k / 16k token 的思考预算（强制指定工具时不发送）；Gemini 3 用 `thinkingLevel`，Gemini 2.5 用 `thinkingBudget`。本地 Ollama 服务、未标记为推理的模型，或无法确定参数的 Claude / Gemini 模型，会把该选项显示为不可用并说明原因，且不发送任何设置。环境变量仍只作用于它原本生效的两种协议（Chat 与 Responses）。自动审阅、记忆提取和上下文摘要总是请求该协议能调到的最少思考（参数能降低思考时用低；Claude 的思考预算不发送，因为那会打开思考）；智能体自己的调用仍用会话的选择。

### Model defaults / 模型默认值

Settings → General → **Model** shows the instance's model defaults together
(`GET`/`PUT /settings/model-defaults`; writes are admin-only in team mode):
the default model (chosen on the Models page, linked from there), the default
reasoning effort (`default_reasoning_effort`, above), the sub-agent model
(`subagent_model`: the model a delegated sub-agent uses when its task names
none; empty means the main model), the review model (`reviewer_model`; empty
means automatic: H-13, the first saved model with a usable key that is not the
agent's, else the agent's model) and the title model (`title_model`). A session can
override its reasoning effort, sub-agent model and review model from its
options menu.

The title model is a cheaper model on each session's own provider, endpoint
and key, used only to write session titles. `OPENAI4S_TITLE_MODEL` sets it
from the environment; a value saved in Settings wins over the variable, and
with neither the session's own model writes the title.

设置 → 通用 → **模型** 集中显示实例的模型默认值（`GET`/`PUT /settings/model-defaults`；团队模式下仅管理员可写）：默认模型（在「模型」页选择，此处提供链接）、默认推理强度（`default_reasoning_effort`，见上节）、子智能体模型（`subagent_model`：委派的子智能体在任务未指定模型时使用；留空即主模型）、审阅模型（`reviewer_model`；留空即自动：H-13，取「模型」页里第一个密钥可用、且不是智能体所用模型的已保存模型，没有则用智能体的模型）和标题模型（`title_model`）。会话可以在会话选项菜单里覆盖自己的推理强度、子智能体模型和审阅模型。

标题模型是在每个会话自己的服务商、端点和密钥上运行、只用于生成会话标题的更便宜的模型。`OPENAI4S_TITLE_MODEL` 从环境变量设置它；在设置中保存的值优先于该变量，两者都没有时由会话自己的模型生成标题。

### Fallback model / 备用模型

Each saved profile on Settings → Models can name another saved profile as its
fallback ("If it declines or fails"; `PATCH /model-profiles/{id}` with
`fallback_profile_id`, `""` clears it). When a Web turn's model call is
declined for safety (`refusal`, `content_filter`, Gemini `SAFETY` and the
like), stops with an empty reply, or the transport gives up after its own
retries without having streamed anything, the turn continues once on the
fallback for the rest of that turn. The transcript says so in one plain
sentence, the declined reply's tokens are metered, the fallback uses its own
credential (in team mode the member's own key for that provider), and the
fallback's own fallback is never followed. The same call is never retried by
this. The CLI does not switch models.

模型页上每个已保存的配置都可以指定另一个已保存的配置作为备用（「拒答或失败时」；`PATCH /model-profiles/{id}`，字段 `fallback_profile_id`，传 `""` 即清除）。Web 回合中的模型调用因安全原因被拒绝（`refusal`、`content_filter`、Gemini 的 `SAFETY` 等）、返回空回复，或传输层在自身重试后仍失败且尚未输出任何内容时，本轮余下的调用改由备用模型继续一次。对话中会用一句话说明这一点，被拒回复的 token 照常计量，备用模型使用它自己的凭据（团队模式下使用成员自己为该服务商配置的密钥），且不会再跟随备用模型的备用模型。这不会重试同一个调用。CLI 不切换模型。

### Extending the provider catalog

Provider identity, model presets, capabilities, and wire transport are separate.
A deployment or plugin can register another provider over one of the four
shipped wires without editing the chat router:

```python
from openai4s.llm import register_model_preset, register_provider

register_provider(
    "lab_openai",
    wire="openai",
    base_url="http://127.0.0.1:11434/v1",
    model="science-model",
    tool_calling=False,
    context_window_tokens=16_384,
)
register_model_preset(
    "lab_openai",
    "science-model",
    "Local science model",
)
```

Registration is validated, process-local, and limited to the shipped
`openai`, `responses`, `anthropic`, and `gemini` adapters; it cannot load
arbitrary transport code. Use a startup plugin or deployment composition layer
to repeat registrations after restart. `provider_specs()`, `model_presets()`,
and `get_model_capabilities()` expose detached or immutable catalog views.

### Context compaction

Long runs compact automatically: `OPENAI4S_CONTEXT_WINDOW` (`262144`) is the
window used when the model's capability entry does not declare one, and
`OPENAI4S_COMPACTION_TRIGGER_RATIO` (`0.75`) is the fraction of that window
at which older turns are summarized. The summary call asks the model for
`max(8192, OPENAI4S_LLM_MAX_TOKENS)` completion tokens, clamped to the
model's declared output cap; `OPENAI4S_COMPACTION_SUMMARY_MAX_TOKENS` sets it
explicitly. For a self-hosted endpoint that declares no cap (every loopback
or private address does), the request is bounded by the room the window
leaves after the summarized chunk, so a small `context_window_tokens` in a
`register_provider(...)` call is honoured rather than exceeded.

Images the model looks at with `host.view_image` (G-98) count toward that
estimate, and when the trigger is crossed they go first: every image except
the newest message's is dropped from the request (the model reads a note)
before any summary is requested. `OPENAI4S_MODEL_IMAGES_PER_TURN` (`8`) caps
the images one Cell's result can carry to the model, and
`OPENAI4S_MODEL_IMAGES_IN_CONTEXT` (`8`) the images one request carries; an
older one becomes a note. A model without vision support gets a note instead
of pixels, and `host.view_image` says so in its result (`model_sees: false`).

模型通过 `host.view_image` 看的图片（G-98）计入上述估算；越过触发线时先丢弃图片：
除最新一条消息的图片外，其余都从请求中去掉（模型会读到一句说明），然后才会请求摘要。
`OPENAI4S_MODEL_IMAGES_PER_TURN`（默认 `8`）限制一个单元的结果能带给模型的图片数，
`OPENAI4S_MODEL_IMAGES_IN_CONTEXT`（默认 `8`）限制一次请求携带的图片数，更早的图片
变成一句说明。不支持看图的模型收到说明而不是像素，`host.view_image` 的返回值也会这样
说明（`model_sees: false`）。

## Kernel environments (conda)

The core engine stays stdlib-only, and the control `.venv` carries just the optional `science` extra (numpy / pandas / matplotlib / scikit-learn / openpyxl / statsmodels / seaborn). A baseline scientific stack (scipy / seaborn / scikit-learn / biopython / httpx / …, see `CORE_PACKAGES` in [`openai4s/kernel/preinstall.py`](../openai4s/kernel/preinstall.py)) is available on top of that, but **`serve` does not install it**.

Starting the daemon never modifies your Python environment. `serve` only *reports* what is missing — on stderr and via `GET /api/v1/kernel/packages` (`preinstall.phase == "needs_provision"`). Installing is an explicit act:

```bash
openai4s setup            # provision the kernel environments
```

or Settings → Compute → **Install additional packages** in the UI.

This used to be implicit: `serve` resolved ~23 *unpinned* package names against PyPI on a background thread and installed them with `--break-system-packages`. That made booting the daemon mutate the user's interpreter, made two cold starts a week apart produce different environments, and made an offline cold start fail where nobody was looking. Diagnosis and mutation are now separate.

Heavier toolchains live in ready-to-use Conda specs instead, so native dependencies are solved for the user's own macOS or Linux platform rather than copying one machine's build strings. Create the everyday Python + R pair with `./setup.sh --with-kernel-envs` or `openai4s setup --profile standard`. By default `setup` builds managed generations under `<data_dir>/environments` -- the same transaction as `openai4s env apply`: each is verified before it becomes current, the previous one is kept for `openai4s env rollback`, nothing is written into your own conda installation, and a managed environment wins over a conda env of the same name. `--update` (or `./setup.sh --update-kernel-envs`) builds a fresh generation even when the spec is unchanged (packages you installed into the previous one are not carried over; it stays for rollback). `--in-place` keeps the earlier behaviour: ordinary conda envs named python, r, phylo and struct in your conda tool's own envs directory, where `--update` synchronizes an existing one without pruning user-installed packages. `openai4s setup` with no profile builds all four environments. Use `--dry-run` to preview and `--only <name>` for one. Specs live in [`envs/`](../envs):

- **`python`** *(default)* — NumPy / pandas / SciPy / matplotlib / seaborn / Pillow / PDFium / SOCKS, plus scanpy / anndata / Leiden / UMAP / scikit-learn / RDKit / fair-esm.
- **`struct`** — torch + fair-esm + biotite.
- **`phylo`** — MAFFT / IQ-TREE / FastTree / trimAl / BioPython / ete3.
- **`r`** — R 4.5 / tidyverse / data.table / ggplot2 / survival / survminer / lme4 / broom / R Markdown / knitr / jsonlite / Pandoc.

When `OPENAI4S_STAGE1_TRUSTED_DELIVERY=1`, startup also reports the
`standard` profile's exact local readiness. The check compares the 40 direct
Python and 12 direct R dependencies in the shipped manifests with package
metadata from the discovered `python` and `r` environments. It starts no
interpreter, imports no science package, contacts no network, and changes
nothing. A missing/incomplete environment blocks the first routed Code Cell
before a pending environment switch, safety classification, identity/attempt,
or worker exists; an unreadable inventory fails closed as unavailable. Native
control tools and sole structured finalization remain available because they
need no kernel. Approved/resumed scientific plans are checked before their
status transition, while plan drafting remains available. `openai4s run`
applies the same typed check at its first Code Cell; `serve` and `doctor` report
it without installing anything.

The persistent workbench banner and Settings → Compute card show the complete
missing-environment/package list. Remediation remains an explicit, managed
transaction:

```bash
openai4s env plan python r --repair
openai4s env apply python r --repair
```

`plan` is read-only. `apply` builds fresh generations and runs the actual
Python/R interpreter plus the complete direct-package verification before it
atomically moves either environment's `current` pointer. A build or
verification failure leaves the previous pointer unchanged. The UI only copies
these commands; it never runs them automatically.

### One-click managed builds / 一键构建受管环境

The first-run wizard and Settings → Compute can build the managed `python` and `r` environments in the data
directory in the background. Four variables tune that job. `OPENAI4S_AUTO_PROVISION_ENVS=1` starts the build once,
at the first daemon start of a data directory, without the click. `OPENAI4S_ENV_PROVISION=off` is the opposite: the
daemon then starts no build at all — the button is refused with `provision_disabled` and the first-start hook does
nothing — while `openai4s setup` in a terminal keeps working. When no conda-family tool is on `PATH`, the job
downloads the official micromamba release into `<data_dir>/bin/` and runs it only after its SHA-256 matches the value
pinned in the repository; `OPENAI4S_MICROMAMBA=<path>` uses your own binary instead, and `OPENAI4S_NO_BOOTSTRAP=1`
forbids the download (the job then fails with a message that names the missing tool).

首次向导和“设置 → 算力”可以在后台把受管的 `python` 与 `r` 环境构建到数据目录里。有四个变量可以调整这个任务。
`OPENAI4S_AUTO_PROVISION_ENVS=1` 会在一个数据目录第一次启动守护进程时自动开始构建一次，不需要点击。
`OPENAI4S_ENV_PROVISION=off` 则相反：守护进程完全不启动构建（按钮被 `provision_disabled` 拒绝，首次启动的钩子也不做任何事），
终端里的 `openai4s setup` 不受影响。`PATH` 上找不到
conda 系工具时，任务会把官方 micromamba 下载到 `<data_dir>/bin/`，只有 SHA-256 与仓库里钉住的值一致才会运行；
`OPENAI4S_MICROMAMBA=<path>` 改用你自己的可执行文件，`OPENAI4S_NO_BOOTSTRAP=1` 禁止下载（此时任务失败，并说明缺少哪个工具）。

## Ports & data

`OPENAI4S_HOST` (`127.0.0.1`) · `OPENAI4S_PORT` (`8760`) · `OPENAI4S_DATA_DIR` (`~/.openai4s`, holds the SQLite db, artifacts, logs, pidfile). See [Security](security.md) for remote / SSH-tunnel access.

`OPENAI4S_TRUSTED_PROXY_ORIGINS` (empty) is a comma-separated list of exact
external browser origins allowed when a trusted TLS proxy rewrites `Host` to
the loopback upstream. It accepts no wildcards or non-root URL paths (one
trailing slash is normalized). Configuring an `https://` origin also makes
team browser session cookies `Secure`. Setting any trusted proxy origin also
disables the team-mode machine-token `SERVICE_IDENTITY` on the HTTP listener,
because a loopback reverse proxy makes public clients indistinguishable from
the local CLI at the TCP peer boundary. Proxy deployments use a normal admin
login; the local access-token CLI path remains available while this setting is
empty. See
[Team Server](team-server.md#5-reaching-it-from-outside-the-lab).

`OPENAI4S_BASE_PATH` (empty), or `openai4s serve --base-path /bio` — serve the
web UI under a sub-path, for a reverse proxy that publishes the daemon at
`https://host/bio/`. Unset, nothing changes: every page and every URL the
client builds is what it was. Set:

- The daemon takes the prefix off a request path before the Host allowlist,
  the Origin check and the token gate see it, answers `/bio` with a redirect
  to `/bio/`, scopes its cookies to `Path=/bio` and puts the prefix in front
  of its own redirects.
- The pages it serves itself (the workbench and every deep link, `/login`,
  `/replay`, `/signin`, `/ketcher`) name the base in
  `<meta name="openai4s-base" content="/bio">` and carry it in their own
  `src`/`href`/`action` URLs. The workbench builds every API, WebSocket,
  static, Ketcher, preview and address-bar URL from that meta through one
  helper (`frontend/src/base-path.ts`), and the satellite scripts read it the
  same way. Links stored in messages stay `/api/v1/artifacts/...` in the
  database and get the prefix when they are drawn. The bundle loads its own
  chunks, stylesheets and fonts relative to where it was served.
- The proxy must forward the prefix unchanged (the daemon strips it itself;
  a proxy that strips it also works) and pass WebSocket upgrades through: the
  UI's socket is `/bio/api/v1/ws`.

A value that is not plain path segments (`..`, an empty segment, `%`, `?`)
stops the daemon at start. It relaxes no Host or Origin check: a proxy that
rewrites `Host` still needs `OPENAI4S_TRUSTED_PROXY_ORIGINS`, and executable
HTML previews stay off behind a proxy (they need the daemon's other loopback
name; reached directly on `127.0.0.1`, they work under the prefix too). Not
covered: the frozen legacy UI (`OPENAI4S_WEBUI=legacy`) is root-only, and a
web share is served by the relay on its own host, not under this prefix.

```nginx
location /bio/ {
    proxy_pass http://127.0.0.1:8760;          # forwards /bio/... as is
    proxy_http_version 1.1;
    proxy_set_header Upgrade $http_upgrade;    # the /bio/api/v1/ws socket
    proxy_set_header Connection "upgrade";
    proxy_set_header Host 127.0.0.1:8760;      # a loopback Host the daemon allows
}
# with `openai4s serve --base-path /bio` (or OPENAI4S_BASE_PATH=/bio) and
# OPENAI4S_TRUSTED_PROXY_ORIGINS=https://host
```

Without a proxy the prefix works as is: `openai4s serve --base-path /bio`,
then open `http://127.0.0.1:8760/bio/` (the sign-in link `openai4s url` prints
lands there too).

`OPENAI4S_SEED_DEMO` (`0`) — set to `1` to run the bundled example analysis at
startup. **The default changed and the variable's sense reversed.** It used to
default to `1`, and on a fresh data dir that meant the daemon bound its port and
then, on a background thread, started a Python kernel, executed six cells,
called the UniProt and RCSB REST APIs, spawned the bundled MCP connector and
wrote four artifacts — before the user had typed anything. A fresh boot now does
none of that.

The example is still there; it moved behind a button. The dashboard offers *Run
the example analysis* when a session list is empty, and the button posts
`{"confirm": true}` to `POST /api/v1/example/session` (see
[Web app API](webapp-api.md)). Set the variable to `1` on a demo machine that
should come up pre-populated. Either way the seed runs at most once — the two
paths share one seeder.

The Example project's empty session also offers five examples from other
fields (G-29): an acid-base titration curve, Kaplan-Meier survival curves on
the published 6-MP remission data, a damped oscillator, Schelling's
segregation model and an RC filter's frequency response. *Add these examples*
posts to `POST /api/v1/example/disciplines`; each becomes a session whose
cells run on this computer with no model call and no network. A figure needs
matplotlib (the `science` extra); without it each session keeps its computed
table and says why there is no figure. The variable above does not seed them.

`OPENAI4S_MEMORY_AUTO_CAPTURE` (unset) — set to `0` to turn automatic memory
capture off for the whole server (G-125). Memory itself is on unless someone
switches it off in Settings → Memory; automatic capture is on unless the person
(or this variable) turns it off. After a completed turn it makes at most one
small metered model call on the user's message, saves up to three short
durable preferences or facts labelled `auto`, and stops at 20 calls a day.

`OPENAI4S_DEMO_CONNECTOR` (`0`) — set to `1` to offer the bundled demo MCP
server (`example`: echo / now / calc / random_int) in Settings → Connectors and
seed it at startup. It is a developer affordance, so a user's Connectors page
no longer opens on it. With the flag off, startup removes a demo row an earlier
version seeded, but only while it is still exactly the product's seed; a row
you renamed or re-pointed stays. Running the example analysis adds the row it
needs.

`OPENAI4S_TOKEN` — the daemon access token, for CLI subcommands when the token
file under the data dir is not readable by the calling user (a daemon running
under another account). The token lives in `<data_dir>/access-token` on the
host the daemon runs on, and `openai4s url` prints a sign-in link that
includes it. Normally unset: the CLI reads the file.

`OPENAI4S_REQUIRE_TOKEN` — **removed in 0.3.0; ignored.** Up to 0.2.x, `0`
turned the access-token gate off on a loopback bind. That opt-out was granted
for exactly one minor release (decision D1), so the daemon now requires its
token on every bind whatever this variable says; see [Security](security.md)
for what the gate stands in front of.

`OPENAI4S_PROJECT_ROOTS` (unset) — extra directories a project's local source folder may live under, separated by the platform path separator (`:` on macOS/Linux, `;` on Windows), e.g. `/data:/scratch`. Without it, a folder must be inside the home directory, the system temporary directory (`TMPDIR`) or `/tmp` (on macOS, `/tmp` is `/private/tmp`), or a mounted-volume directory (`/Volumes` on macOS; `/media`, `/mnt`, `/run/media` on Linux). Anything else, such as `/` or `/etc`, is refused with `project_folder_outside_roots`, and the error message lists the allowed directories on that computer.

`OPENAI4S_ARTIFACT_CONTENT_FINGERPRINT` (unset) — whether the capture snapshot taken around each Cell also hashes every workspace file of up to 8 MiB instead of trusting its device, inode, size, mtime and ctime. Unset, it hashes only on WSL and on overlayfs; `1` always hashes, `0` never does. **Set it to `1` for a workspace on FAT or exFAT** (a USB stick or SD card) or on any other filesystem whose ctime the kernel does not own: macOS reports a FAT mtime as the ctime, so without the hash a same-size rewrite whose mtime was put back can go uncaptured. `1` also hashes every tracked read for object-level provenance, which on such filesystems happens anyway (see [Architecture](architecture.md)).

`OPENAI4S_NOTEBOOK_REPL` (`off`) — set to `1` to force the web UI's manual Notebook cells (the REPL: arbitrary kernel code from the right panel) on. Without it they follow the switch in Settings → General (Notebook manual cells), which is off by default and, in team mode, only an admin can change; with it set, that switch cannot turn them off. While manual cells are off the Notebook is a read-only execution trace (see [Security](security.md)).

`OPENAI4S_EGRESS` (unset: `ask`) — `ask`, the default, asks on the domain approval card before the agent's `web_fetch` / `web_download` reaches a host outside the allowlist categories switched on in Settings → Network (package indexes, literature, web search, NCBI / NIH, genomics, proteomics and structures, clinical and pharmacology, professional datasets); an unattended run is refused, naming the host and the setting. A Cell's HTTP(S) through the kernel egress proxy to such a host waits on the same card, one card per host per session at a time (H-62); "Allow once" covers the Cell that asked, a wider scope is a standing rule (R1-NET-1). Loopback is never asked about, nothing is hard-blocked for the Host tools and Cell admission is unchanged. `off` checks nothing. `allowlist` applies the host domain allowlist to `web_fetch`, `web_search`, and authorized `host.bash`. In that mode a new Python or R Cell is also admitted only when the kernel sandbox is enforced, its self-test passed, and `network_policy` is `blocked`. Anything else, including a remote kernel, is refused before the Cell runs with `egress_boundary_unavailable`. `off` leaves Cell execution unchanged. Without the variable the mode follows Settings → Network (the `egress_mode` setting, switched while the server runs and read at every request); with it set, that switch is locked and the page says so. See [Security](security.md).

`OPENAI4S_AUTO_REVIEW_DEFAULT` (unset: `on`) — G-102: what the Web Reviewer does after a completed answer when neither the session (session menu → Review → Auto-review) nor the instance (`auto_review_enabled`) has a setting. Unset or `on`, each such answer gets one more model call that checks it against the recorded code, outputs and files, counted in the session's usage; `off` restores the old default. A stored setting always wins. The reviewer uses the session's reviewer model when one is chosen, else the instance's `reviewer_model`, else (H-13) the first saved model in Settings → Models that has a usable key and is not the session's own model, else the session's own model. The review card names the reviewer, and says so when the model that wrote the answer reviewed it. The turn ends with its answer: the card opens then, with what it reads gathered in the turn, and reaches its verdict afterwards, so the next message can be sent meanwhile.

`OPENAI4S_REVIEW_MAX_STEPS` (unset: `4`) / `OPENAI4S_REVIEW_DEADLINE_S` (unset: `180`) — H-7: the Web Reviewer has read-only tools (read any Cell's full source, stdout or stderr by index; list and read this session's text Artifacts and workspace files, with offset and limit; nothing writes, executes or reaches the network). It may use them for at most this many model steps (`0` turns them off: one tool-less call, as before; at most 16) and until this many seconds have passed since it started (at most 1800); then one more call, with tools forbidden, must give the verdict. Every call is streamed and counted in the session's usage.

`SSL_CERT_FILE` / `SSL_CERT_DIR` (unset) — the CA bundle Host-side HTTPS verifies against, read by OpenSSL itself. Unset, the interpreter's default bundle is used; on macOS the roots Apple ships with the system are trusted in addition, because a uv-installed CPython's bundle lags the system store. Setting either variable pins the trust store to exactly that bundle (a corporate proxy's root, for instance) and the macOS addition is skipped. OpenSSL skips a location it cannot load without a word, so the Host checks first: a `SSL_CERT_FILE` that cannot be read as a PEM bundle, or a `SSL_CERT_DIR` entry (a path list, as OpenSSL reads it) that is not a readable directory, is refused with a sentence naming the variable and the path, as for the bundle variables below (R1-NET-14). An empty value names nothing. Verification is never relaxed. Code running in a Python or R Cell is not affected.

`REQUESTS_CA_BUNDLE` / `CURL_CA_BUNDLE` (unset) — read the same way when neither `SSL_CERT_FILE` nor `SSL_CERT_DIR` is set, `REQUESTS_CA_BUNDLE` first, as `requests` reads them (R1-NET-11). The bundle (a PEM file or a hashed directory) is then the whole trust store for Host-side HTTPS. That covers `web_fetch`, `web_download`, web search and the model provider. A value that cannot be read as a bundle is refused, naming the variable. An empty value names nothing and never turns verification off.

`HTTP_PROXY` / `HTTPS_PROXY` / `ALL_PROXY` / `NO_PROXY` (unset, either case) — the proxy the Host's `web_fetch`, `web_download` and `web_search` go through. A scheme with no proxy of its own uses `ALL_PROXY`, as curl and `requests` do (R1-NET-10). The Host speaks HTTP proxies only. A request that a `socks4://` / `socks5://` / `socks5h://` proxy would carry is refused before anything is sent, with a sentence naming the variable. It does not go out directly. A host listed in `NO_PROXY` is reached directly. Code running in a Python or R Cell uses its own client and is not affected.

The model client (the calls to your LLM provider) reads these variables by a different, narrower rule; the two are not one setting. It uses urllib's own proxy discovery: `HTTP_PROXY` / `HTTPS_PROXY` are used as HTTP proxies and `NO_PROXY` sends a host directly, as above, but `ALL_PROXY` is ignored, so a model request goes out directly when only `ALL_PROXY` is set, and a `socks5://` (or other SOCKS) `HTTPS_PROXY` is sent an HTTP `CONNECT` it cannot answer, so the request fails with a connection error rather than a sentence naming the variable. Behind a proxy that only `ALL_PROXY` names, also set `HTTPS_PROXY` to the same `http://` proxy; behind a SOCKS-only proxy, the model client cannot be used. Its trust store is the Host's: `SSL_CERT_FILE` / `SSL_CERT_DIR` and `REQUESTS_CA_BUNDLE` / `CURL_CA_BUNDLE` apply to it as described above, refusal by name included. Pinned by `tests/test_r1_net_model_client_proxies.py`.

**Web search engines.** With an Agent Plan key configured, Doubao Search always answers first. Behind it, `web_search` tries the backup engines in the order set in Settings → Network: Tavily (only with a key), You.com and the built-in keyless engines (DuckDuckGo → Bing → DuckDuckGo lite → Mojeek). All three are on by default; each can be reordered or switched off, but at least one usable engine stays on. A saved Tavily, You.com, SpecStream, TinyFish or SearchApi key can be removed on its row; like switching the engine off, that is refused while the key keeps the last usable engine working, and a key supplied through the server's environment can only be changed there. Saved keys reach every process that searches, `openai4s run` included, not only the daemon. You.com without a key uses the free tier at `api.you.com` (100 searches a day per IP); with a key (`YDC_API_KEY`, the Network tab, or `OPENAI4S_SECRET_SEARCH_YOU_API_KEY` through the env broker) it uses `ydc-index.io`. Both hosts are on the built-in egress allowlist, `ydc-index.io` as an exact host because it receives the key (as is `api.tavily.com`; both keyed engines POST through the same egress, SSRF and no-redirect guards as `web_fetch`). After a 429 from You.com it is skipped for the server's `Retry-After` or an hour, and one You.com request is capped at 5 s. When Doubao's quota or rate limit is spent, the user is asked on an approval card whether to fall back and to which switched-on engine; after that engine the search continues only through engines that carry their own remembered approval, so approving one provider never sends the query to the ones behind it. A remembered answer applies later without asking, and with nobody to ask (a delegated child, a run with no UI, an active Auto Mode run) the search returns the quota error. A rejected Agent Plan key never falls back.

**Parallel (opt-in, keyless).** Enable Parallel in Settings → Network and move
it before the other backup engines, or run `openai4s init --search parallel`.
Then try `host.web_search("Python asyncio TaskGroup documentation")` or ask the
agent to search for that topic. Existing defaults and saved engine switches
stay unchanged; Parallel starts off. Configured Ollama and Doubao still take
priority, including their credential errors and the Doubao quota approval.
Queries go anonymously to `https://mcp.parallel.ai/mcp` using its `web_search`
tool, with an OpenAI4S User-Agent on initialization, notification and search
requests. A session idle for under a minute is reused, so a later search costs
one request. The service documents Fast as its anonymous default;
OpenAI4S does not set paid API search options or expose Parallel fetch tools.
Returned excerpts become ordinary search snippets, capped like the other
engines'. A Parallel error hands over to the next switched-on backup engine, as
Tavily and You.com do, and its reason is kept in the result's note. The network switch,
SSRF checks and egress fence apply to every request; the exact MCP host is in
the built-in Web search allowlist. Existing clients submitting the legacy
engine list remain supported and preserve the saved Parallel on/off choice.

**Parallel（可选、免 key）。** 在设置 → 网络中启用 Parallel 并将其移到其他备用引擎之前，
或运行 `openai4s init --search parallel`。已有默认顺序和保存的开关不变，Parallel 默认关闭；
已配置的 Ollama 和 Doubao 仍优先使用，凭证错误与额度回退审批规则不变。
查询通过 `https://mcp.parallel.ai/mcp` 匿名发送，使用服务默认的 Fast 模式；
返回的摘录作为搜索摘要。网络开关、SSRF 检查和精确主机出口限制适用于每次请求，
请求标明来自 OpenAI4S；空闲不到一分钟的会话会被复用。Parallel 出错时与 Tavily、You.com 一样交给下一个已开启的备用引擎，
错误原因保留在结果的 note 里。

**SpecStream (opt-in, keyed).** Save a SpecStream API key on the SpecStream
row in Settings → Network (or set `SPECSTREAM_API_KEY`, or
`OPENAI4S_SECRET_SEARCH_SPECSTREAM_API_KEY` through the env broker), switch the
engine on and place it in the list. It starts off, and like Tavily it counts as
usable, and is offered on the Doubao quota card, only once a key is set.
Queries are POSTed to `https://api.specstream.ai/v1/web-search` with the key as
a bearer token, through the same egress, SSRF and no-redirect guards as the
other keyed engines; that exact host is on the built-in Web search allowlist.
Results map to the usual title, URL and snippet, capped at 500 characters. A
refused key or spent credit hands over to the next switched-on engine; when no
engine answers, the result's note gives the API's reason, shortened and with
the key removed. Clients that submit an engine list without `specstream` keep
its saved on/off state, and it stays behind the engines that outranked it.

**SpecStream（可选，需要 key）。** 在设置 → 网络的 SpecStream 一行保存 API Key
（或设置 `SPECSTREAM_API_KEY`，或通过环境变量凭证代理设置
`OPENAI4S_SECRET_SEARCH_SPECSTREAM_API_KEY`），打开开关并调整位置。默认关闭；与 Tavily 一样，
只有保存 key 后才算可用，也才会出现在豆包额度回退的审批卡片上。查询以 Bearer key POST 到
`https://api.specstream.ai/v1/web-search`，与其他带 key 的引擎一样经过出口、SSRF 和不跟随重定向的检查，
该精确主机已在内置的 Web search 出口白名单中。结果照常映射为标题、URL 和摘要，摘要截断为 500 个字符。
出错（key 被拒、额度用完）时交给下一个已开启的引擎；所有引擎都没有结果时，结果的 note 写明接口给出的原因
（已截短，并去掉 key）。提交的引擎列表里没有 `specstream` 的旧客户端，会保留它已保存的开关状态，
它也继续排在原先排在它前面的引擎之后。

**TinyFish (opt-in, keyed).** TinySearch is TinyFish's web search API for
agents. Save a TinyFish API key on the TinyFish row in Settings → Network (or
set `TINYFISH_API_KEY`, or `OPENAI4S_SECRET_SEARCH_TINYFISH_API_KEY` through the
env broker), switch the engine on and place it in the list. It starts off, and
like Tavily and SpecStream it counts as usable, and is offered on the Doubao
quota card, only once a key is set. Queries are sent as a GET to
`https://api.search.tinyfish.ai` through `web_fetch`'s guarded path (network
switch, egress, SSRF); the key is bound to that exact host, so no other host
ever receives it, and no redirect is followed. That exact host is on the
built-in Web search allowlist. Requests also carry a fixed
`X-TF-Client-Name: OpenAI4S` header, which holds no user data. No location or
language is sent, so results use TinySearch's US/English default. Queries over
2000 characters, the API's limit, are not sent and go to the next engine.
There is no count parameter; results are cut to the requested number and map
to the usual title, URL and snippet, capped at 500 characters. A refused key
(401), an account without credits (402), a refused request (403) or a rate
limit (429, after the one retry every guarded GET makes when `Retry-After`
is absent or 10 s or less) hands over to the next switched-on engine, and when no engine
answers the result's note names the status, with the key removed. Clients that
submit an engine list without `tinyfish` keep its saved on/off state.

**TinyFish（可选，需要 key）。** TinySearch 是 TinyFish 面向 Agent 的网页搜索 API。在设置 → 网络的
TinyFish 一行保存 API Key（或设置 `TINYFISH_API_KEY`，或通过环境变量凭证代理设置
`OPENAI4S_SECRET_SEARCH_TINYFISH_API_KEY`），打开开关并调整位置。默认关闭；与 Tavily、SpecStream 一样，
只有保存 key 后才算可用，也才会出现在豆包额度回退的审批卡片上。查询以 GET 发送到
`https://api.search.tinyfish.ai`，走 `web_fetch` 的受保护路径（网络开关、出口、SSRF）；key 只绑定到这个精确主机，
不会发给其他主机，也不跟随重定向。该精确主机已在内置的 Web search 出口白名单中。请求还带有固定的
`X-TF-Client-Name: OpenAI4S` 请求头，不含任何用户数据。不发送地区和语言，结果使用 TinySearch 默认的美国/英文。
超过 2000 个字符（接口上限）的查询不会发送，直接交给下一个引擎。接口没有条数参数，结果按请求的条数截取，
照常映射为标题、URL 和摘要，摘要截断为 500 个字符。key 被拒（401）、账户没有额度（402）、请求被拒（403）
或限流（429；所有受保护的 GET 在没有 `Retry-After` 或其不超过 10 秒时会先重试一次）时交给下一个已开启的引擎；所有引擎都没有结果时，结果的 note 写明状态码（已去掉 key）。
提交的引擎列表里没有 `tinyfish` 的旧客户端，会保留它已保存的开关状态。

**SearchApi (opt-in, keyed).** Save a SearchApi API key on the SearchApi row in
Settings → Network (or set `SEARCHAPI_API_KEY`, or
`OPENAI4S_SECRET_SEARCH_SEARCHAPI_API_KEY` through the env broker), switch the
engine on and place it in the list. It starts off, and like the other keyed
engines it counts as usable, and is offered on the Doubao quota card, only once
a key is set. Queries are sent as a GET to
`https://www.searchapi.io/api/v1/search` with `engine=google`
([reference](https://www.searchapi.io/docs/google)) through `web_fetch`'s
guarded path (network switch, egress, SSRF); the key is a bearer token bound to
that exact host, and no redirect is followed. That exact host is on the
built-in Web search allowlist. One page of organic results is requested, cut to
the requested number and mapped to the usual title, URL and snippet, capped at
500 characters; no other field of the reply is passed on, so the inline images
it carries never reach the model. Some links come back as Google redirects
(`google.com/goto?...`). They are kept as they come, and the source site is
added to the title, as in `Title (example.org)`, when the reply names it;
`web_fetch` on such a link may not reach the page. A refused key (401), a rate
limit (429, after the one retry every guarded GET makes when `Retry-After` is
absent or 10 s or less) or a search the API reports as failed hands over to the
next switched-on engine, and when no engine answers the result's note gives the
reason, with the key removed. Clients that submit an engine list without
`searchapi` keep its saved on/off state.

**SearchApi（可选，需要 key）。** 在设置 → 网络的 SearchApi 一行保存 API Key（或设置
`SEARCHAPI_API_KEY`，或通过环境变量凭证代理设置 `OPENAI4S_SECRET_SEARCH_SEARCHAPI_API_KEY`），
打开开关并调整位置。默认关闭；与其他需要 key 的引擎一样，只有保存 key 后才算可用，也才会出现在豆包额度回退的审批卡片上。
查询以 GET 发送到 `https://www.searchapi.io/api/v1/search`，参数为 `engine=google`
（[接口文档](https://www.searchapi.io/docs/google)），走 `web_fetch` 的受保护路径（网络开关、出口、SSRF）；
key 作为 Bearer token 只绑定到这个精确主机，也不跟随重定向。该精确主机已在内置的 Web search 出口白名单中。
只请求一页自然搜索结果，按请求的条数截取，照常映射为标题、URL 和摘要，摘要截断为 500 个字符；响应的其他字段不会传出，
因此其中的内嵌图片不会进入模型。部分链接是 Google 跳转链接（`google.com/goto?...`），会原样保留；响应给出来源网站时，
会把它加到标题后面，例如 `Title (example.org)`。对这类链接使用 `web_fetch` 可能打不开原网页。key 被拒（401）、
限流（429；所有受保护的 GET 在没有 `Retry-After` 或其不超过 10 秒时会先重试一次）或接口报告搜索失败时，交给下一个已开启的引擎；
所有引擎都没有结果时，结果的 note 写明原因（已去掉 key）。提交的引擎列表里没有 `searchapi` 的旧客户端，会保留它已保存的开关状态。

`OPENAI4S_KERNEL_SANDBOX` (`auto`) — `enforce` fails closed when Seatbelt or bubblewrap cannot prove the boundary; `auto` warns and continues unsandboxed; `off` disables the OS boundary. Under `OPENAI4S_EGRESS=allowlist`, Cell admission needs the enforced, self-tested, `network_policy=blocked` posture. `OPENAI4S_KERNEL_ALLOW_RAW_NETWORK=1` reports `raw_allowed` and is refused while allowlist is on.

`OPENAI4S_WEBUI` — unset (the default) serves the committed Vite workbench (`openai4s/server/webui/dist/index.html`) as the SPA shell at `/` and at deep links such as `/projects/{pid}/frames/{fid}`. Set to exactly `legacy` to serve the frozen `webui/index.html` + `app.js` escape hatch. Any other value (including `1` / `next` / `true`) keeps the new UI, so a typo cannot silently fall back. `/static/dist/` is ordinary static files under `WEBUI_DIR` either way. The retired `OPENAI4S_WEBUI_NEXT` name is ignored.

### Event log and long turns / 事件日志与长回合

The daemon writes `<data_dir>/logs/events.log` by default: one JSON line per event (daemon start and stop, each
model-call attempt with its duration and retry or timeout reason, tool errors, approval waits, kernel start and
exit, kernel-proxy decisions), rotated at 5 MiB with three backups. It records ids, durations and reason codes
only, never prompts, message content, commands or secrets. `openai4s logs` reads it; `OPENAI4S_LOG_FILE=0` turns
it off.

A turn that keeps going gets one advisory note asking the model to check whether the request is already satisfied
and to finish with the evidence it has, and a second note at twice the threshold. The thresholds are
`OPENAI4S_TURN_SOFT_BUDGET_CALLS` (default `60` model calls) and `OPENAI4S_TURN_SOFT_BUDGET_INPUT_TOKENS` (default
`1200000`); `0` switches one off. The note never stops a turn.

守护进程默认写 `<data_dir>/logs/events.log`：每个事件一行 JSON（守护进程启动与停止、每次模型调用及其耗时和重试或超时原因、
工具错误、审批等待、内核启动与退出、内核代理的放行决定），5 MiB 轮转并保留三份。它只记录 ID、时长和原因码，不记录提示词、
消息内容、命令或密钥。`openai4s logs` 读取它；`OPENAI4S_LOG_FILE=0` 可以关闭。

一轮持续不结束时，模型会收到一条提示，要求它检查请求是否已经满足并用已有证据收尾；达到两倍阈值时再提示一次。阈值由
`OPENAI4S_TURN_SOFT_BUDGET_CALLS`（默认 `60` 次模型调用）和 `OPENAI4S_TURN_SOFT_BUDGET_INPUT_TOKENS`（默认 `1200000`）
设定，设为 `0` 可关闭其中一个。这条提示不会让回合停止。

## Auto Mode rollout flags

Every rollout flag defaults off. Stage 1 implements trusted delivery, Stage 2
implements the durable Auto Run/configuration/projection foundation, and
Stage 3 implements Scientific Reviewer V2 shadow recording, and Stage 4
implements the review-only completion gate, and Stage 5 implements bounded
auto-fix / re-review, Stage 6 records Permission Guardian shadow assessments,
and Stages 7–12 provide their listed independently gated behavior. No later
flag implicitly enables an earlier one or grants standing authority.

| Config field under `Config.roadmap_features` | Environment variable | Behavior |
| --- | --- | --- |
| `stage1_trusted_delivery` | `OPENAI4S_STAGE1_TRUSTED_DELIVERY` | Implemented opt-in: exact immutable Artifact delivery, same-head capture observations, and standard-profile readiness admission. |
| `stage2_auto_run_storage` | `OPENAI4S_STAGE2_AUTO_RUN_STORAGE` | Implemented opt-in: durable Auto Run/review/finding/repair/permission-assessment records, canonical post-commit events, CAS selection PATCH, and REST/reopen projection. No Reviewer/Repair/Guardian execution. |
| `stage3_scientific_review_shadow` | `OPENAI4S_STAGE3_SCIENTIFIC_REVIEW_SHADOW` | Implemented opt-in: immutable Evidence Snapshot, independent V2 Reviewer, read-only scratch/adapters, and shadow recording that does not gate completion. |
| `stage4_review_completion_gate` | `OPENAI4S_STAGE4_REVIEW_COMPLETION_GATE` | Implemented opt-in: candidate stays provisional until review; pass promotes Verified, issues become completed_with_issues, failures become review_unavailable. Does not start Repair. |
| `stage5_auto_repair` | `OPENAI4S_STAGE5_AUTO_REPAIR` | Implemented opt-in: bounded Repair Agent plus independent re-review. Reviewer stays read-only; Repair cannot self-certify; identical bytes reuse the prior version. |
| `stage6_guardian_shadow` | `OPENAI4S_STAGE6_GUARDIAN_SHADOW` | Implemented opt-in: exact-action Guardian shadow assessment. It does not execute, cannot create standing allow, and fails closed on hash mismatch. |
| `stage7_guardian_enforcement` | `OPENAI4S_STAGE7_GUARDIAN_ENFORCEMENT` | Implemented opt-in: unattended `ask` may `allow_once` only for non-dangerous exact actions. The credential review fence promotes a matching default file `allow` to an audited `ask`; an attached human may decide it, while the headless deterministic policy refuses it before Guardian. Standing allow remains forbidden. |
| `stage8_live_notebook_lineage` | `OPENAI4S_STAGE8_LIVE_NOTEBOOK_LINEAGE` | Implemented opt-in: official live Notebook on the shared kernel generation. Host-side Python/R read→version mapping and Cell write lineage are always on and no longer need this flag. |
| `stage9_artifact_workbench` | `OPENAI4S_STAGE9_ARTIFACT_WORKBENCH` | Implemented opt-in: full-dataset CSV/Parquet paging/sort/filter/profile/export on the server, version diffs (the Compare button only appears with this flag), PDF/HTML locators in the next turn, and real vendored Ketcher 3.7.0. Without it the default table viewer still sorts, filters and shows all columns of the rows it read. |
| `stage10_scientific_connectors` | `OPENAI4S_STAGE10_SCIENTIFIC_CONNECTORS` | ClinVar, PubMed, and ClinicalTrials.gov (pagination, cache, honest errors) are offered **by default** since G-116; set the variable to `0` to take them out. Set to `1` it also turns on the opt-in versioned Artifact provenance of each search; the roadmap flag itself still defaults off. |
| `stage11_durable_remote_compute` | `OPENAI4S_STAGE11_DURABLE_REMOTE_COMPUTE` | Implemented opt-in: the lazily constructed manager rehydrates/reconciles on first remote-compute access without resubmitting, and harvest Artifacts record remote env, input versions, job receipt, and checksums. |
| `stage12_auto_mode_ga` | `OPENAI4S_STAGE12_AUTO_MODE_GA` | Implemented opt-in: GA kill-switch declaration. It does not turn earlier stages on. |

With the flag off (the default), a final completion links the exact version
each Artifact had at the end of that turn,
`/api/v1/artifacts/versions/{version_id}`, so an older answer keeps opening its
own result after a later turn rewrites the file. Only a version whose snapshot
was saved gets that link (checked by presence and size when the message is
composed, not hashed); otherwise the line says the turn's snapshot is
unavailable and links the current file at `/api/v1/artifacts/{artifact_id}`.
The exact route serves only verified snapshot bytes in either posture and never
falls back to the live workspace file. This is not a delivery claim: the
default posture commits no manifest and writes no delivery ledger row. Messages
stored before this change keep their head links.
With `OPENAI4S_STAGE1_TRUSTED_DELIVERY=1`, a final completion links only to
`/api/v1/artifacts/versions/{version_id}` generated by the server URL helper. Artifact
bytes are frozen and verified before their version is claimed; the final
assistant message and delivery manifest commit together before the
link-bearing event is emitted. Repeating the current head's SHA-256 creates a
new scoped capture observation for the producing Cell and lineage, not a fake
version. If snapshot, checksum, relation, or delivery persistence validation
fails, the turn publishes no success link. The delivery event carries a stable
`delivery_id`; REST reopen recovers its already committed message if the socket
event is lost. The delivery ledger does not drive automatic replay; the
ordinary bounded WS sequence buffer may replay it while the turn remains live,
and terminal/restart recovery uses REST. The flag does not enable result
review, repair, Guardian, live Notebook, or any later-stage surface.

With the flag unset or false, the pre-Stage-1 completion and Cell-execution
behavior is preserved. `GET /api/v1/environments/status` still includes a
`standard_profile_readiness` object, but it is the explicit
`enabled:false`/`reason:"feature_disabled"` projection and performs no
discovery.

The product selections live under `Config.auto_mode`:

| Environment variable | Allowed values | Default |
| --- | --- | --- |
| `OPENAI4S_AUTO_MODE` | `0/1`, `false/true`, `no/yes`, `off/on`, `autonomous` | off |
| `OPENAI4S_RESULT_REVIEW_MODE` | `off`, `review_only`, `auto_fix` | `off` |
| `OPENAI4S_APPROVALS_REVIEWER` | `user`, `auto_review` | `user` |

These are closed vocabularies. An unknown or explicitly blank value (including
a misspelled boolean such as `flase`) rejects configuration rather than
becoming truthy. `on`/`autonomous` is one non-contradictory preset: it always
normalizes the effective sub-modes to `auto_fix` + `auto_review`. Explicit
sub-modes apply only while the preset is off.

The preset's frozen ceilings live under `Config.auto_mode.budgets`; an
environment override may tighten but never exceed them. The rolling circuit
window is fixed at 50 so changing its denominator cannot weaken the rate rule:

| Config field | Environment variable | Ceiling |
| --- | --- | ---: |
| `max_review_rounds` | `OPENAI4S_AUTO_MAX_REVIEW_ROUNDS` | 2 attempts per candidate |
| `max_repair_rounds` | `OPENAI4S_AUTO_MAX_REPAIR_ROUNDS` | 2 |
| `repair_turns_per_round` | `OPENAI4S_AUTO_REPAIR_TURNS_PER_ROUND` | 12 |
| `max_extra_cells` | `OPENAI4S_AUTO_MAX_EXTRA_CELLS` | 30 |
| `wall_time_s` | `OPENAI4S_AUTO_WALL_TIME_S` | 900 |
| `extra_token_multiplier` | `OPENAI4S_AUTO_EXTRA_TOKEN_MULTIPLIER` | 1.5 |
| `repeated_finding_limit` | `OPENAI4S_AUTO_REPEATED_FINDING_LIMIT` | 2 |
| `same_action_no_delta_limit` | `OPENAI4S_AUTO_SAME_ACTION_NO_DELTA_LIMIT` | 3 |
| `no_progress_turn_limit` | `OPENAI4S_AUTO_NO_PROGRESS_TURN_LIMIT` | 5 |
| `guardian_timeout_s` | `OPENAI4S_AUTO_GUARDIAN_TIMEOUT_S` | 90 |
| `guardian_consecutive_denial_limit` | `OPENAI4S_AUTO_GUARDIAN_CONSECUTIVE_DENIAL_LIMIT` | 3 |
| `guardian_window_size` | `OPENAI4S_AUTO_GUARDIAN_WINDOW_SIZE` | fixed 50 |
| `guardian_window_denial_limit` | `OPENAI4S_AUTO_GUARDIAN_WINDOW_DENIAL_LIMIT` | 10 |

Stage 2 durable selection precedence is import quarantine
(forces off/user) → explicit frame → explicit project → explicitly configured
deployment → legacy `review:auto:{root}` → built-in defaults. Legacy true maps
only to `review_only`; it can never enable repair or permission automation. An
unset deployment value is distinct from an explicit off for migration. Hard
sandbox, egress, biosecurity, secret/credential, cost, and deterministic
permission policy remains outside and above this precedence order. None is
attributed to Guardian. Its durable reason separately projects policy setup,
budget exhaustion, safe rollback unavailable, unknown external outcome, loop
detection, or a hard/integrity safety boundary; the subsystem name alone never
chooses the terminal label.

Auto Mode is a bounded preset, not full access. With only Stage 2 enabled it is
configuration and durable history only; selecting `autonomous` does not itself
start Reviewer, Repair, or Guardian execution. Those consumers remain behind
their own later-stage flags. The authoritative
budget, state, recovery, and projection meanings are in the
[Auto Mode product contract](auto-mode.md).

## Experimental semantic judgment

Default-off. Early access. Bring your own TypeSafe key. The service is hosted
in the United States. Operator guide:
[Experimental semantic judgment](experimental-judgment.md).

`ExperimentalJudgmentFlags` lives on `Config` as `experimental_judgment`.
Capability fields are tri-state (`bool | None`) via `_strict_env_tristate`:
unset is `None`, the true/false vocabulary matches `_STRICT_TRUE_VALUES` /
`_STRICT_FALSE_VALUES`, and any other spelling (including `flase`) raises
`ValueError`. `Config` snapshots these at construction.

| Config field under `Config.experimental_judgment` | Environment variable | Store setting | Default |
| --- | --- | --- | --- |
| `master` | `OPENAI4S_EXPERIMENTAL_JUDGMENT` | `experimental.judgment.enabled` | off |
| `skill_suggest` | `OPENAI4S_JUDGMENT_SKILL_SUGGEST` | `experimental.judgment.capabilities.skill_suggest` | off |
| `literature_check` | `OPENAI4S_JUDGMENT_LITERATURE` | `experimental.judgment.capabilities.literature_check` | off |
| `text_features` | `OPENAI4S_JUDGMENT_TEXT_FEATURES` | `experimental.judgment.capabilities.text_features` | off |
| `safety_shadow` | `OPENAI4S_JUDGMENT_SAFETY_SHADOW` | `experimental.judgment.capabilities.safety_shadow` | off |
| `task_mode_shadow` | `OPENAI4S_JUDGMENT_TASK_MODE_SHADOW` | `experimental.judgment.capabilities.task_mode_shadow` | off |
| `provider` | `OPENAI4S_JUDGMENT_PROVIDER` | `experimental.judgment.provider` | `typesafe` (`llm` is explicit; never a silent fallback) |
| `model` | `OPENAI4S_JUDGMENT_MODEL` | `experimental.judgment.model` | `jev-1.13.0` (pinned; not `jev-latest`) |
| `timeout_s` | `OPENAI4S_JUDGMENT_TIMEOUT_S` | — | `3.0` seconds (0.1–30) |

Headless key: `OPENAI4S_TYPESAFE_API_KEY`. The UI stores the same secret as
`typesafe_api_key` with scope `judgment` through SecretBroker. It is never
echoed and never copied into the kernel environment.

Kill switch: `OPENAI4S_EXPERIMENTAL_JUDGMENT=0` forces every capability off;
the UI cannot override it. An environment enable treats the operator as
informed and logs a warning; the UI path also requires a current-version
disclosure acknowledgement (`experimental.judgment.disclosure_ack`). Optional
`experimental.judgment.audit_raw_state` (default off) includes raw state in
the named `judgment` audit event. The generic `host_call_log` row for
`judge` always stores the projected arguments; this setting is not a bypass
into that table.

`api.typesafe.ai` is **not** a built-in egress group. In allowlist mode grant
it with `host.request_network_access(domain="api.typesafe.ai")`. Status:
Settings → General → Experimental, `openai4s doctor` (check name `judgment`),
and audit events `judgment` / `judgment_shadow`.

Workbench: Settings → General. REST under `/api/v1/experimental/judgment`
(`GET` status, `PUT` flags/ack/key, `POST …/test` probe).

## Optional Jupyter adapter

The daemon and KernelSpec tooling remain zero-dependency. Install the optional
wire stack only when an external Jupyter client should launch a standalone
OpenAI4S Python/R worker:

```bash
python -m pip install 'ipykernel>=7,<8'
openai4s jupyter describe
openai4s jupyter install
```

`openai4s jupyter export <directory>` writes specs without installing them;
`install --prefix <prefix>` targets `<prefix>/share/jupyter/kernels`. See
[Optional Jupyter compatibility](jupyter.md) for the independent-namespace and
Host-RPC limitations.

## CLI

Every subcommand, in the order a new installation meets them. `openai4s
<command> --help` has the details. In a checkout set up by `./setup.sh` the
command lives in `.venv/bin`; setup.sh links it into `~/.local/bin` when
nothing is there yet (or only a link an earlier run made), so any terminal
with `~/.local/bin` on `PATH` finds it. It never overwrites another file
there: it prints the `export PATH=…` line to use instead, and `--no-link`
skips the link. Without it, run `uv run openai4s …` from that folder, or
`source .venv/bin/activate` first.

```bash
# get started
openai4s init      # guided first-run model configuration (headless-friendly)
openai4s doctor    # can this install do the work? model, runtime, sandbox, disk,
                   # connectors; no daemon needed; exit 0 ok / 1 degraded / 2 failed.
                   # --network: one small request verifies the API key and model, and
                   # each built-in science host gets one HEAD; without it nothing is sent
openai4s serve     # daemon + web UI (foreground; --detached to background,
                   # plus --host/--port/--no-browser, and --base-path /bio behind
                   # a reverse proxy (OPENAI4S_BASE_PATH); the detached parent waits
                   # up to 60s for /health, OPENAI4S_DETACHED_READY_TIMEOUT overrides).
                   # Starts with three lines: sign-in, address, data dir. Notes such
                   # as missing optional packages are doctor's; --verbose (or
                   # OPENAI4S_STARTUP_VERBOSE=1) prints them at startup too
openai4s url       # a sign-in link: single use, 3 minutes, opens a Sign in page
                   # (--token: the long-lived /?token= form for scripts; keep it
                   # out of logs)
openai4s open      # open the running daemon in your browser, signed in (ignores
                   # OPENAI4S_NO_OPEN; prints the link when no browser can start)
openai4s status    # is it up? (plain URL, never the access token; --json for scripts):
                   # version, uptime, sandbox mode and whether it is active, memory,
                   # sessions running a turn, data dir, port
openai4s stop      # stop the daemon; waits up to --timeout (default 30s), --force to SIGKILL
openai4s service install|uninstall|status|print
                   # a user-level launchd agent (macOS) / systemd user unit (Linux):
                   # start at login, restart after a crash (throttled; systemd gives
                   # up after 5 starts an hour), output in <data dir>/logs/service.out;
                   # one unit per data dir; `print` shows it and touches nothing

# work without the web UI
openai4s run "…"   # one task in this terminal, no daemon; stored as a session the web UI shows
openai4s cluster submit|list|cancel|logs|profiles   # batch jobs through the daemon
openai4s share create|update|list|revoke|enable|disable|status|import
                   # read-only session shares through a relay (docs/webshare.md)
openai4s relay serve|gen-token                       # the public share relay, on a VPS

# environments
openai4s setup --profile standard          # build Python + R as managed generations
                                           # under <data dir>/environments
openai4s setup --profile standard --update # a fresh generation from the spec
openai4s setup                             # build all four environments
openai4s setup --in-place                  # ordinary conda envs in your own conda
                                           # (--update there: sync, no pruning)
openai4s env plan|apply|list|rollback|recover
                   # the same envs/*.yml specs as verified generations under the
                   # data dir, with rollback; the agent finds envs made either way
openai4s jupyter describe               # inspect optional bridge availability
openai4s jupyter export ./kernel-specs  # pure-stdlib KernelSpec export
openai4s jupyter install                # install user KernelSpecs

# support and evidence
openai4s logs [-n N] [--follow]      # the daemon's event log (<data dir>/logs/events.log):
                                     # model calls with duration/retries/reason, tool
                                     # errors, approval waits, kernel spawn/exit; --json
openai4s diagnostics -o bundle.zip   # redacted support bundle; its report.json has
                                     # versions, postures, doctor's verdicts, recent runs
openai4s verify-package <file>.openai4s-session.zip   # an exported session's hashes
openai4s inspect-package <file>.openai4s-session.zip  # how that session's run behaved
openai4s benchmark                   # the workflow benchmark against the real subsystems
openai4s update [--check|--apply|--to X.Y.Z] [--force]
                                     # a new release? --apply installs it on a git
                                     # checkout (fast-forward to the tag + uv sync
                                     # --locked) or a pip venv (the exact, digest-pinned
                                     # wheel); checks `openai4s --version` and restores
                                     # the previous version on failure; refuses while a
                                     # session runs (--force); other installs get steps

# team server and lab
openai4s user add|list|disable|reset-password   # team-mode accounts
openai4s lab …     # the simulated OpenMHS lab (`openai4s lab --help`)
```

`openai4s run` exits with a status a script can branch on:

| Exit | Meaning |
|------|---------|
| 0 | The run completed (`stop_reason` is `submitted`). |
| 1 | An unhandled error; a Python traceback is on stderr. |
| 2 | Refused before or at the first Code Cell: a usage error (an empty task, `empty_task`; an invalid `--allow-test-command`, `invalid_allow_test_command`), an explicit `--mode reusable_pipeline\|codebase_change` whose test command nothing can authorize (`code_mode_test_runner_unauthorized`), the standard environment is not ready, the database schema is newer than this build (`future_schema`), or an upgrade of an older database failed and was rolled back (`migration_failed`; the error line names the kept backup). `--json` prints the error and its code on stdout; the two database refusals also keep their `error:` line on stderr. |
| 3 | The run ended without completing: `stop_reason` is `max_turns`, `no_progress`, `cancelled`, or any other value. |
| 4 | The model call failed: no API key (`llm_not_configured`), a key the provider rejected (`llm_auth_failed`), a model or endpoint it does not have (`llm_model_not_found`), a rate limit (`llm_rate_limited`), an endpoint that could not be reached (`llm_unreachable`), or another `llm_*` code. One `error:` line on stderr says what failed and what to check; `--json` prints the error and its code on stdout; `--debug` (or `OPENAI4S_DEBUG=1`) adds the Python traceback. |

`--json` prints the full result, `stop_reason` included, for exit 0 and 3
alike. With `--auto` the status still follows `stop_reason` alone; the review
verdict is `auto_mode.terminal`.

`openai4s init` stores the selected provider/model/base URL in the normal
OpenAI4S settings database. Interactive API-key input is hidden; automation may
pipe one line to `openai4s init --api-key-stdin --non-interactive`. An API key
is never accepted as a command-line value or returned by `--json`, keeping it
out of shell history and structured command output. In the `--json` result
`complete` only says the first-run setup was saved; `needs_api_key` is true
while no key is stored for a provider that needs one (a keyless local endpoint
does not). With stdin not a terminal and no `--non-interactive`, `init` asks
nothing and says so on stderr before it saves the options given and the
provider defaults.

The same command makes one web-search choice. Interactively it asks after the
model; `--search doubao|tavily|you|builtin|parallel` makes it non-interactively, with
`--search-key-stdin` supplying the Agent Plan, Tavily or You.com key (stdin
carries one key per run, so not together with `--api-key-stdin`). `doubao`
stores the Agent Plan key; any other choice moves that engine to the front of
the backup list, and `builtin` keeps only the keyless engines as backups.
Doubao is not a backup: whenever an Agent Plan key is stored (an Ark Agent Plan
model key counts) it is tried before the backups, whichever one is chosen.

**Data directory.** Every command takes `--data-dir PATH`, before or after the
command name (`openai4s --data-dir ~/second serve` and `openai4s status
--data-dir ~/second` are the same instance). It wins over `OPENAI4S_DATA_DIR`
and the `~/.openai4s` default, is applied before the command reads any
configuration, and a relative path is taken from the current directory. A
`serve --detached` child inherits it. Give each instance its own data
directory (and port) when running more than one.

**数据目录。** 每个命令都接受 `--data-dir PATH`，写在命令名前后都可以（`openai4s --data-dir
~/second serve` 与 `openai4s status --data-dir ~/second` 指的是同一个实例）。它优先于
`OPENAI4S_DATA_DIR` 和默认的 `~/.openai4s`，在命令读取任何配置之前生效；相对路径按当前目录解析，
`serve --detached` 启动的子进程会继承它。同时运行多个实例时，给每个实例各自的数据目录（和端口）。

**CLI language.** `openai4s init`, `openai4s doctor` and `openai4s setup` print
their prose in Chinese or English, and so does the grouped `openai4s --help`
overview; the other subcommands are English for now.
`OPENAI4S_LANG` decides when it is set: `zh` (also `zh_CN`, `zh-CN`,
`zh_CN.UTF-8`) or `en`, and any other value means English. Unset, the locale
decides: the first non-empty one of `LC_ALL`, `LC_MESSAGES` and `LANG`, so a
`zh_CN.UTF-8` terminal gets Chinese. No locale, `C`/`POSIX`, or another
language gets English; the variables are only read, nothing asks the
operating system. Only the prose changes: `--json` output (always English,
byte for byte), exit codes, command names, flags, environment variable names,
paths and package names are the same in both languages. Messages another
component raises (an exception, the sandbox's own reason) are printed as
raised.

**CLI 语言。** `openai4s init`、`openai4s doctor` 和 `openai4s setup` 的说明文字可以用中文或
英文输出，分组的 `openai4s --help` 总览也一样；其他子命令暂时仍是英文。设置了 `OPENAI4S_LANG` 时以它为准：`zh`（也接受 `zh_CN`、
`zh-CN`、`zh_CN.UTF-8`）或 `en`，其他值一律按英文。未设置时看系统区域设置：`LC_ALL`、
`LC_MESSAGES`、`LANG` 中第一个非空的那个决定，所以 `zh_CN.UTF-8` 的终端会得到中文；没有区域
设置、`C`/`POSIX` 或其他语言都按英文。这里只读取环境变量，不会去询问操作系统。变的只有说明文字：
`--json` 输出（始终是英文，逐字节不变）、退出码、命令名、参数、环境变量名、路径和包名在两种语言下
都一样。其他组件抛出的消息（异常、沙箱自己给出的原因）按原样输出。

## Platform support

The native runtime is supported on Linux and macOS. The current
persistent-kernel transport, resource accounting, process interruption, and OS
sandbox adapters depend on Unix primitives; installing the wheel with native
Windows Python does not imply that scientific Cell execution is supported
there — the kernel spawn path refuses it outright.

Windows users run the Linux build under WSL2. The release ships
`OpenAI4S-<version>-windows-<arch>.zip`, which is that Linux build plus a
launcher that installs it into WSL2 and opens the Windows browser at the
forwarded port; it is not a native Windows build and does not pretend to be
one. The full matrix, and what actually ships per platform, is
[`platforms.md`](platforms.md).
