# trpl-decay-analysis

[English](README.md)

用于分析 TCSPC 测得的时间分辨荧光（TRPL）衰减曲线：
- 检查采集条件；
- 给出不依赖模型的寿命指标，并注明定义和不确定度；
- 拟合多指数尾部；
- 对在多个激发强度下、或从两面激发测得的薄膜，做全局速率方程拟合，并判断 k2 是否可以报告。

使用方法见 [SKILL.md](SKILL.md)，可复用代码见 [kernel.py](kernel.py)。

## 安装

一个 Skill 就是一个文件目录，所谓安装，就是把这个目录复制到 Agent 会去读的地方。有 Node 18+、且 `PATH` 上有 `git`（npm 靠它解析 `github:` 形式的包名）即可，无需先克隆仓库：

```bash
npx github:PKU-YuanGroup/OpenAI4S install trpl-decay-analysis --target claude
```

`--target claude` 写入 `~/.claude/skills`，`claude-project` 写入 `./.claude/skills`，`openai4s` 写入 `<data_dir>/user-skills`，`--dir <path>` 则写到你指定的任意位置。往目标写任何东西之前，都会先打印解析出的绝对路径；`--dry-run` 到此为止，不再写入。重装时，若目标副本被你改过、或者不是它自己装的，就拒绝覆盖；`uninstall` 也只删除它自己写过的文件。npm 0.3.0 不包含本配方，请使用上面的 GitHub 安装命令。

没有 Node 时，直接取这个目录——需要 `.zip` 上传时再打包。tarball 是整个仓库（超过 100 MB），下面这条管道是 POSIX shell（macOS、Linux、WSL）写法，只解出这一个目录：

```bash
curl -L https://codeload.github.com/PKU-YuanGroup/OpenAI4S/tar.gz/refs/heads/main \
  | tar -xz --strip-components=2 OpenAI4S-main/skills/trpl-decay-analysis
python3 -m zipfile -c trpl-decay-analysis.zip trpl-decay-analysis
```

同一份内容的图形界面版本是点击下载整个[仓库 zip 包](https://github.com/PKU-YuanGroup/OpenAI4S/archive/main.zip)，Windows 上也走这条路：解压后把 `skills/trpl-decay-analysis/` 拷出来即可（`unzip main.zip 'OpenAI4S-main/skills/trpl-decay-analysis/*'` 只解这一个目录）。如果你本来就在跑 OpenAI4S，那这里没有任何东西需要安装——wheel 自带全部内置 Skill，且内置 Skill 优先于 `<data_dir>/user-skills` 里的同名副本。目标目录、来源记录，以及安装器拒绝去做的那些事：[`tools/skills-installer/`](../../tools/skills-installer/README_zh.md)。

## 功能

| 步骤 | 做法 | 边界 |
| --- | --- | --- |
| 读取 | PicoQuant `.dat`（从文件头读取激光重复频率、计数率、时间分辨率），或两列文本 | 其他厂商的数据请导出成两列，并另外提供计数率（`sync_hz`、`signal_cps`）；能识别逗号小数；时间轴不等间隔时会拒绝读取 |
| 采集检查 | 脉冲叠加百分比 = 计数率 / 激光重复频率；峰前窗口如果还在衰减，判为上一个脉冲的残留；如果是平的但偏高，判为暗计数；检查衰减是否被测量窗口截断 | 只发出警告，不修改数据 |
| 不依赖模型的指标 | τ(1/e) 提供三种定义：单调拟合、原始数据上第一次穿越 1/e、平滑后穿越，每种都给出泊松自助法 95% 置信区间；另给出积分 / 峰值 | 不做仪器响应函数（IRF）反卷积 |
| 尾部拟合 | 泊松最大似然，1–4 个指数分量加本底，用 BIC 选分量数（ΔBIC > 10）；输出 ⟨τ⟩int、⟨τ⟩amp、自助法误差，以及结果对拟合起点的敏感度 | 拟合起点必须在仪器响应衰减完之后 |
| 速率方程拟合 | 一维薄膜模型：扩散、两侧表面复合、浅陷阱、掺杂；所有激发强度和两面的曲线一起拟合；结论来自网格收敛检查、同一实验设计下的已知真值回收、残差与噪声之比、剖面似然 | 结果依赖所选模型；不含光子再吸收、电场和离子迁移 |

## 验证

- **Bath 715（Cs0.1FA0.9PbI3，7 个温度，时间分辨率 25 ps）：**
  - 尾部拟合与独立的参考实现一致：分量数相同，⟨τ⟩ 相差不超过 0.02 ns；
  - 参考的 τ(1/e) 值落在单调拟合给出的置信区间内，或离区间不超过一个 25 ps 时间格（290 K）。
- **Oxford 的 FAPbI3 / SnO2 / Spiro 半器件**（Zenodo 14231027，Kober-Czerny 等 2025，15 条曲线）：
  - 作者给出脉冲叠加值的 11 条曲线，与我们的结果逐条一致；
  - 计数高的曲线上，单调拟合和原始穿越两种 τ(1/e) 一致；4 条计数低、衰减慢的曲线被标记为 `t_1e_definition_sensitive`。
- **已知真值回收**（实验设计与 Oxford 相同：2 个激发强度 × 2 个激发面，陷阱模型，10% 噪声）：k2 的误差为 1.3%，95% 剖面区间覆盖真值。本条和下面的数字都来自修正之前的 kernel，修正清单见报告。
- **Oxford 实测曲线：**
  - 三个模型（体复合、输运、陷阱）都被判为 `misspecified`（模型与数据不符）：残差分别是噪声的 64、37、28 倍，所以不报告 k2；
  - 陷阱模型拟合需要 120 格的网格；默认 60 格没有通过网格检查，被自动加密；
  - 详见 [experiments/trpl-tcspc-validation/REPORT_zh.md](../../experiments/trpl-tcspc-validation/REPORT_zh.md)。
- `tests/test_trpl_decay_analysis_skill.py` 中有 54 个离线单元测试，全部使用答案已知的合成衰减曲线。

## 文件

| 文件 | 内容 |
| --- | --- |
| [`SKILL.md`](SKILL.md) | 操作流程：读取、采集检查、t(1/e)、尾部拟合、速率方程拟合及其判定、局限。 |
| [`kernel.py`](kernel.py) | 解析器、标记、带泊松自助法的保序 t(1/e)、泊松最大似然尾部拟合、一维薄膜求解器、`assess_rate_fit`。 |

## 依赖

需要 numpy 和 scipy，在调用时才导入，不给核心运行时增加依赖。不需要联网。
