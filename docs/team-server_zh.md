# 把 OpenAI4S 当实验室服务器跑

[English](team-server.md)

这是多用户模式的运维页：开什么、按什么顺序开、每个开关到底暴露了什么。背后的设计决策在 [`team-server-plan.md`](team-server-plan.md)，这一页讲的是你要做的事。

下面所有东西**默认都是关的**。默认安装就是它一直以来的那个单用户工作台——同样的路由、同样的行为、同样的测试（INV-1）。不会因为你升级了就发生任何变化。

## 1. 打开团队模式

```bash
export OPENAI4S_TEAM_MODE=1
openai4s serve
```

打开后，浏览器入口是 `/login`，没有会话 cookie 就什么都不答。第一个账号在机器本地建：

```bash
openai4s user add alice --role admin
```

它会打印一次自动生成的 16 位密码。自己指定的密码（`--password-stdin`、管理员路由、邀请）至少 8 个字符。账号不论团队模式开没开都能建，但只有 daemon 以 `OPENAI4S_TEAM_MODE=1` 运行时才能用它登录；`user add` 会说明当前是哪种情况。

loopback CLI 按决策 D2 等同管理员——能读到宿主上 access-token 文件的人本来就拥有这台机器——它的动作以 `cli` 记账，而不是冒充某个真人账号。

`openai4s user disable <name>` 会让该账号在所有地方下线（在终端里会先确认；`--yes` 跳过确认），`openai4s user enable <name>` 撤销停用（HTTP 上是 `POST /api/v1/team/users/{id}/disable` 与 `/enable`）；管理员也可以在用户菜单的「团队管理」面板里添加、停用、启用账号和重置密码。最后一个启用中的管理员不能被停用。停用还会删除该账号的个人 LLM key——凭据不应比看管它的账号活得更久——所以 `enable` 之后需要由本人重新填写。

**绑定地址仍然是安全边界。** 团队模式加的是账号，不是"可以暴露"。放在终结 TLS 的反向代理后面，或者走 SSH——见 [`security.md`](security.md)。明文 HTTP 上的口令，就是这张网上的口令。

## 2. 项目、可见性与配额

会话属于创建它的人，可选地属于某个项目。`project` 可见性意味着项目成员可读，`private` 意味着只有属主。没有项目的会话按构造即为 private；完全没有归属行的会话——团队模式之前的历史、CLI 直跑、demo 播种——则是仅管理员可见。最后这条是刻意的 fail-closed：「我们不知道这是谁的」绝不能解析成「大家的」。

管理员读一个 private 会话会往审计日志写一行 `admin_read_private`。这就是管理员权限的全部代价，而且是**每次查看**一行而不是每个会话一行。

读权限不等于命名空间控制权。对于项目内可见的会话，所有改变 frame 状态的操作都仅限会话属主或管理员：turn 与 review、权限决定、plan、annotation 与 Artifact、分享、checkpoint、分支激活/Revert/恢复、删除，以及 Notebook 执行和生命周期控制。D4 可见性切换特意更严格：只有属主（不包括管理员）能决定是否让自己的 Session 在项目内可读。以 POST 表达的 Revert preview 仍是读取。按资源 id 写入，以及在 body 中指定会话的上传和 DataPro 检索结果保存，也继承同一属主规则，因此改变 URL 形状不能把项目可见性变成写权限。body 不指定会话时改按项目检查，DataPro 检索结果这时存进共享的 `default` 项目：成员可以写进自己可以新建会话的项目；`default` 平时对所有成员开放，管理员给它指定成员后，只有名单里的人和在其中拥有会话的人可以写。访客兑换 `default` 的邀请后也算在名单里，同样会让其他人不能再写，直到管理员把这位访客移出该项目。其他项目不论是否存在都回答 404。annotation 只能加在作者看得到的会话里的文件上。释放交互式算力分配同样仅限属主或管理员；请求交互式算力更严格——仅管理员可做——因为调度器使用的是 daemon 身份与站点凭据。通过全局或 frame-scoped kernel 路由安装包也仅管理员可做：即使 frame 属于调用者，两条路由改动的都是实例共享的运行环境。

这条分界由两个不同的谓词实现，而把其中一个错当成另一个是反复出现的误读。`_team_scope_guard` 决定**读**：它按路径匹配 `/frames/{id}/...` 与 `/artifacts/{id}/...`，在 handler 之前执行，会话对调用者不可见就返回 404。`_team_require_session_control` 决定**属主级改动**，并且刻意不出现在读路由上——把它加到某条读路由上不是加固，而是撤销本节所授予的项目内读权限。机制本身、唯一一条排在守卫之前分发的路由，以及钉住这两点的测试，都在 `docs/security.md`。

配额按用户或项目、按种类、按窗口设置：

```bash
curl -X POST .../api/v1/team/quotas -d '{"scope":"user","scope_id":"...",
  "kind":"llm_output_tokens","limit_amount":2000000,"window":"month"}'
```

只有存在真实执行点的 kind 才允许设置。一个没人查的限额比没有限额更糟，因为总会有人按它做计划。

守护进程无法计量的回复会记为 `llm_*_unknown` 标记，只要窗口内存在这样的标记，
配额检查就会拒绝：无法统计的花费不等于可以忽略的花费。管理员查清标记出现的原因后
可以清除它们。已计量的用量记录保持只追加，数值上限随即重新生效。清除标记与写入
`usage_unknown_cleared` 审计记录在同一事务中提交；审计失败会保留标记和配额拒绝状态：

```bash
curl -X POST .../api/v1/team/quotas/unknown/clear -d '{"scope":"user",
  "scope_id":"...","kind":"llm_input_tokens","window":"month"}'
```

## 2b. 文件区

`OPENAI4S_DATA_ROOTS` 是冒号分隔的目录白名单，而 D8 说了三种根：**只读的 datasets 区**、项目区、以及**个人 scratch**。策略就写在同一个值里：

```bash
export OPENAI4S_DATA_ROOTS=/lab/datasets=ro:/lab/scratch
```

`=ro` 让一个根对所有人只读，管理员也不例外——只读根的意义就在于每个分析都在读的参考数据不能漂。可写的根有一个固定的命名空间：每位成员的上传落在 `<root>/users/<用户名>/`，由身份算出而绝不来自请求；别人的 `users/<name>/` 不可读——共享区仍然共享，scratch 是个人的。这是固定命名空间而不是猜测，于是"这是不是别的成员的区域"是一个关于路径的问题，而不是"叫 `alice` 的目录是人还是数据集"的问题。

路由是 `GET /api/v1/files`（列目录）、`GET /api/v1/files/download` 与 `POST /api/v1/files/upload`；只要配置了根，团队模式关闭时同样可用。未配置根时，裸列表返回 `200 {"roots": [], "configured": false}`——工作台每次加载都会问它，以决定是否显示团队文件——而带 `?path=` 的列目录、下载与上传返回 `404 {"code": "no_data_roots"}`。

本机 Python/R Cell 会在 `open(2)` 层执行同一套属主边界，而不只依赖 HTTP/Host
API。OS 沙箱会隐藏整个 daemon 数据目录、可写 data root 中其他成员的
`users/<name>`，以及 sibling 或旧版遗留的 kernel 临时目录；只把当前工作区和
本 Cell 的私有临时目录开放写入，并精确只读开放本会话需要的 runtime、已授权
Skill sidecar、属主个人区和按会话划分且校验过的 Artifact 输入缓存。若
Seatbelt/bubblewrap 无法建立并通过自测，Cell 即使在
`OPENAI4S_KERNEL_SANDBOX=auto` 下也会被拒绝；`off` 同样会拒绝。第一步就是
`exec_background` 也走这套策略。

不要把 `OPENAI4S_DATA_ROOTS` 放进系统 canonical 临时目录，也不要让两者互相
包含：团队模式会拒绝这种重叠，因为重新开放共享数据也会同时开放嵌套的个人区。
请使用持久化的实验室路径。这套策略隔离的是 OpenAI4S 管理的会话与个人数据，
不是同一 Unix UID 下的通用敌对主机沙箱；daemon 账号 home 中其他普通文件仍可能
被 Cell 读取。成员彼此不可信时，必须使用不同 OS 身份或容器/VM。

## 2c. 只有管理员能做的事

团队模式加的是账号，并不会把每一个 daemon 级的面都变成按人的。有些事是**对着整个实例**做的，那就是运维的事，无论谁登录了：

- 写实例配置——LLM 提供方、它的端点与凭据、模型 profile、默认模型。改一下 `llm_base_url`，全员的流量就指向了写的人选的主机。选择**自己的**会话跑在管理员*已保存*的哪个 profile 上则不算实例配置：composer 的选择框会改绑当前打开的会话（`POST /frames/{id}/model-binding {model_id}`），会话所有者或管理员可以这样做，其他成员不行（`403 owner_only`）；同一个选择框的 `PUT /models/default` 仍只有管理员能做，所以成员的切换既不会改默认值，也不会动别人的会话；
- 旧的 compute-job 运行器（`/compute/jobs`），它以 daemon 自己的 uid 执行 `bash -c <command>`——读也不给，因为一条作业行就是某个人敲下的命令；
- 读取 daemon 所在账号的 SSH 主机（`GET /compute/ssh-aliases`、`GET /compute/remote`）。两者的答案都来自该账号的 `~/.ssh/config`——运维者写在里面的每一个 `Host` 别名，无论是否注册给了 OpenAI4S——后者还会以 daemon 身份逐个 SSH 探测已注册的主机。成员的「设置 → 计算」只显示本机内核环境的只读信息；
- 向任一内置 backend 提交批处理作业（`POST /orchestration/jobs`）。`local` 以 daemon 身份、在 kernel 沙箱之外执行 argv；`cluster` 则用 daemon 的 Unix 身份和站点凭据调用调度器。OpenAI4S 没有经过鉴权的“浏览器成员 → 调度器账号”映射，因此两种 backend 都不能当作该成员自己的执行身份；
- 为会话请求交互式集群放置（`POST /sessions/{id}/compute`），它调用的是同一套 daemon 管理的调度器身份。会话属主可以释放一份已有的分配，但只有管理员可以请求分配；
- 注册远程算力、通过 `/kernel/install` 或 `/frames/{fid}/kernel/install` 往所有内核共用的 venv 里装包、配置携带组凭据的连接器、往每位成员的 agent 都会加载的目录里发布 skill、重置常设权限规则，以及创建**全局**权限规则（成员可以为自己的会话、或自己参与的项目建规则）。

同样的区分也适用于 Cell 内部。`host.skills.edit`、`publish`、`delete` 和
`rollback` 会改写之后的会话将执行的指令或 Python sidecar，因此在团队模式下，
即使调用者已加入当前 project，这些 Host 写操作也要求管理员。`skills_edit`
默认也从静默放行改为询问。这不取消成员主动调用的 HTTP project 控制：成员仍可回滚到
启用历史能证明由 Web 创作、且仅含配方的版本；重新启用含 `kernel.py` 的版本或
来源无法确认的旧 Host 历史需要管理员。

访客（邀请得来的账号，或 `openai4s user add --role guest`）没有工作台：打开任何页面都会进入只读回放页（`/replay`；会话链接直接打开那个会话），页面列出访客受邀项目里所有项目可见的会话。

成员保留 UI 需要的每一项读取。完整清单在 `openai4s/server/team_policy.py`；不在其上的路由就是成员的。

## 3. 集群会话（可选）

会话要能跑在调度器上，必须先满足两件事：站点被描述过，且 daemon 接受 worker 拨回。

**描述站点**：写 `<data_dir>/cluster.toml`。profile 是用户唯一能看到的词汇——它们各自映射到的队列与服务等级只留在这个文件里（决策 D5、INV-2）：

```toml
job_name_prefix = "openai4s"

[profiles.cpu-interactive]
cpus = 8
memory_mb = 32768
walltime_s = 14400
partition = "compute"          # 永不离开这个文件

[profiles.gpu-interactive]
cpus = 16
memory_mb = 131072
gpus = 1
walltime_s = 14400
partition = "gpu"
qos = "interactive"
```

**接受 worker**：给出一个计算节点够得着的地址：

```bash
export OPENAI4S_WORKER_LISTEN=0.0.0.0:8761      # worker 拨进来的地方
export OPENAI4S_WORKER_ADVERTISE=head01.lab     # 告诉它们去拨哪里
```

`OPENAI4S_WORKER_LISTEN` 是监听器开关本身。默认不开，因为在每一台永远不会跑集群作业的笔记本上开一个监听器，是攻击面而不是便利。凡是绑定地址不是计算节点解析得了的名字，就要设 `OPENAI4S_WORKER_ADVERTISE`——绑 `0.0.0.0` 是"从哪儿都收"的写法，而 `0.0.0.0` 不是任何东西拨得过去的地方。

保护那个端口的是 bootstrap 凭据，不是网络。worker 出示的是对 `(allocation, epoch, rank, expires, nonce)` 的 HMAC，用每 daemon 一份的密钥签名；网关在交换任何一个协议字节**之前**就校验并烧掉它——这条 socket 承载 Host RPC，先服务后检查的监听器，在"后"的那段时间里就是一个远程执行面。拒绝只说 "refused"：过期、重放、伪造之间的差别，对猜的人就是一个 oracle。

凭据以 `0600` 文件传递，只把路径告诉调度器（INV-9）。作业的环境，任何能向调度器查询该作业的人都读得到，所以提交环境会直接拒绝凭据形状的变量名。

**该通道本身是明文的，所以这个端口只能放在可信网络上。** 凭据只把 *worker* 向 daemon 认证一次；它不把 daemon 向 worker 认证，握手之后也不加密、不做完整性保护——而同一个 socket 上接下来跑的正是 kernel 协议和 Host RPC：被执行的代码、它的输出、以及 `host.*` 调用的结果。因此集群网络上的中间人既能读到这些帧，也能在 worker 外拨时冒充 daemon。请把监听放在不存在这种中间人的网络上，或者做隧道。把 `0.0.0.0:8761` 理解为"计算节点可达"，而不是"可以安全暴露"；这个 socket 的服务端认证 TLS 尚未实现。

关于同一个端口的两条边界：同时处于握手中的连接最多 `MAX_PENDING_HANDSHAKES`（64）个，多余的立即关闭——因为线程是在校验凭据*之前*就分配的；握手超时是*总*时限，所以逐字节拖延的对端无法长期占住一个槽位。

### 租约

集群会话占着真资源，所以它有两个时钟：闲置 TTL（默认 2 小时）与最大生命期（默认 48 小时）。**worker 活着不等于用户在场**——内核健康、socket 连着的会话，只要没人在里面跑过东西就是闲置的，而且仍占着别人在排队等的东西。只有用户的执行，或显式续期，才续租约。

是哪个时钟到点，决定了告诉用户什么：`SESSION_IDLE_TIMEOUT` 意思是"回来它还在"；`SESSION_MAX_LIFETIME_EXCEEDED` 意思是"这一个到此为止，做什么都没用"。

### 节点挂掉的时候

恢复策略是 `WORKSPACE_ONLY`，而且明说。文件活下来是因为它们本来就在共享文件系统上；内核的内存活不下来——变量、import、三个 cell 之前有人设的随机种子。会话在新的 epoch 上继续，界面升起 `KERNEL_STATE_LOST` 横幅，因为悄悄重连之后产出的结果，看起来和那个已经丢掉的会话产出的结果一模一样（INV-11）。

`CHECKPOINT` 被声明且以 `501` 拒绝。真正实现它需要进程级快照，且集群也得支持；做一半会恢复一部分状态、悄悄丢掉其余——那是三种可能行为里最糟的一种。

## 4. 个人 LLM 密钥（可选）

成员可以经 `PUT /api/v1/auth/me/llm-key` 按 provider 提供自己的凭据。密钥进的是与其他凭据同一个 secret broker，数据库只留引用。没配置就是回落，所以什么都不设的成员照旧用组里的 key。

配置了却读不出来的密钥会**拒绝该轮**而不是回落。用户明确要求用自己的凭据，悄悄记到组里是一个他没有做过的决定。

**成员的密钥只发往其 provider 自己的端点。** 它是按 provider 名存的，所以它被录入时所针对的唯一端点，就是这个名字所指的那个：provider 注册表给它的 base URL（`chatgpt` 是 OpenAI 的，`claude` 是 Anthropic 的，自定义注册的 provider 就是它注册的那个）。只有当会话的配置——它被 pin 到的那个 profile，未 pin 时则是实例配置——把请求经 https 发到那里、且目标主机不是本地主机时，才会使用它。否则它会被**扣下不用**，而不是拒绝该轮：

| 会话的配置发往 | 实际发出的凭据 |
|---|---|
| provider 自己的端点（任何一种写法） | 成员自己的密钥 |
| 本地服务器——loopback、私有、link-local 或 `.local`，无论是否免密钥 | profile 自己的密钥或者不带；绝不是成员的 |
| 任何其他端点——管理员的代理、`OPENAI4S_<PROVIDER>_BASE_URL` 指向的网关、同一厂商的其他区域或路径 | 该配置自己的凭据 |
| 明文 http 端点，或注册表不认识的 provider | 该配置自己的凭据 |

扣下不用，意味着这一轮与一个没有自己密钥的成员完全一样地运行，且无论如何都计入该成员的配额。对管理员配置的代理而言这是有意的选择：成员从未要求把密钥发给它；若改为拒绝，管理员搭的每一个代理或本地模型，都会恰好让那些填了密钥的成员无法使用。在这里被扣下的密钥根本不会被读取，所以一个坏掉的密钥只会拒绝那些它本来真会被发出的轮次。

会话的 **Reviewer** 遵循同一规则。它的模型是按会话设置的。选中的 profile 会解析自己的端点；URL 为空时使用该 provider 的环境配置或默认端点。换到另一端点时使用目标 profile 的凭据；保留免密钥本地端点时不会从环境重新填入云端密钥。只有确定 Reviewer 的最终端点之后才选择成员密钥，适用与 agent 相同的范围检查及不可读密钥拒绝规则。本地 IPv6 地址与本地 IPv4 地址一样不会收到成员密钥。

## 5. 从实验室外面访问

daemon 默认绑 loopback，这也是推荐做法。从别处访问，两条受支持的路，按优先级：

1. **SSH 隧道。** `ssh -N -L 8760:127.0.0.1:8760 you@lab-host`。什么都不暴露，鉴权用你已有的 SSH 配置，也没有新组件要运维。
2. **实验室网内带 TLS 的反向代理**，并打开团队模式。代理终结 TLS 后转发到 loopback。保持 `OPENAI4S_HOST=127.0.0.1`：它是 daemon 的**绑定地址**，不是额外白名单。代理必须把 `Host` 改写为确切的 loopback upstream，例如 `127.0.0.1:8760`。如果原样透传客户端的 `Host`，每个请求都会拿到 `403 host not allowed`。把 `OPENAI4S_HOST` 设成代理主机名可能使 daemon 绑定到 loopback 之外，不是放行该主机名的支持方式。还必须逐个写明浏览器的外部 origin（scheme、host，以及非默认端口），这样 CSRF 守卫才能把可信代理造成的不一致与其他网站区分开：

   ```bash
   export OPENAI4S_TRUSTED_PROXY_ORIGINS=https://lab.example
   ```

   多个精确 origin 用逗号分隔；末尾一个 `/` 会被规范化。不接受通配符、凭据、非根路径、query 或 fragment。不设置这个变量时仍是严格默认值：`Origin` 必须与后端的 `Host` 字面一致。只要配置中含有一个 `https://` origin，团队登录、邀请兑换和登出的所有 cookie 都会带上 `Secure`；配置存在期间，浏览器应只通过这个公开 TLS origin 访问。

   配置任意 trusted proxy origin，也会在这个 HTTP listener 上禁用 daemon access token 对应的 admin 等价 `SERVICE_IDENTITY`。这是刻意的 fail-closed：代理连接 `127.0.0.1` 后，公网 HTTPS 客户端与本地 CLI 的 TCP peer 完全相同，`Origin`、`Host` 或 `X-Forwarded-*` 都无法还原可信的进程来源。经代理管理时请用普通 admin 账户登录，且不要向代理转发 daemon access token；未配置 trusted proxy origin 时（本机直连或 SSH 隧道拓扑），access-token CLI 通路仍保留。若要让公开代理入口与该 CLI 通路并存，需要独立的本机管理传输，约定一个 forwarded header 并不能建立这个边界。

**relay 不是跑实验室服务器的第三条路。** `openai4s relay` 与 `openai4s share` 是另一件事——**单个**会话的只读、已脱敏快照，经由 daemon 主动拨出的隧道发送（见 [`webshare.md`](webshare.md)）。relay 看得到明文，而 share 投影刻意不是一个登录面：它不带 cookie、没有写路由、也没有活的内核。把它指向团队部署，得到的是某一个会话的投影，而不是把工作台开出去。

要在外网用工作台本身，走第 1 或第 2 条。

## 6. 配好之后查什么

```bash
openai4s doctor                     # 配置、凭据、内核
curl -s localhost:8760/api/v1/auth/status
```

集群不可用时 daemon 会打印原因而不是拒绝启动：`cluster.toml` 写坏了就降级为仅本机并把原因写到 stderr，worker 监听器绑不上也一样。运维在配置文件里打错一个字，不该把整个工作台给所有人搞停。
