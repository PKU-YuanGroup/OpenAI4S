# sem-particle-analysis

[English](README.md)

对 SEM 图像中的颗粒做分割，输出颗粒数和以 nm 为单位的粒径分布。颗粒边界取在一个明确、与模型无关的亮度水平上，所以粒径结果不取决于模型训练时用的是哪批标注者的数据。使用方法见 [SKILL.md](SKILL.md)，可复用代码见 [kernel.py](kernel.py)。

## 安装

一个 Skill 就是一个文件目录，所谓安装，就是把这个目录复制到 Agent 会去读的地方。有 Node 18+、且 `PATH` 上有 `git`（npm 靠它解析 `github:` 形式的包名）即可，无需先克隆仓库：

```bash
npx github:PKU-YuanGroup/OpenAI4S install sem-particle-analysis --target claude
```

`--target claude` 写入 `~/.claude/skills`，`claude-project` 写入 `./.claude/skills`，`openai4s` 写入 `<data_dir>/user-skills`，`--dir <path>` 则写到你指定的任意位置。往目标写任何东西之前，都会先打印解析出的绝对路径；`--dry-run` 到此为止，不再写入。重装时，若目标副本被你改过、或者不是它自己装的，就拒绝覆盖；`uninstall` 也只删除它自己写过的文件。npm 0.3.0 不包含本配方，请使用上面的 GitHub 安装命令。

没有 Node 时，直接取这个目录——需要 `.zip` 上传时再打包。tarball 是整个仓库（超过 100 MB），下面这条管道是 POSIX shell（macOS、Linux、WSL）写法，只解出这一个目录：

```bash
curl -L https://codeload.github.com/PKU-YuanGroup/OpenAI4S/tar.gz/refs/heads/main \
  | tar -xz --strip-components=2 OpenAI4S-main/skills/sem-particle-analysis
python3 -m zipfile -c sem-particle-analysis.zip sem-particle-analysis
```

同一份内容的图形界面版本是点击下载整个[仓库 zip 包](https://github.com/PKU-YuanGroup/OpenAI4S/archive/main.zip)，Windows 上也走这条路：解压后把 `skills/sem-particle-analysis/` 拷出来即可（`unzip main.zip 'OpenAI4S-main/skills/sem-particle-analysis/*'` 只解这一个目录）。如果你本来就在跑 OpenAI4S，那这里没有任何东西需要安装——wheel 自带全部内置 Skill，且内置 Skill 优先于 `<data_dir>/user-skills` 里的同名副本。目标目录、来源记录，以及安装器拒绝去做的那些事：[`tools/skills-installer/`](../../tools/skills-installer/README_zh.md)。

## 功能

| 步骤 | 做法 | 边界 |
| --- | --- | --- |
| 信息栏 | 去掉图上烧入的信息栏：一种是接近白色的横条（横条下方可能还有图像内容），另一种是填充均匀的底部面板 | 其他样式的信息栏，请在调用前先裁掉 |
| 实例分割 | Cellpose-SAM，在原始分辨率下运行（需要 GPU）；CPU 备选方案为背景校平、自适应阈值、距离变换分水岭 | CPU 备选方案只适用于稀疏、彼此分开的颗粒，而且只在合成图像上测试过 |
| 诊断 | 计算颗粒的中位等效圆直径（像素）、相互接触的颗粒比例、颗粒数，据此给出 `small_particles`、`crowded`、`few_particles` 标记 | 用来判断零样本结果是否可信、是否需要微调 |
| 边界约定 | `refine_boundary(level)` 把每个颗粒的边界取在局部亮度剖面上"背景 + level ×（颗粒平台 − 背景）"处 | 它固定的是一种约定，不是真实边界；荷电光晕和边缘增亮会改变颗粒平台的亮度 |
| 测量 | 每个颗粒的面积、等效圆直径、长度和宽度（Feret 直径）、等效椭圆长短轴、长宽比、凸度，单位为像素和 nm；排除碰到图像边缘的颗粒；给出中位数、平均值、D10、D90 及自助法置信区间 | 测的是二维投影；传入 `bar` 后，被信息栏截断的颗粒也会排除 |
| 微调 | 用研究者自己的图像对 Cellpose-SAM 做少样本微调；只勾画了部分颗粒时，与零样本分割出的其余颗粒合并成训练标签 | 需要 GPU；5–10 张图约 15 分钟 |
| 评分 | 完整标注时用 Dice、IoU 0.5 下的 F1、颗粒数、中位粒径；只标了部分颗粒时逐个已标注颗粒评分 | |

## 验证

- **Aversa/NFFA 数据**（Zenodo 23770920，153 张专家核验图；根据信息栏识别出 33 个拍摄批次）：
  - 零样本总分 0.71；
  - 按拍摄批次分组做 3 折微调，折外总分 0.93，在纯人工标注上为 0.958；
  - `diagnose` 没有给出任何标记的 49 张图上，零样本 F1 平均 0.84，但其中 4 张低于 0.5，所以每次都要检查叠加图；
  - 颗粒小于 10 像素时，零样本基本失效（F1 0.41）。放大图像不能解决（开发阶段放大 3 倍后为 0.47），微调可以（0.92）。
- **nPSize**（Zenodo 5577401/5578641/5578878；BAM 和 LNE 两家机构，176 张 SEM 图，12 种材料，共勾画 5216 个颗粒）：
  - 零样本的颗粒检出率为 0.99；
  - 不加边界约定时，用 Aversa 数据微调的模型测出的粒径偏大 9%（BAM）和 13%（LNE）；
  - 取 `level=0.5` 后，零样本的中位粒径偏差为 −0.6%（BAM）和 +0.5%（LNE），Aversa 微调模型为 −0.5% 和 +0.9%；88–100% 的图像偏差在 5% 以内。
- **边界水平对应的是标注者的习惯：**`level=0.2` 与 Aversa 的标注一致（偏差 −0.8%），0.5 与 nPSize 的标注一致。
- **nPSize 上的少样本微调**（同一机构的 5 或 10 张图）：加 0.5 边界后粒径偏差在 1% 以内，但 BAM 的召回率为 0.93–0.945，低于预设的 0.95，也低于同一批图上的零样本结果（0.96）；LNE 通过（0.99–1.00）。颗粒分散时，零样本加边界判据就够了。
- 完整重跑见 [experiments/sem-particle-validation](../../experiments/sem-particle-validation/README_zh.md)。
- 存档的验证结果是在最后一批 kernel 修正之前运行的，见其 [REPORT_zh.md](../../experiments/sem-particle-validation/REPORT_zh.md) 的“存档运行之后的 kernel 修正”。
- 单元测试：`tests/test_sem_particle_analysis_skill.py` 中有 27 个基于合成图像的离线测试。

## 文件

| 文件 | 内容 |
| --- | --- |
| [`SKILL.md`](SKILL.md) | 操作流程：信息栏、分割、诊断、边界判据、微调、局限。 |
| [`kernel.py`](kernel.py) | 信息栏检测、Cellpose-SAM 与经典分割、诊断、`refine_boundary`、颗粒表、自助法统计、部分标注合并、微调与评分。 |

## 依赖

- numpy 和 scipy，在调用时才导入；
- 使用 Cellpose-SAM 时需要 Cellpose >= 4、它的预训练权重和 CUDA GPU。请通过 `host.compute` 在 GPU 主机上运行：权重在首次使用时下载，而分析 kernel 没有网络。
