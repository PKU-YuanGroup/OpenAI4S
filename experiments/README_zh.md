# 实验

[English](README.md)

研究实验分别保存来源数据、可执行代码、结果与明确的复现范围。这些是本地研究产物，不进入生产导入路径或内置 Skill 包。重跑可逐字节重现的大型生成数据不纳入版本库：各实验的 README 给出重新生成的运行命令与 `generated-files.sha256` 核对方法。

## 内容

- `did-arxiv-replication/`：使用 panel-data-preprocessing Skill，将两篇 arXiv DiD 论文的方法与公开官方示例核对。详见[实验说明](did-arxiv-replication/README_zh.md)。
- `panel-cleaning-synthetic/`：使用固定种子的随机面板，检验仅拟合基线的清理、编码、窗口准备与可视化事件发现，并与独立保留的生成真值核对。详见[实验说明](panel-cleaning-synthetic/README_zh.md)。
- `did-skill-validation/`: 预设的合成 DiD、安慰剂、事件研究与衍生分析，独立核对聚类推断，并重复固定种子的模拟。 [实验说明](did-skill-validation/README_zh.md).
- `raman-rruff-phase-id/`：在 670 条 RRUFF 实测 RAW 光谱（查询样品已从谱库删除）和 260 个由实测谱合成的两相、三相混合物上验证 raman-phase-identification Skill，并在相同文件上与已有的 mineral_spectra_analysis Skill 对比；阈值在单独的开发集上标定。[实验说明](raman-rruff-phase-id/README_zh.md)。
- `trpl-tcspc-validation/`：用 trpl-decay-analysis Skill 分析 15 条 Oxford 实测 TCSPC 衰减曲线（脉冲叠加与作者值对比、τ(1/e) 的不同定义），7 个温度的 Bath 715 数据与独立参考实现对比，并在实验设计相同的已知真值数据上检验全局速率方程拟合。[实验说明](trpl-tcspc-validation/README_zh.md)。
- `sem-particle-validation/`：用 sem-particle-analysis Skill 分析 Aversa/NFFA 实例数据（153 张专家核验图；零样本与按拍摄批次分组的 3 折微调对比），并在 nPSize SEM（BAM、LNE）上做跨实验室检验（零样本、Aversa 训练模型、少样本模型，分别在加与不加明确边界水平时评估）。[实验说明](sem-particle-validation/README_zh.md)。
- `xrd-rruff-phase-id/`：用 xrd-phase-identification Skill 对 383 条 RRUFF 实测粉末 XRD 谱做留出物相鉴定，并检验混合物标记、做完整重跑验证。[实验说明](xrd-rruff-phase-id/README_zh.md)。
