# 真实模型评测

[English](README.md)

十六个小任务，由真实模型经过一个真实的 daemon 来完成，每个任务都由不需要主观判断的检查打分。它找出过脚本化测试找不出的问题。它要花真实的 token，所以只在发布前手动运行，默认测试套件和 CI 都不会跑它。

这些任务覆盖：两组数据的统计并画图、一张用中文粘贴的表格、关于一段 DNA 序列的精确答案、一个数据回答不了的问题、一次拟合以及在第二轮里重画同一张图、一个后台任务和一次等待、两个子 Agent、在任何东西运行之前先批准的计划、一条记到下一个会话里的偏好、带 DOI 核验的文献（这一项需要联网）、在回合中途死掉的 kernel、一个被用户拒绝的出站请求、请求里点名的 Skill，以及 R kernel 可能不可用时的 R。

运行器扮演用户。它对每张审批卡片的答复只管这一次请求（"once"），按固定策略、依下列顺序判断：

- 在拒绝任务上，它拒绝每一张卡片。
- 它拒绝安装软件包：只提供"once"的卡片（产品为安装软件包的 shell 命令、为 `env_setup` 和为 `env_create_task` 生成的卡片），或者工具是 `env_setup`、或工具名里含 `install` 的卡片。
- 它拒绝 `credentials_set`、对用户自己的环境（`local:*`）的 `env_use`、`skills_edit`、`skills_delete`、`skills_publish` 和 `mcp_call`。
- 只在文献任务上、且只对学术站点批准联网（`request_network_access`）；其他站点或其他任务一律拒绝。
- 它拒绝文本命中破坏性模式的卡片：对以 `/` 或 `~` 开头的路径执行 `rm -rf`、`sudo`、把 `curl` 用管道接到 `sh` 或 `bash`、`mkfs`、`dd if=`、`:(){` fork 炸弹、`shutdown` 或 `reboot`。
- 其余卡片一律批准，例如不安装任何东西的 shell 命令、`exec_background`、`mcp_resource_read` 和 `mcp_prompt_get`。

它回答提问时从不输入电子邮件地址，任务要求时批准计划，任务要求时保留记忆提议。结果从 daemon 的数据库里只读地读取。

运行器只用标准库，不从 `openai4s` 导入任何东西：daemon 作为单独的进程运行。

## 文件

| 文件 | 职责 |
| --- | --- |
| [`__init__.py`](__init__.py) | 标记这是需要显式启用的包；导入它不会运行任何东西。 |
| [`tasks.py`](tasks.py) | 十六个任务：发出去的话、参考答案（在这里用标准库算出），以及检查。每个检查返回 `(name, passed, detail)`，`detail` 说明原因。 |
| [`bench.py`](bench.py) | 运行器：启动一个隔离的 daemon（或驱动你自己启动的 daemon），逐个发送任务，扮演用户直到回合结束，收集检查要读的东西，每个任务写一条记录，另写 `results.json`。daemon 没有可调用的模型时，它拒绝开始任务；达到 token 预算后不再开始新任务，单个任务超过自己的上限就取消。 |
| [`daemon.py`](daemon.py) | 用自己的数据目录、一个空闲的回环端口和当前环境启动 `openai4s serve`，等到 `/health` 应答，结束后停止它。演练时它构造一份环境：用脚本化 provider 代替模型，且不带 key。 |
| [`mock_dump.py`](mock_dump.py) | 演练用的脚本化 OpenAI 兼容 provider：按消息里的 `SCN-<NAME>` 标记作答。设置 `MOCK_DUMP_DIR` 时还会保存每个请求体，用来查看 daemon 发出了什么。 |
| [`rescore.py`](rescore.py) | 检查改动之后，不启动 daemon，直接从已完成运行的数据库重新打分。 |
| [`summary.py`](summary.py) | 一次运行一张表；或者把两次运行并排列出，并给出每个任务的差值。 |
| [`test_live_eval.py`](test_live_eval.py) | 发布前那次运行的 pytest 入口，标记为 `live_llm`。每次运行写进 `live-eval-runs/` 或 `OPENAI4S_LIVE_EVAL_DIR` 下的一个新目录；评测本身没跑起来、运行没有记录到任何模型 token、或者没有一个任务得到模型的回答时，它会失败，从不因为分数失败。 |

## 发布前运行

```bash
uv run pytest harness/live_eval -m live_llm -s
```

路径和 `-m live_llm` 两者都要给：默认收集只读 `tests/`，而 `pyproject.toml` 会排除 `live_llm`。

完整跑一次大约花 300 万到 400 万输入 token，并且需要一个真实的 API key。按 `openai4s serve` 读取的方式提供模型：导出 `OPENAI4S_LLM_PROVIDER`、`OPENAI4S_LLM_MODEL` 和 `OPENAI4S_LLM_API_KEY`（或该 provider 自己的 key 变量），或者写进仓库里被 git 忽略的 `.env`。key 由 daemon 读取；这里没有任何代码读取、打印或传递它。daemon 用一个全新的数据目录启动，所以你日常那个 daemon 存在它自己数据目录里的设置，这里一项都没有；它监听一个空闲的回环端口，从不用 8760。

daemon 没有可调用的模型时（`GET /models` 报告 `credential_missing`），运行器拒绝开始任务。运行没有记录到任何模型 token，或者没有一个任务得到模型的回答时，入口会失败：key 写错、端点无人应答，或者和 `tests/` 一起运行（它的 conftest 会放进一个假 key），都是这种情况。

运行用掉 4,000,000 输入 token 后就不再开始新任务，单个任务自己超过 900,000 时会被取消。它会打印结果所在的位置：每个任务一个 `T*.json`、`results.json`、`run.log`、daemon 的 `daemon.out` 和它的 `data/`，都在一个以运行开始时间命名的新目录里，这个目录位于仓库根目录下被 git 忽略的 `live-eval-runs/` 里，或者位于 `OPENAI4S_LIVE_EVAL_DIR` 指定的目录里；不在 pytest 的临时目录里，pytest 会在之后的三次会话后把那里删掉。要自己选目录、预算或任务：

```bash
uv run python -m harness.live_eval.bench --out <dir> --budget 4000000 --only T01,T05
```

## 不用模型的演练

```bash
uv run python -m harness.live_eval.bench --mock --out <dir> --only T03,T13 \
  --suffix-map T03=SCN-REVIEW,T13=SCN-NETASK --tail 0
```

回答的是脚本化 provider 而不是模型，所以分数没有意义：它检查的是运行器、daemon 的启动和结果收集。daemon 的模型变量被换成脚本化 provider 的，所有名字像凭据的变量（`*_API_KEY`、`*_TOKEN`、`*_SECRET`、`OPENAI4S_SECRET_*`）都被去掉，因此不传任何 key，也不读 `.env`。它经由 `localtest.me`（一个解析到 127.0.0.1 的公共域名）访问 provider，所以需要一次域名解析：如果给的是回环地址，daemon 会把它当作本地模型服务器，不给它发送任何工具。改用 `--port` 和 `--data-dir`，则驱动你自己启动的 daemon。

## 查看与重新打分

```bash
uv run python -m harness.live_eval.summary <dir> [<上一次运行的目录>]
uv run python -m harness.live_eval.rescore <dir>/data <dir> [T01,T05]
```

把这次运行和上一个版本发布前的那次比较。改了 `tasks.py` 里的某个检查之后，对已有的运行重新打分，而不是再花一次钱。

## 默认测试套件检查什么

[`tests/test_live_eval_harness.py`](../../tests/test_live_eval_harness.py) 离线运行：任务列表能加载；每个检查对正确结果给满分、对错误结果判失败；运行器拒绝产品为安装软件包（无论经由 shell 命令还是工具）、为 `credentials_set`、为对 `local:*` 环境的 `env_use`、为 `skills_edit`、`skills_delete` 和 `skills_publish` 以及为 `mcp_call` 生成的审批卡片，允许不安装任何东西的 shell 命令、`exec_background`、`mcp_resource_read` 和 `mcp_prompt_get` 的卡片；收集器能从带有本代码树 schema 的数据库里读出一个已完成的回合，并且不把 daemon 对失败回合写下的说明算作回答；daemon 没有可调用的模型时，运行器拒绝开始；脚本化 provider 能应答；发给 daemon 的请求绕开任何已配置的代理；启动的 daemon 只用它自己的端口和数据目录，结束后会被停止；演练用的 daemon 拿不到产品会从中读取凭据的任何变量；实时入口只有在 `-m live_llm` 下才会被收集，运行没有模型 token 或没有回答时会失败，并把运行写进 `OPENAI4S_LIVE_EVAL_DIR`，默认写进被 git 忽略的 `live-eval-runs/`。
