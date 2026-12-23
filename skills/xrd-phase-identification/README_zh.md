# xrd-phase-identification

[English](README.md)

用 RRUFF DIF 格式的参考峰表库，识别实测粉末 XRD 谱中的单一晶相。使用方法见 [SKILL.md](SKILL.md)，可复用代码见 [kernel.py](kernel.py)。

## 安装

一个 Skill 就是一个文件目录，所谓安装，就是把这个目录复制到 Agent 会去读的地方。有 Node 18+、且 `PATH` 上有 `git`（npm 靠它解析 `github:` 形式的包名）即可，无需先克隆仓库：

```bash
npx github:PKU-YuanGroup/OpenAI4S install xrd-phase-identification --target claude
```

`--target claude` 写入 `~/.claude/skills`，`claude-project` 写入 `./.claude/skills`，`openai4s` 写入 `<data_dir>/user-skills`，`--dir <path>` 则写到你指定的任意位置。往目标写任何东西之前，都会先打印解析出的绝对路径；`--dry-run` 到此为止，不再写入。重装时，若目标副本被你改过、或者不是它自己装的，就拒绝覆盖；`uninstall` 也只删除它自己写过的文件。npm 0.3.0 不包含本配方，请使用上面的 GitHub 安装命令。

没有 Node 时，直接取这个目录——需要 `.zip` 上传时再打包。tarball 是整个仓库（超过 100 MB），下面这条管道是 POSIX shell（macOS、Linux、WSL）写法，只解出这一个目录：

```bash
curl -L https://codeload.github.com/PKU-YuanGroup/OpenAI4S/tar.gz/refs/heads/main \
  | tar -xz --strip-components=2 OpenAI4S-main/skills/xrd-phase-identification
python3 -m zipfile -c xrd-phase-identification.zip xrd-phase-identification
```

同一份内容的图形界面版本是点击下载整个[仓库 zip 包](https://github.com/PKU-YuanGroup/OpenAI4S/archive/main.zip)，Windows 上也走这条路：解压后把 `skills/xrd-phase-identification/` 拷出来即可（`unzip main.zip 'OpenAI4S-main/skills/xrd-phase-identification/*'` 只解这一个目录）。如果你本来就在跑 OpenAI4S，那这里没有任何东西需要安装——wheel 自带全部内置 Skill，且内置 Skill 优先于 `<data_dir>/user-skills` 里的同名副本。目标目录、来源记录，以及安装器拒绝去做的那些事：[`tools/skills-installer/`](../../tools/skills-installer/README_zh.md)。

## 功能

| 步骤 | 行为 | 边界 |
| --- | --- | --- |
| 谱库解析 | 读取首行矿物名、波长和峰表；Kα1/Kα2 双线行取 Kα1 强度；只有计算谱线、没有峰表的文件会被跳过，并记录原因。 | 名称取自结构模型，不一定等于 RRUFF 样品名。 |
| 波长 | 每条反射都先换算成 d 值，再换算到查询谱所用的波长（Cu、Mo 等）。 | 查询谱的波长必须由研究人员提供。 |
| 查询谱预处理 | 插值到 0.02° 网格；在实测范围内用非对称最小二乘法（ALS）扣除背景；再做开方压缩。 | 很宽的衍射包可能被当作背景扣掉。 |
| 匹配 | 参考峰用高斯展宽（FWHM 0.25°）；在实测范围内计算去均值相关，并在 ±0.3° 的整体平移范围内取最大值。 | 不模拟各向异性的晶胞变化、样品位移和织构。 |
| 排序与标记 | 按矿物名去重排序；给出以下标记：`ambiguous`（前两名差距小于 0.01）、`low_score`（第一名得分小于 0.5）、`narrow_range`（实测范围过窄）、`margin_unavailable`（库中只有一种矿物可排序）、`insufficient_signal`（背景之上没有信号，不给候选）；用 `exclude_specimens` 做留出测试。 | 标记只提示需要复核，不是结论。无法识别混合物（见 REPORT_zh）。 |

## 文件

| 文件 | 内容 |
| --- | --- |
| [`SKILL.md`](SKILL.md) | 使用方法：输入确认、调用接口、标记解读与局限。 |
| [`kernel.py`](kernel.py) | DIF 解析、波长换算、ALS 背景扣除、匹配、排序与标记；numpy／scipy 均为受保护的可选导入。 |

## 验证

见 [experiments/xrd-rruff-phase-id](../../experiments/xrd-rruff-phase-id/README_zh.md)：383 条 RRUFF Cu 粉末实测谱，与 3009 条 DIF 参考谱比对；每条查询谱自身样品的条目都已从谱库中排除。具体结果和适用范围见该实验的 REPORT_zh.md。

## 依赖

需要 numpy；扣除背景还需要 scipy。两者的导入都有保护，核心运行时不增加任何依赖。不需要联网。
