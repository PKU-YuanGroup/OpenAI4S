# BYOC Worker Runtime

[English](README.md)

包名是历史遗留。这里放的其实是一个只依赖标准库的 **worker runtime**，而不是某个具体的 compute provider。一个 provider 就是 `skills/remote-compute-<id>/provider.py` 下的一层 shim，它实现本包定义的协议，也是整个系统里唯一预期会导入第三方 provider SDK 的地方。这些 shim 共用的东西都在本包：认证、清理环境里的 secret、所有权检查、生命周期操作、暂存、输出上限，以及错误规范化。

## 在架构中的位置

[`ComputeManager`](../openai4s/compute/manager.py) 以 Python 的 isolated 模式启动 [`__main__.py`](__main__.py) 来执行 BYOC 操作。目前走的是 oneshot 路径：请求和回复以文件形式经过一个私有暂存目录，凭据从 stdin 进来，从不放进子进程的环境变量。runtime 只加载一个 provider shim，在操作已有沙箱之前先验证所有权，真正的沙箱创建/执行/枚举/终止行为则交给该 provider。

runtime 还实现了一个长驻的 REPL 模式，用 fd-3 作为控制/认证通道，走的是公共的 Python Cell 协议。这项支持存在归存在，但不能据此认为所有 Host 路径或 UI 都已经端到端接好了常驻的 provider 内核。

## 文件

| 文件 | 职责 |
| --- | --- |
| [`__init__.py`](__init__.py) | 对外的门面。说明本包的契约，并导出 provider 协议、resident、channel 辅助函数、各类上限、错误类别、路径以及清理 secret 的函数。 |
| [`__main__.py`](__main__.py) | 所有 provider 共用的唯一入口。它先做一遍基线的环境清理，再导入 `provider.py`，按精确的文件路径加载 `PROVIDER`，然后启动 oneshot 或 REPL 模式。它加载*本包*时也是按文件位置来的，而不是把上级目录塞进 `sys.path`：包导入会去*列出*它要搜索的那个目录，所以旧写法要求隔离内部能读到上级目录——在源码安装或 editable 安装下那就是仓库根目录，等于把未纳入版本管理的 `.env`、`.git` 递给一个按设计还带着网络的进程。 |
| [`_channel.py`](_channel.py) | 底层传输管道，不认识 provider，也不认识具体操作：带上限的、按换行分帧的 fd-3 ready/event/auth 消息，从 stdin 或 fd-3 读取的认证握手，字节数格式化，以及一个防止 token 被顺手打印出去的 stdout/stderr scrubber。 |
| [`_constants.py`](_constants.py) | 把 resident、控制通道和各个 shim 必须取得一致的数值集中在一处：流与回收的字节上限、空闲超时、暂存目录的名字、work 路径、协议退出码、fd 与行长上限、已识别的凭据命名模式、provider secret 前缀，以及规范化后的错误类别。 |
| [`_protocol.py`](_protocol.py) | `ByocProvider` 与运行中 `ExecResult` 的结构化契约，外加带类型的 `ByocError`。没有可浏览持久存储的 provider，直接不实现那几个可选的浏览方法即可。`sandbox_state` 也是可选的：有了它，因沙箱结束而引起的失败就能与其他失败区分开，由 Host 把下一个 job 送到新沙箱。沙箱已经彻底结束时，原来在里面的 job 由此了结记录；只是停了的，记录保持未结束。provider 如果知道失败的 `create_sandbox` 什么都没有启动，或者已经清掉了它启动的东西，就在抛出的错误上设 `may_have_started = False`。 |
| [`_resident.py`](_resident.py) | 承载 provider 的受限进程：先跑强化 prologue，再进入 oneshot 或 REPL 生命周期。创建、提交、等待/回收、批量探测、对账、tail、浏览/读取、终止都由它处理，一路带着所有者标签检查、有界传输、脱敏、超时期限和结构化回复。每次等待都会说明任务是否被两个时限之一停掉、是哪一个；输入传完之后沙箱已经没有时间运行的任务，不会启动。 |

## 生命周期与信任边界

- 清理 secret 分两阶段：与 provider 无关的基线清理在导入 provider **之前**跑，随后在读取凭据之前，再按 provider 自己声明的前缀清理一遍。这是基于名称的启发式判断；以未被识别的名称保存的 secret 不会被清掉。一个变量被删掉，是因为它的*名字*命中了凭据模式（`*_API_KEY`、`*_TOKEN`、`*_SECRET` 等）或某个基线/provider 前缀——这也正是那两个探测锚值必须活下来的原因：清掉其中一个，留下的不是一个坏掉的变量，而是一道无法验证边界的探测，而它如今是 fail closed 的。
- 凭据是有意交给 `provider.apply_auth` 的，因此 provider shim 就拥有这份凭据所代表的权限。stdout 的 scrubber 只挡意外打印，挡不住一个恶意的 provider。
- isolated 模式（`python -I`）能防止 provider 目录里的同级文件劫持 import，但它不是 OS 沙箱。隔离必须由启动它的 Host 提供，而且必须验证。Host 现在确实提供了一条——来自 [`security/byoc_confinement.py`](../openai4s/security/byoc_confinement.py) 的 Seatbelt 或 bubblewrap——并且只要它真的做了包装，就会同时要求 `expect_confined`：这两件事只有一起做才有意义，光要求自查却不建立边界，只会让 helper 以 71 退出，同时什么也没证明。不受限的那种回退形态有意不提这个要求，`auto` 的降级因此是可见的，而不是致命的。
- 探测检查的不变量在两个平台上都是**文件系统**那一条。macOS 上期望 `listdir($HOME)` 抛出 `PermissionError`。Linux 上比较的是 home 目录的设备号与 Host 递进来的锚值（`OPENAI4S_HOST_HOME_DEV`）：在 bubblewrap 的 `--tmpfs` 下，home 是可读且*空*的，而空 home 本身是合法的，所以"空"不能拿来当判据。原始设计里的网络命名空间比较，如今只作为落后一个版本的 Host 的回退分支保留。探测通过只说明这一条不变量成立，别的什么都不代表——尤其不代表网络被隔离，那是另一项能力，而且没有启用。
- 探测里每一条实际上没能完成检查的路径，现在都返回 **False**。它们过去用 `True`（边界在）来回答"我没能验证"；而这道检查只有在调用方传了 `expect_confined` 时才会被问到，于是那个 `True` 就放任一个不受限的 helper 继续去读凭据、调 provider，同时什么都没证明——正是锚值要防的那种隔离表演，而且是从唯一一条没有测试踩到的路上到达的。`/proc` 不存在不是被隔离的证据；而对一个 PID 1 属于 root 的非特权进程来说，`/proc/1/ns/net` 读不到本来就是常态。
- 沙箱的所有者标签把每个操作绑定到某一个 OpenAI4S 安装实例。所有权对不上时 runtime 直接拒绝；新建的沙箱如果回读不到正确的所有权，runtime 会尽力而为地把它终止掉。
- 请求、回复和压缩包都只经过一个暂存目录，就是启动 runtime 时给出的那一个。请求里写的是别的路径，一律拒绝；目录名不是 Host 起的那种（`STAGE_PREFIX`），也拒绝。这个名字与 1.0.4 用的不同：较新的 Host 还在内存里、磁盘上却换回了 1.0.4 的 helper 时，后者会让所有 job 都直接在 `/work` 里运行，而它只接受以前的名字（`FORMER_STAGE_PREFIX`）。现在的 helper 两种都接受。目录放在哪里由 Host 决定。`create` 会先检查这些，并确认目录可写，然后才申请沙箱。为了防止磁盘在此期间写满，Host 会在 `create` 之前先用空格写好 `sandbox_id` 和 `reply.json`，给两者留出位置；所以 runtime 不会清空它们，只有空格的文件不算 id。传输和日志 tail 都有上限，但从 provider 回收来的字节仍然是不可信内容，需要 Host 侧安全地解包并按 Artifact 处理。
- 提交失败时，只要错误类别不是 `transient`，就说明 job 没有启动。启动那一步只要失败，不论是抛出错误还是退出码非 0，一律报为 `transient`，provider 自己的说法写在消息里，因为 job 仍可能正在运行。`create` 或 `submit` 在发出启动调用之前就失败的（例如联系不上 provider），不论错误类别是什么，回复里都带 `"indeterminate": false`。`create` 在这之后才失败的，如果 provider 设了 `may_have_started = False`，或者 runtime 已经自己终止了这个新沙箱，也是这样。Host 释放被拒 job 的名额、把 job 改送到新沙箱，依据的都是这一点。
- 同一个 provider 的 job 共用一个沙箱，每个 job 在里面有自己的目录。`submit`、`wait` 和 `tail` 用 `workdir` 指明它，它必须直接位于 `/work` 之下。`submit` 还可以用 `clear` 列出要先删掉的目录；删不掉时，job 照样启动。没有 `workdir` 的请求，针对的是直接在 `/work` 里运行的 job，1.0.4 及更早的版本都是这样：要么请求来自原地升级之后还留在内存里的 Host，要么这个 job 就是那时提交的。
- `wait` 没有等到结局时，如果以后也不会有，会在 `gone` 里说明原因：job 的进程一个不剩（`processes`）、它的目录不在而且没有进程在里面工作（`directory`）、从未启动（`launch`），或者沙箱已经结束（`sandbox`）。Host 会据此了结记录，所以只认确切的证据，其余一律当作“还没有结束”。查询根本没有运行起来时两者都不是，报 `transient` 错误。查找 job 时，启动命令可能还在路上，所以会先占住它的位置（`mkdir .launched`），那条启动命令之后就什么也不做。直接在 `/work` 里运行的 job，只能判断它的沙箱是否已经结束。
- `gone` 还可能是 `stopped`：沙箱里什么都没有在运行，但文件还在，有人可以把它重新启动。这时 Host 让记录保持未结束。沙箱重新启动之后，里面没有任何东西能说明它停过，所以由 Host 在下一次 `wait` 里用 `was_stopped` 说明；这时没有退出码的 job，不论在哪个目录里工作，都是进程已经不在（`processes`）。请求里根本没有 `workdir` 这一项的 Host 也不读 `gone`，所以遇到 `stopped` 和 `sandbox` 时，它得到的是错误。
- job 在自己的目录里运行时，`wait` 判断它所依据的标记都带有这个目录的名字：`.phase` 以它结尾，`.launched/` 里的文件名也是。别的标记一律不算，因为命令可能把前一个 job 的整个目录复制进自己的目录。
- 退出码为 0 不能证明数据全部传到了：只是数据流被关闭时，`docker exec` 也这样结束。所以上传之后，沙箱要说明已经解开；中途断掉的回答不算回答；归档的大小要与实际收到的比对。归档没有完整送达、而沙箱里还有原件时，`wait` 以 `transient` 失败，下一次会重新传送。
- `not_found` 表示 provider 不认识这个沙箱，`ownership_mismatch` 表示它属于另一个安装实例。`submit` 得到这两种回答，都说明 job 没有启动，可以改送到新沙箱；上传失败而 `sandbox_state` 说沙箱已经结束时，回答的也是 `not_found`。`wait` 或 `terminate` 得到 `not_found`，却不能证明沙箱已经结束：可能是询问时用的凭据与创建时不同，或者问到了另一个 Docker，而沙箱仍在运行。provider 可能把同样的类别用在别的事情上，例如缺少某个程序；沙箱还在时，这种失败会报为 `transient`，上传时还带 `"indeterminate": false`。
- REPL 空闲超时或认证过期都会让 resident 退出。oneshot 收到信号或遇到协议违规时使用专门的退出码；在可能的情况下，失败会被规范化成有界的 `ByocError` 类别与消息。
- 本 runtime 支持的是一份 provider 契约。它不会让 `host.compute` 变成调度器级别的东西：Host 侧的任务记录如今是持久的，并带着重启后仍能找回沙箱所需的 receipt，但预热沙箱句柄仍然只在内存里，也没有任何后台轮询，provider 与云端本身还会各自出问题。

## 相关文档

- [Compute 后端](../openai4s/compute/README_zh.md)
- [远程计算](../docs/compute.md)
- [安全模型](../docs/security.md)
- [准确命名的 alias](../openai4s_worker_runtime/README_zh.md)
