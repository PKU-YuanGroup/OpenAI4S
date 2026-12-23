# raman-phase-identification

[English](README.md)

用保留了每个参考样品的谱库，识别实测拉曼光谱中的矿物或晶相。它扣除荧光基线，按每种矿物最匹配的样品排序并按得分差给出置信度，再根据数据判断样品是一相、两相还是三相。操作流程见 [SKILL.md](SKILL.md)，可复用代码见 [kernel.py](kernel.py)。

## 安装

一个 Skill 就是一个文件目录，所谓安装，就是把这个目录复制到 Agent 会去读的地方。有 Node 18+、且 `PATH` 上有 `git`（npm 靠它解析 `github:` 形式的包名）即可，无需先克隆仓库：

```bash
npx github:PKU-YuanGroup/OpenAI4S install raman-phase-identification --target claude
```

`--target claude` 写入 `~/.claude/skills`，`claude-project` 写入 `./.claude/skills`，`openai4s` 写入 `<data_dir>/user-skills`，`--dir <path>` 则写到你指定的任意位置。往目标写任何东西之前，都会先打印解析出的绝对路径；`--dry-run` 到此为止，不再写入。重装时，若目标副本被你改过、或者不是它自己装的，就拒绝覆盖；`uninstall` 也只删除它自己写过的文件。npm 0.3.0 不包含本配方，请使用上面的 GitHub 安装命令。

没有 Node 时，直接取这个目录——需要 `.zip` 上传时再打包。tarball 是整个仓库（超过 100 MB），下面这条管道是 POSIX shell（macOS、Linux、WSL）写法，只解出这一个目录：

```bash
curl -L https://codeload.github.com/PKU-YuanGroup/OpenAI4S/tar.gz/refs/heads/main \
  | tar -xz --strip-components=2 OpenAI4S-main/skills/raman-phase-identification
python3 -m zipfile -c raman-phase-identification.zip raman-phase-identification
```

同一份内容的图形界面版本是点击下载整个[仓库 zip 包](https://github.com/PKU-YuanGroup/OpenAI4S/archive/main.zip)，Windows 上也走这条路：解压后把 `skills/raman-phase-identification/` 拷出来即可（`unzip main.zip 'OpenAI4S-main/skills/raman-phase-identification/*'` 只解这一个目录）。如果你本来就在跑 OpenAI4S，那这里没有任何东西需要安装——wheel 自带全部内置 Skill，且内置 Skill 优先于 `<data_dir>/user-skills` 里的同名副本。目标目录、来源记录，以及安装器拒绝去做的那些事：[`tools/skills-installer/`](../../tools/skills-installer/README_zh.md)。

## 功能

| 步骤 | 做法 | 边界 |
| --- | --- | --- |
| 读取 | 两列文本（逗号、制表符或空格分隔）；RRUFF 的 `##` 文件头给出矿物、样品和激光波长。谱库可来自文件夹或本地 RRUFF 压缩包 | 不支持厂商二进制格式 |
| 谱库 | 保留每一条参考光谱，每种矿物可以有多个样品（多样品参考） | 准确率取决于谱库覆盖 |
| 特征 | 150–1200 cm⁻¹、1 cm⁻¹ 网格；ALS 基线；匹配用开方加 20 cm⁻¹ 高通；混合物用单位面积的线性光谱 | 覆盖率低于 60% 时拒绝 |
| 单相 | 与每条参考谱计算余弦相似度，并在查询谱覆盖范围内重新归一化；矿物得分取最佳样品；得分差给出 `high` / `moderate` / `low`；标记 `ambiguous`、`low_score`、`narrow_range` | 同结构家族常被混淆，需报告前 3 名 |
| 物相数 | 在线性光谱上对 1、2、3 相做非负最小二乘（候选对来自前 30 条，加上按残差和残差峰找的搭配相）；只有解释强度增益加上独有峰证据超过开发集标定的阈值（0.26、0.12）才增加物相；只在测量范围内拟合 | 比例是拉曼强度比例，不是质量比例 |

## 验证

[experiments/raman-rruff-phase-id](../../experiments/raman-rruff-phase-id/README_zh.md)：670 条 RRUFF 实测 RAW 光谱（查询样品已从谱库删除），以及由实测谱合成的 260 个两相、三相混合物，在相同文件上与已有的 `mineral_spectra_analysis` Skill 对比。阈值在单独的开发集上标定。

- 单相：首选命中 **0.779**（原 Skill 0.397），前 3 名 0.887；93% 被报告为一相（原 Skill 4%）。
- 两相，已知物相数：两相都准确识别的比例，50:50 为 0.43，70:30 为 0.29（原 Skill 0.19 和 0.16）。都低于预设目标 0.45 和 0.30，见报告。
- 自动模式：50:50 混合物 69%、70:30 混合物 45% 被判为混合物，单相谱 7% 被误判。
- 三相：平均找到 1.67 个（原 Skill 0.95）。
- 矿物不在谱库中：48% 给出警告（误报 13%）；29% 仍给出高置信度答案。
- 波数轴偏移 +5 cm⁻¹：63% 标记 `axis_offset`（误报 12%）。
- 以上是同一测试集三次运行中的第 3 次（9 项检查通过 7 项）；报告列出了三次的结果。
- 单元测试：`tests/test_raman_phase_identification_skill.py` 中有 32 个基于合成光谱的离线测试。

## 文件

| 文件 | 内容 |
| --- | --- |
| [`SKILL.md`](SKILL.md) | 操作流程：输入、运行、标记与阈值、验证、局限。 |
| [`kernel.py`](kernel.py) | 读取、预处理、多样品谱库、评分、排序、非负最小二乘物相拟合和 `identify`。 |

## 依赖

需要 numpy 和 scipy，在调用时才导入，不给核心运行时增加依赖。不需要联网。
