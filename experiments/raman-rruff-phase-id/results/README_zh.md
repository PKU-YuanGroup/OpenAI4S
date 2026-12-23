# 结果

[English](README.md)

`../run_experiment.py`（每个划分一个目录）和 `../verify_experiment.py` 的存档输出。解读见 `../REPORT_zh.md`。

## 文件

| 文件 | 内容 |
| --- | --- |
| `dev/`、`test/` | 第 3 次（当前）运行，每个划分：`records.csv`（每条光谱或混合物一行；类型 single、mix50、mix70、mix3、absent、offset5：真值、排序、置信度、标记、自动模式与已知物相数时的物相、解释强度、增益、独有峰、未解释强峰、波数偏移，以及原 Skill 的排序和组分）、`environment.json`、`library_skipped.json`、`run_log.json`。 |
| `summary.json` | 各划分、各类光谱的指标，以及由开发集得到的阈值。 |
| `verification.json` | 验收检查及每项是否通过。 |
