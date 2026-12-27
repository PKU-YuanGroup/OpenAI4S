# 远程计算 Host 后端

[English](README.md)

持续演进中的 `host.compute` job 通道，其 Host 侧实现放在这里；专用 remote-science service 用来找到真实 GPU 主机的那份独立注册表也在这里。重活离开本机只有两条路：走发现到的 `byoc:<id>` provider，或者走用户已经配好的 `ssh:<alias>` 连接。本包只做编排与传输，里面没有调度器，没有 GPU 运行时，也没有任何科学模型的实现。

## 在架构中的位置

Python 的 [`host.compute` SDK](../sdk/compute.py) 把每次调用变成一个 `compute_<operation>` Host RPC。[`HostDispatcher`](../host_dispatch.py) 在第一次用到时为 session 建一个 [`ComputeManager`](manager.py)，并把 `ComputeError` 映射成结构化的软失败。native 的 `compute_submit`、`compute_result`、`compute_cancel`、`compute_close` 只暴露这个控制平面里有界的一小块；SDK 那些更丰富的兼容调用最终也落到同一个 manager。

走 `byoc:*` 时，manager 到 `skills/remote-compute-<id>/` 下面找 provider shim，把 job 归档暂存好，再运行受限的 [`openai4s_compute_provider`](../../openai4s_compute_provider) helper，credential 从 stdin 递进去。每次操作都用自己的一个目录与 helper 交换文件，由 `_exchange_dir` 建在守护进程放临时文件的地方。走 `ssh:*` 时，它就是对着用户配置的 alias 调本地的 `ssh`/`scp`。回收下来的文件一律落在已配置数据目录下的 `hpc/<job_id>/`。

dispatcher 可以显式配置 durable resource-admission controller。这样
`submit_job` 就可以接收带有
`cpu_cores`、`gpu_count`、`gpu_memory_gb`、`max_wall_time_ms`、`priority`、
`budget_group` 的 `resource_request`；面向模型的 `compute_submit` 工具不提供这个字段。
manager 先占住 durable compute 行，
再在调用 provider 前预留容量，并在把任务报告成 running 前绑定 provider
receipt。容量不足（`resource_admission_waiting`）或 admission 失败时不会调用
provider，并删除这条 staging 行，所以同一个 idempotency key 可以重试。
确定的 provider 拒绝会释放尚未启动的预留；终态任务会结束已经
启动的 allocation；provider 状态不确定时则保守地保留 allocation，直到任务
有结果，届时从未绑定 receipt 的 allocation 会被释放，与重启后的 reconciliation
一致。没有配置 controller 时，原有 compute 调用保持不变。

## 文件

| 文件 | 职责 |
| --- | --- |
| [`__init__.py`](__init__.py) | 对外只导出 Host 后端要用的两个名字：`ComputeManager` 和结构化的 `ComputeError`。 |
| [`manager.py`](manager.py) | 两条传输路径都在这里。它发现 BYOC 的 provider Skill，路由 `byoc:*` 与 `ssh:*`，并在 session 并发上限达到时拒绝新的提交，暂存输入与 job 模板，并跟踪在跑的 job 和预热的沙箱，负责轮询、取消、关闭与产物回收。由 *agent* 点名的 alias 必须是用户自己交出来过的——注册表里的，或者他自己 `~/.ssh/config` 里的；而且每一条 `ssh`/`scp` argv 都在同一处拼装，所以这道形状检查是结构性的，而不是靠人在每个调用点记着。来自不受控机器的输出会被读干净，免得远端写阻塞，但只保留到一个上限为止：否则一个话多的登录 profile 或者一条 forced command，就能用整个单命令超时窗口逼 daemon 一直分配内存。这样的 profile 和我们自己的脚本打印到同一个流里，所以脚本的每个回答都带标记，归档则跟在写明其大小的一行之后。credential 是按 provider 自己声明的那几个环境变量名挑出来的，而且走 helper 的 stdin 递进去，不进它的环境变量。helper 的环境是从 daemon 环境里按精确名单挑出来的（`_HELPER_ENV_ALLOWLIST`：`PATH`、`HOME`、`USER`、`LOGNAME`、locale 变量和 `TZ`、临时目录、TLS 信任库变量、大小写两种写法的代理变量、docker CLI 的 `DOCKER_*` 设置（包括 content trust，但不包括它的签名口令）、podman 的 `CONTAINER_HOST`，以及它的 credential helper 找到凭据库所需的 session bus、显示、gpg 和 WSL interop 变量），名单之上仍然叠加 helper 自己 `scrub_secret_env` 的规则、provider 声明的 `secret_env` 名字和 kernel 环境的 `name_can_carry_a_secret`；daemon 里的其他变量不管叫什么名字，一律不传。这道过滤在 exec 之前做，而不只是在 helper 进程里做：进程总能读到自己 exec 时的环境块，进程内的清理改变不了它。沙箱自检用的锚点，指向交换目录的临时目录变量，以及 `docker_cli.py` 为需要 Docker 的那个提供方准备的内容，都在过滤之后才加上，而且只给套了边界的那次启动；普通启动、套边界启动、`auto` 的降级分支和 exit 71 之后的重跑，用的都是同一份名单。helper 在自己独立的 session 里启动：在 macOS 上，正是这一点让 profile 里的 process-info 拒绝规则生效，所以它也读不到 daemon 的环境。暂存输入可以不给路径、改点名一个 Artifact `version_id`：manager 只暂存 Host 为该 version 解析出的冻结快照字节，Host 没解析过的 version 直接拒绝；声明的 version 会持久化到 job 行上，之后每一次 result 都带着它们。沙箱 job 是被时限停掉的还是自己失败的，看包装脚本留下的标记，不看退出码；轮询和停止记下的结局相同。ssh 传输则完全不接受暂存输入——要在提交前自己显式上传。 |
| [`docker_cli.py`](docker_cli.py) | `docker` 命令需要、但在 macOS 的边界里看不到的东西，只给随应用发布的 nvidia 提供方。边界藏起了主目录，命令的设置（`~/.docker`）就在里面，命令本身往往也在。所以套了边界的 helper 拿到的 `PATH` 里多了命令真正所在的目录，交换目录里还有一份它自己的设置：当前上下文的名字，以及正在用的那个上下文里连接守护进程要用的部分和 CA 证书。里面没有密码和私钥，旧的上下文文件里可能还有的 Kubernetes 集群的密码也不在内。读用户的文件时按命令自己的规则来，它并不严格；否则 helper 连上的会是和终端里不同的守护进程。helper 一结束，manager 就删掉这份设置，因为 `docker login` 会把密码存在里面；在那之前，内核沙箱和其他 helper 的边界会把它藏起来。上下文有 TLS 文件时，对应的目录即使是空的也会建出来，因为没有它，命令会改用明文连接。能和守护进程说话的，就能让它挂载主目录，所以由 Host 指定是哪个提供方，任何 `provider.json` 都不能自己要求。其他 helper 一律被边界挡在守护进程的套接字之外。Linux 上的边界对这个 helper 也藏起套接字，所以什么都不加。 |
| [`credentials.py`](credentials.py) | G-82：BYOC 提供方在 `provider.json` 里声明的 `secret_env`，可在 设置 → 计算 中通过凭据存储保存（`Store.set_secret_setting`，作用域 `compute`，设置行 `compute_secret_<name>`）。守护进程环境变量中已设置的仍然优先；`collect` 即 `ComputeManager._provider_creds` 经 stdin 通道交给辅助进程的值；`describe` 只报告 `configured` 和 `source`；只能保存提供方声明过的单行密钥。`connectivity_test` 在 `egress.check_url` 之后先不带密钥读取提供方公开的模型列表，再把密钥放在一次只生成一个 token 的对话请求上（NVIDIA：`POST https://integrate.api.nvidia.com/v1/chat/completions`），因为模型列表对任何密钥都返回 200；报告 HTTP 状态，绝不回显密钥。 |
| [`stage11.py`](stage11.py) | Stage 11 产品钩子，经 `OPENAI4S_STAGE11_DURABLE_REMOTE_COMPUTE` 显式开启：开关本身、惰性 manager 构造时对其重新装载的那些 durable job 的首次访问恢复投影，以及把经验证的 manifest——远端环境、输入 version、job receipt、逐文件 checksum——绑定到确切工作区路径的 harvest Artifact provenance receipt。终态 job 的缓存 harvest 再被轮询时刻意不产出 receipt，这里也绝不重新提交任何 job。 |
| [`states.py`](states.py) | 任务状态词表及其转换表，在写入状态时强制执行。`unknown` 有意归为**存活**态：远端操作可能落地也可能没有，所以它会被重新装载并参与调和，而不是被遗忘。终态不会被迟到的探测重新打开——写入同一个状态也不行，因为这次写入带着确立它的那份证据；否则两个都读到 `running` 的轮询者会各自把自己的 manifest 盖到对方头上。 |
| [`manifest.py`](manifest.py) | 一次回收究竟拿到了什么：逐个文件的 `{path, size, sha256}` 加上整份记录的一个摘要，以及把这份记录与任务在 `outputs` 里声明的 glob 对账。声明了却匹配不到任何文件，正是一个退出码为 0 的任务仍然会是 `failed` 的原因——而大小与哈希这一对，是唯一能看出「rc 为 0 但传输被截断」的东西。声明里还可以写 `visibility: hidden` 或 `residency: remote`：两者都不会被算成缺失，而且 stay-remote 的 pattern 是直接不参与传输，不只是在对账时被豁免。 |
| [`registry.py`](registry.py) | 记住有哪些 SSH 主机 alias、默认用哪一台、每台上开通了 `fold`/`score_mutations` 这类 capability 元数据，原子写入 `<data_dir>/remote_compute.json`。native 注册会先探测主机，通过之后才写下验证时间；用旧环境变量 seed 出来的主机则可能一直没验证过。`is_known_alias` 同时是 ssh 传输的授权侧：要么在这里注册过，要么在用户自己的 `~/.ssh/config` 里。每个调用方都传入它所服务的 Config 的数据目录（Settings 路由、远程 GPU 提示，以及供 host 服务使用的 `DataDirRegistry`），所以 run 读取自己的注册表；不传数据目录的调用读取进程默认目录。普通读取不创建目录也不修改权限。旧版 `OPENAI4S_FOLD_SSH` 的初始化仍会写入所选注册表；在支持 POSIX 权限的平台上，每次写入都将数据目录（包括已存在的目录）收紧为仅所有者可访问。它不存 SSH private key，也不存 provider token。 |
| [`safe_archive.py`](safe_archive.py) | 对来自不受控机器的收割结果先枚举后解包——两条传输路径都用它，因为这些字节无论从哪条路回来都得当作攻击者构造的输入。穿越、绝对路径、链接、设备节点与解压炸弹在写出任何字节之前被拒绝，而且拒绝是全有全无的：把一个恶意归档解一半出来，照样是一次沦陷。在本项目支持的 Python 版本上，`tarfile.extractall` 对上述任何一种都不设防。 |

## 子目录

| 目录 | 职责 |
| --- | --- |
| [`templates/`](templates/) | 暂存进 BYOC job 的 shell 模板：运行提交的 command，处理超时与 deadline，并把输出和日志打包好供回收。参见其 [README](templates/README_zh.md)。 |

## 当前生命周期

1. `submit` 校验 provider 家族、检查并发计数，走 `ssh:*` 时还会拒绝用户从未交出来过的目标主机。job 行在真正发起远程调用*之前*就已占位，所以这次提交无论以哪种方式结束，都留下了可供对账的东西。
2. BYOC 提交先用 wrapper、command 和输入拼出 `in.tar.gz`，这样输入读不到时不会花任何钱，也不会留下 job 行；再对这个 manager 记着的那个沙箱调用 helper 的 submit 操作；还没有沙箱，或者它已经被销毁（由本进程里的任何一个 manager：页面的每次请求都会新建一个），就先新建一个。剩余寿命不够这个 job 用的沙箱会先销毁、再换新的（`_destroy_worn_out`）；里面还有 job 没有收取结果，或 provider 没有确认销毁时，则拒绝这次提交。有停止操作或另一个提交正在使用这个沙箱时（`_AT_WORK`），提交会等它结束：停止操作结束时才知道沙箱还在不在；两个 job 如果同时发现沙箱已经不在，就会各自新建一个。等完之后才写入 job 行，所以等待期间被停止或被拒绝的提交什么都不会留下。job 行从一开始就写明这个 job 在沙箱里的目录（`_sandbox_workdir`，即 `/work/<job_id>`），所以不管提交的结果如何，之后都知道该去哪里找它。提交里还列出记录中已经结束的那些 job 的目录（`_done_with`），由 helper 删掉。里面有成果、却还没有人拿到的不在其列（`_unfetched`）：只有另一个 job 能把它取出来。提交里带着容器的绝对到期时刻，连同 harvest margin 与 term grace 一起递过去，wrapper 的看门狗这才真正上膛：以前 Host 侧根本不产出这几个值，容器可能在 job 跑到一半时被回收，结果一并带走。如果 helper 因为沙箱已经不在而拒绝提交（`SANDBOX_GONE_KINDS`），job 会改送到一个新沙箱，除非这个沙箱就是刚为它新建的；不管 provider 的错误怎么写，helper 只在这种情况下使用这几个类别。除 `transient` 之外，helper 给出的任何错误类别都表示 job 没有启动；还没有启动任何东西就失败的，它会标上 `indeterminate: false`。所以遇到其他明确的拒绝时，这一行记为 `failed` 加 `submit_rejected`；但如果沙箱是刚为这个 job 新建的，这一行会保持存活，并写明是哪个沙箱。SSH 提交要等主机上的脚本打印出 `OPENAI4S_READY` 之后才把命令发过去（`_run_capped` 的 `input_after`）。在那之前什么都不可能启动，这一行就记为 `failed` 加 `submit_rejected`。发出之后断线，或迟迟没有得到回答时，这一行以 `unknown` 保持存活，轮询和停止会按主机上 `pgid` 里的号码找到这个 job。外层脚本和停止操作在主机上写下的东西，都放在 `~/.openai4s-jobs/.state/<job_id>/`（`_ssh_own_dir`），不放在 job 的目录里，因为命令可能把前一个 job 的整个目录复制进自己的目录。停止时找不到 `pgid`，就在那里留下 `stopped`。外层脚本在 job 的目录里用 `nohup` 运行 `run.sh`，它先写前一个文件，再看有没有后一个，所以迟到的提交什么都不会启动。`pgid` 写不进去时（例如磁盘满了），它也不启动命令，这次提交会被拒绝。
3. `result` 轮询本 session 拥有的那个确切 job。BYOC 路径上，helper 的 wait 会暂存出 `out.tar.gz`；SSH 路径则在远端自己把工作目录打成归档再拉回来。两者都要过同一个抗恶意输入的解包器，最终落到 `hpc/<job_id>/`。SSH 的工作目录本身仍留在远端，被删掉的只有那份暂存的 tarball。SSH job 进展如何由 `_SSH_PROBE` 查明：记录里的 pid 只有看起来确实是外层脚本时才算数；外层脚本和退出码都没有时，它用与停止操作完全相同的办法（`_SSH_LOOK`）查找 job 的其余进程，所以两者的结论不会互相矛盾。退出码在 `rc` 里，外层脚本最后才写它（`code`）。1.0.4 或更早版本的 job，这些文件在它自己的目录里，名字以点开头，其中的 `.rc` 也可能是命令写的。外层脚本仍会在那里也留一份 `.rc` 和 `.timeout`，供退回这类版本的人使用。`machine` 写着 job 是在哪台机器上启动的。如果连到的是另一台只共用主目录的机器，两者都不下结论（`elsewhere`）。号码会被重复使用。所以外层脚本不在时，记录里的号码，以及 job 其余进程组的号码（停止操作在发信号之前把它们写进 `cancel`），只有在用着它们的进程当中有一个带着 job 目录的痕迹时才算数：在那里工作或写文件，或者环境变量里有它的路径（外层脚本留下的 `_o4s_job`）。如果有进程的 pid 就是这个号码，就只看它一个，因为仍被进程组占用的号码，Linux 不会分给别的进程。看不见或不许读取的进程（例如由 `sudo` 启动的）不会收到信号，停止也不算确认，直到 job 有了退出码。macOS 查不到这些，在那里只要没有进程以这个号码为 pid，号码就算 job 的。BYOC 路径上，helper 只看这个 job 自己在沙箱里的目录。那里没有退出码、以后也不会有的，它在回复里写明缺了什么（`gone`）：job 的进程、它的目录、启动这一步，或者整个沙箱。这一行就此结束（`_without_a_job`），否则它会一直占着并发槽，直到有人取消，而取消会连同旁边的 job 一起结束。沙箱只是停了，或者 provider 不认识它时（`_OUT_OF_REACH`），退出码可能还在里面：沙箱里所有 job 的行都写上这个原因，保持存活。有停止操作正在处理这个沙箱时，这一行也保持存活，由停止操作记下它结束了什么；沙箱是为这个 job 新建的、还没有别的 job 进去过时也一样，因为沙箱在计费，只有停掉这个 job 才会销毁它。没有写明目录的行来自 1.0.4 或更早的版本，那时所有 job 都直接在 `/work` 里运行，每次提交都会清空它。对这样的行，`_doubt` 会查 job 记录，确认那里的东西一定属于这个 job。如果后来有别的 job 送进去过，这一行就以 `failed` 加 `no_exit_code` 结束；如果有一次提交始终没有得到回答，就没有谁说得清，这一行保持存活，并写明这个原因。
4. `cancel` 停掉 SSH job 的全部进程，并确认一个不剩：看远端的进程表，进程表没有显示的进程组再问内核。BYOC job 则终止沙箱。提交时记下的 process group 不等于整个 job：执行 `timeout_seconds` 的 `timeout(1)` 自成一组，命令启动的任何东西也可能如此。两者都会先弄清这个 job 是否早已结束，因为没有东西会去轮询它，在有人询问之前，它那一行一直写着 `running`。如果早已结束，就不会取消它：`_settle` 像 `result` 那样回收它，记下它自己的结局；没有留下退出码的，记为 `failed` 加 `no_exit_code`。文件取不回来时，第一次让这一行保持存活，第二次才放弃文件，那时 SSH 主机已经不再回答也一样（`_stop_on_host`）。`close` 逐个终止每个 job，只有确认之后才标成 `cancelled`；没能确认的仍然算存活、继续占着并发槽，并被点名回报给调用方。又因为 BYOC 的 job 每个 provider 共用一个沙箱，一次确认成功的沙箱终止，不论来自 `cancel` 还是 `close`，都会结束骑在它上面的每一个存活 job——包括调用方从未点过名的那些；销毁之前会逐个询问，已经跑完的按同样的规则先被回收（`_collect_all_ended`）；回收一个可能要几分钟，所以每收完一个就再问一遍其余的；没有得到回答的，等其余的都问过之后再问一次，这样的询问合计最多用掉 `_CANCEL_TIMEOUT_S` 的两倍。沙箱已停止，或 provider 不认识它，因而谁都问不到里面的情形时（`_OutOfReach`），停止操作什么也不了结，只把这一点写进各行（`_refuse_news`）。只有 `cancel` 能了结它们（`_end_out_of_reach`），而且各行必须在它开始之前就已写明：另一个停止操作在此期间写下的，还没有人读过。其中某一个的文件取不回来时，仍会先把其余的回收完，再报告这次停止没有得到确认。子代理的 manager（`delegated`）与父代理在同一个工作区里，所以会在记录中看到别人的 job；它的 `close` 只释放自己租用的沙箱，以及它点名的 job 所在的沙箱。后者里面如果有别的存活 job，或有 job 正送往那里，就什么都不停（`_InUse`）；这一点在即将销毁沙箱时才查问。

## 持久化、审批与成熟度边界

- **job 记录是持久的，预热沙箱 handle 不是。** job 行在提交*之前*就写入，并带上 provider receipt，所以重启后的 manager 会把每个可能仍在占用远端资源的 job 重新装载回来，计入并发计数，并且仍然可以轮询或取消它。`reconcile()` 只上报这些 job，有意不重新提交——一个在途的 job 可能在跑也可能没跑，猜错的代价要么是重复计费，要么是丢结果。仍然只在内存里的是：每个 provider 的预热 byoc 沙箱 handle，所以重启后接不回一个已经预热的容器（但那个容器里正在跑的 job 仍可通过 receipt 恢复）。[`registry.py`](registry.py) 持久化那份专用的 SSH capability 目录。
- **一个 job 一个终态，而且在同一处判定。** `_commit_terminal` 先把终态写进账本，之后内存和任何观察者才被允许相信它，并且不吞异常：compare-and-swap 输掉时会回读那一行、报出真正胜出的状态，其余任何写失败则直接抛出，而不是当成成功回报。那种情况下这一行仍算存活，`reconcile` 会一直把它捞出来——这是偏安全的方向；宣称一个账本从未接受过的成功则不是。
- **重复提交是被拒绝，而不是被悄悄跑两遍。** 如果某个 `idempotency_key` 已经落在本 owner 的某一行上，第二次提交就是一个点名了胜出者的错误；而那些抢在前置检查之后才碰头的并发对，则由 UNIQUE 索引兜住。提交成功的回执——沙箱 id，或者远程 pid/pgid——在内存相信这个 job 干净地跑起来之前就已持久化；写失败会退化成 `unknown`/`submit_indeterminate`，而不是在一行没有回执的记录上报出一个干净的 `running`——那是一个还在计费、却再没有东西叫得出它名字的孤儿。
- **准入绑定 receipt。** `max_wall_time_ms` 会随 request 保存，但不替代 provider 实际执行的 `timeout_seconds` deadline。准入会分别记录等待容量的时间和实际计算时间，不会从 wall time 推算 provider cost。manager 重建时，会把 durable admission 行与已经终止的 compute 行重新对账。
- **没有后台轮询器。** 真正去探测远端并回收产物的是 `result()`，以及一次发现 job 早已结束的停止；既没人轮询、也没人停止的 job 永远不会被回收。ssh 轮询没有得到可用的回答时，不改变任何状态：存活的那一行会写上说明（`_NOT_ASKED`），已有别的说明时除外；主机一旦回答，说明就撤掉。停止没有得到回答时，不算得到确认；打包没有得到回答时，文件会再取一次。`ssh` 的退出状态是 0 也一样，因为代替我们的脚本运行的可能是别的东西。同一个 job 同一时刻只有一个调用方在回收：锁按 job id 划分、在整个进程内有效，因为每个 HTTP 请求都会新建一个 manager。自己负责登记文件的调用方要在放开锁之前登记完，否则，正在等同一个 job 的运行会先结束，把这些文件当成自己的。刷新会把锁一直拿到整个请求处理完（`hold_collected_jobs`）；停止则每回收一个 job 就立刻交出去登记（`register_collected_jobs`），因为之后还要销毁沙箱，那可能要几分钟。
- **session 之间互相看不见对方的 job。** 重新装载、`result`、`cancel` 以及逐 job 的事件流，全都通过同一张按 owner 划定的表来解析，所以属于别的 session 的 job id 与一个根本不存在的 id 无从区分。
- native 的 `compute_submit` 需要审批。对已经授权过的那个确切 job，回收结果、取消和关闭有意不再问第二次。更丰富的直接调用 `compute_ssh`/`compute_scp` 如今同样要求 alias 是用户交出来过的，但它们压根不在 native 审批门里——不能拿 `compute_submit` 的批准当它们的批准。
- **BYOC 的隔离现在由 Host 建立并经过验证，不再靠假定。** manager 用 [`security/byoc_confinement.py`](../security/byoc_confinement.py) 的 OS 边界把 helper 包起来，并把 helper 自己那道探测所要比对的锚值递过去；helper 在读取 credential 之前从内部自查，边界不成立就以 71 退出、什么都不做。`enforce` 在*每一个* op 上都 fail closed，而不只是在 submit；`auto` 则显式地降级成不受限的那种形态。这道边界不包含什么：网络仍然是通的，这是有意的——调 provider 的 REST API 就是 helper 的全部工作。credential 是按声明的环境变量名挑出来的，通过 helper 的 auth 输入传过去；如果 secret 藏在没人声明的变量名里，基于名称的清理就拦不住它。
- SSH 这条 job 路径已经是持久的，也确实按声明去回收产物，但它仍然不是一个调度器。远程工作目录用完不删；判断 deadline 是否触发，靠的是 wrapper 自己写的标记文件加一次挂钟时间校验，而不是从退出码 124 反推——任何命令都可以自己以 124 退出；而这些标记文件所在的目录，job 自己就写得了，所以这个退出状态是防御性的协调信号，不是有证明力的契约。
- 回收下来的字节、SQLite 元数据、远端 provider 的状态、正在跑的科学内核，这几层不在同一个事务里。暂存或回收做了一半，或者进程崩了，都可能让某一层跑到另一层前面。
- native 注册路径会先探测、再写 `verified_at`；旧的 `OPENAI4S_FOLD_SSH` seed 和调用方自己填的元数据则可能从未验证过。解析出一个 capability 并不能证明那台主机此刻还连得上，所以远程服务不可用时，[`host/remote_science.py`](../host/remote_science.py) 必须自己去查，并如实报错。
- provider 发现只认同时带着 `provider.json` 和 `provider.py` 的已安装 Skill 目录。这里没有实现 SLURM、Kubernetes，也没有任何通用的集群调度器。

## 相关文档

- [远程计算](../../docs/compute.md)
- [安全模型](../../docs/security.md)
- [包边界](../../docs/package-architecture.md)
- [Worker runtime](../../openai4s_compute_provider/README_zh.md)
