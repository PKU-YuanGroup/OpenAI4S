# openai4s 命令

在终端里运行的全部命令：启动和停止守护进程、不开网页界面的一次性运行、首次设置、诊断，以及分享、集群、账号和实验室相关的命令。

## 开始使用

```bash
openai4s init        # choose a provider and store its key
openai4s doctor      # check the install: model, runtime, sandbox, disk
openai4s serve       # start the daemon and open the web UI
```

`openai4s serve` 默认监听 `127.0.0.1:8760`，一直运行到按下 Ctrl-C 或执行 `openai4s stop`。`openai4s run "<任务>"` 则直接在终端里运行一个任务，不启动守护进程。

## 约定

- `openai4s <命令> --help` 打印的就是这里每个命令页面的来源文本。`openai4s --help` 按本章同样的三组列出命令。
- 命令行有英文和中文两种语言。用 `OPENAI4S_LANG=zh` 或 `OPENAI4S_LANG=en` 指定；不指定时由 locale（`LC_ALL`、`LC_MESSAGES`、`LANG`）决定。
- 会话、设置和日志都放在数据目录里，默认是 `~/.openai4s`，可以用 [`OPENAI4S_DATA_DIR`](std:config) 指定别的位置。共用一个数据目录的两个实例也共用会话，所以第二个实例要有自己的数据目录。
