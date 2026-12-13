# 标准库参考手册：手写的部分

[English](README.md)

发布在 openai4s.org/std/ 的参考手册记录四样东西：Python Cell 调用的 `host`
库、原生 JSON 工具、`openai4s` 命令，以及 `OPENAI4S_*` 变量。书里的每个签名、
说明、工具 schema 和命令选项，都由
[`scripts/build_std_book.py`](../../scripts/build_std_book.py)
在构建站点时从包里读出。这个目录只放必须由人来写的内容。

```bash
uv run python scripts/build_std_book.py --out /tmp/std   # build the site
uv run python scripts/build_std_book.py --check          # what tests/test_std_book.py runs
```

## 文件

| 文件 | 用途 |
| --- | --- |
| `book.json` | 结构：`host` 函数列在哪些分组下、命名空间的顺序、哪些 SDK 类作为类型写进手册及其公开名称，以及工具分组的中英文标题。新增的 `host` 函数要在这里加进某个分组。 |
| `zh.md` | 每个条目的中文说明，每条一个 `## <id>` 小节。标题下的 `<!-- en: … -->` 是这段中文所依据的英文说明的摘要。 |
| `examples.md` | 示例，每条一个 `## <id>` 小节，中英文页面共用。每个 `host` 函数和命名空间都要有。 |
| `index.md` | 手册首页，英文。 |
| `index_zh.md` | 手册首页，中文。 |
| `host.md` | `host` 一章的引言：调用约定、只在控制面的名字、如何结束任务。 |
| `host_zh.md` | `host.md` 的中文版。 |
| `tools.md` | 原生工具一章的引言：工具和 Cell、分组、怎么读工具页面。 |
| `tools_zh.md` | `tools.md` 的中文版。 |
| `cli.md` | 命令行一章的引言。 |
| `cli_zh.md` | `cli.md` 的中文版。 |
| `config.md` | 配置一章的引言：一个值是怎么确定的，以及自动生成的那张表说了什么、没说什么。 |
| `config_zh.md` | `config.md` 的中文版。 |
| `std.css` | 站点样式表：单个文件，含深色和浅色，不加载网络字体。 |
| `std.js` | 搜索、主题和语言切换、侧栏和复制按钮。没有依赖。 |

## 保持同步

出现下面的情况时，`--check` 会失败并指出是哪个条目：

- 某个 `host` 函数不在 `book.json` 的任何分组里，或者某个分组列了已经不存在的函数；
- 某个 SDK 类既没有列为类型，也没有列为内部类；
- 某个条目在 `zh.md` 里没有小节，或者小节所依据的英文已经改动；
- `zh.md` 或 `examples.md` 里的某个小节对不上任何条目；
- 某个 `host` 函数或命名空间没有示例，或者示例里的调用带了签名不接受的参数；
- 某一章缺一种语言、链接到不存在的页面，或者两种语言的标题结构不一致。

改了 docstring 之后，更新 `zh.md` 里对应的小节，再运行
`scripts/build_std_book.py --restamp <id>`。摘要表示有人对照过这两段文字；
`--restamp all` 只用于摘要算法本身的机械变更，不要拿它来让检查闭嘴。

这里的 Markdown 是一个子集：段落、`- ` 列表、行内代码、围栏代码块；各章文件里
还可以用标题、表格、引用块、粗体和链接。链接目标写成 `std:` 加条目 id 或章名
（`std:host.llm`、`std:tools`），就指向该条目或该章的页面。
