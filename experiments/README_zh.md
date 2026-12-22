# 实验

[English](README.md)

研究实验分别保存来源数据、可执行代码、结果与明确的复现范围。这些是本地研究产物，不进入生产导入路径或内置 Skill 包。重跑可逐字节重现的大型生成数据不纳入版本库：各实验的 README 给出重新生成的运行命令与 `generated-files.sha256` 核对方法。

## 内容

- `did-arxiv-replication/`：使用 panel-data-preprocessing Skill，将两篇 arXiv DiD 论文的方法与公开官方示例核对。详见[实验说明](did-arxiv-replication/README_zh.md)。
- `panel-cleaning-synthetic/`：使用固定种子的随机面板，检验仅拟合基线的清理、编码、窗口准备与可视化事件发现，并与独立保留的生成真值核对。详见[实验说明](panel-cleaning-synthetic/README_zh.md)。
- `did-skill-validation/`: 预设的合成 DiD、安慰剂、事件研究与衍生分析，独立核对聚类推断，并重复固定种子的模拟。 [实验说明](did-skill-validation/README_zh.md).
- `sem-particle-validation/`：用 sem-particle-analysis Skill 分析 Aversa/NFFA 实例数据（153 张专家核验图；零样本与按拍摄批次分组的 3 折微调对比），并在 nPSize SEM（BAM、LNE）上做跨实验室检验（零样本、Aversa 训练模型、少样本模型，分别在加与不加明确边界水平时评估）。[实验说明](sem-particle-validation/README_zh.md)。
