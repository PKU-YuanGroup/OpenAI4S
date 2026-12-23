# 结果

[English](README.md)

实验脚本的存档输出。掩膜（`masks/`）和模型权重（`models/`）也写在这里，但被 git 忽略。解读见 `../REPORT_zh.md`。

## 文件

| 文件 | 内容 |
| --- | --- |
| `session_folds.json` | 批次阈值、各批次大小以及 3 折的图像编号。 |
| `zeroshot.json`、`groupcv.json` | 每张 Aversa 图像、每种边界处理：Dice、IoU 0.5 下的 F1、颗粒数和中位 ECD（预测与标注）。 |
| `aversa_model.json` | 用全部 Aversa 图像微调的模型位置，相对于本目录。 |
| `npsize.json`、`fewshot.json` | 每张 nPSize 图像、每种方法和边界处理：在勾画颗粒上的 IoU 0.5 召回率、平均 IoU、ECD 误差和偏差。 |
| `summary.json` | `../analyze.py` 的输出。 |
| `rescore_log.json` | 每个阶段：被存档 kernel 复现、并用修正后 kernel 重新打分的行数；见 `../REPORT_zh.md`。其中的 `note` 是手工添加的。 |
| `verification.json` | 验收检查及每项是否通过。 |
