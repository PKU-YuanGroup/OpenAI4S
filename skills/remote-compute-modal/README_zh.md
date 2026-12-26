# Remote Compute Modal Provider Skill

一份 Modal Sandbox 的渐进披露 runbook，底下压着一条 Host 能识别的**可信 compute-provider 边界**。[`provider.py`](provider.py) 不是 `kernel.py` 那样的 sidecar，而是由受限的 compute-provider helper 加载的 provider 实现代码；[`provider.json`](provider.json) 声明这个 helper 能拿到的那一小片环境与出网范围。

这些文件在这里，`byoc:modal` 才能在兼容的 OpenAI4S 组合里被发现。但这不代表任务真的跑得起来：守护进程所用的 Python 解释器里要装有 `modal` 包，还要有一对 Modal 令牌（`MODAL_TOKEN_ID`、`MODAL_TOKEN_SECRET`），保存在「设置 → 算力」里或设置在守护进程的环境变量中。提交任务仍然要过审批，并且会花掉用户的 Modal 额度。

**尚未在真实的 Modal 服务上运行过。** 这个 provider 依据 Modal 公开的 SDK 参考文档编写，离线测试用的是一个替身 `modal` 模块（[`tests/test_compute_modal.py`](../../tests/test_compute_modal.py)）。它依赖的 SDK 调用列在 [`provider.py`](provider.py) 开头，已对照真实的 `modal` 1.7.0 包核对过：每个调用和关键字参数都存在，用一个编造的令牌访问真实服务会被拒绝并报告为 `unauthorized`。这次核对发现了一处替身接受、而 SDK 已弃用的调用（列举沙箱时不带 `app_id`），已修正。还没有在真实账号上创建过沙箱，有账号的维护者仍应实际跑一个任务。

## 安装

一个 Skill 就是一个文件目录，所谓安装，就是把这个目录复制到 Agent 会去读的地方。有 Node 18+、且 `PATH` 上有 `git`（npm 靠它解析 `github:` 形式的包名）即可，无需先克隆仓库：

```bash
npx github:PKU-YuanGroup/OpenAI4S install remote-compute-modal --target claude
```

`--target claude` 写入 `~/.claude/skills`，`claude-project` 写入 `./.claude/skills`，`openai4s` 写入 `<data_dir>/user-skills`，`--dir <path>` 则写到你指定的任意位置。往目标写任何东西之前，都会先打印解析出的绝对路径；`--dry-run` 到此为止，不再写入。重装时，若目标副本被你改过、或者不是它自己装的，就拒绝覆盖；`uninstall` 也只删除它自己写过的文件。npm 0.3.0 不包含本配方，请使用上面的 GitHub 安装命令。

没有 Node 时，直接取这个目录——需要 `.zip` 上传时再打包。tarball 是整个仓库（超过 100 MB），下面这条管道是 POSIX shell（macOS、Linux、WSL）写法，只解出这一个目录：

```bash
curl -L https://codeload.github.com/PKU-YuanGroup/OpenAI4S/tar.gz/refs/heads/main \
  | tar -xz --strip-components=2 OpenAI4S-main/skills/remote-compute-modal
python3 -m zipfile -c remote-compute-modal.zip remote-compute-modal
```

同一份内容的图形界面版本是点击下载整个[仓库 zip 包](https://github.com/PKU-YuanGroup/OpenAI4S/archive/main.zip)，Windows 上也走这条路：解压后把 `skills/remote-compute-modal/` 拷出来即可（`unzip main.zip 'OpenAI4S-main/skills/remote-compute-modal/*'` 只解这一个目录）。如果你本来就在跑 OpenAI4S，那这里没有任何东西需要安装——wheel 自带全部内置 Skill，且内置 Skill 优先于 `<data_dir>/user-skills` 里的同名副本。目标目录、来源记录，以及安装器拒绝去做的那些事：[`tools/skills-installer/`](../../tools/skills-installer/README_zh.md)。

## 文件

| 文件 | 职责 |
| --- | --- |
| [`SKILL.md`](SKILL.md) | 这份 runbook：用户需要先准备什么、`provider_params` 的各个键（`timeout`、`gpu`、`cpu`、`memory`、`image`、`add_python`）以及为什么总要给出 `timeout`、`host.compute` 的 create → submit → 轮询 `.result()` → harvest 全流程、每种错误类别的含义，以及以 `close()` 收尾的热复用。 |
| [`provider.json`](provider.json) | provider ID `modal` 的可信 manifest。它只声明两个 secret 输入，`MODAL_TOKEN_ID` 和 `MODAL_TOKEN_SECRET`；helper 需要装有 `modal` 包的 Python；声明的控制主机是 `api.modal.com`；最多 8 个任务并发。 |
| [`provider.py`](provider.py) | 可信的实现，也是唯一导入 Modal SDK 的文件，导入发生在 `import_and_patch` 里、两轮环境变量清理之后。令牌经 helper 的凭据通道传入，直接交给 `modal.Client.from_credentials`，从不读取环境变量。缺少 `modal` 包或令牌少了一半，都会以结构化的错误类别直接报错。`create_sandbox` 在 `openai4s` App 下创建一个 Modal Sandbox，其主进程只负责休眠，按请求设置镜像、GPU、CPU、内存和存活时长，并带上调用方的标签，最后合入 install-id 归属标签；未知的 `provider_params` 键会被拒绝。归属从沙箱标签读回，列举时按归属标签过滤，terminate 幂等，沙箱是否已经结束以它的退出状态为准，exec 双向以字节流传输，Modal 的异常被映射成结构化的错误类别，`ak-`/`as-` 形状的令牌会从日志尾部脱敏。 |
