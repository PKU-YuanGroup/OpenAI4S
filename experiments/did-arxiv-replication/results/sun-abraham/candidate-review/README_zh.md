# 候选轨迹复核

[English](README.md)

按候选时间顺序选择前四个不同实体，明确属于根据结果选取的探索样本；暴露与候选日期可能不同，覆盖图仍使用全部 95 个个体。

## 文件

| 文件 | 用途 |
| --- | --- |
| `metric-1.png` | 所选个体轨迹与事件标记，PNG。 |
| `metric-1.svg` | 所选个体轨迹与事件标记，SVG。 |
| `sample-coverage.png` | 全样本每期实体覆盖，PNG。 |
| `sample-coverage.svg` | 全样本每期实体覆盖，SVG。 |
| `selection.json` | *按需生成，未纳入版本库。* 根据候选结果选取复核实体的规则与 ID。 |
| `visualization.json` | 图形所选／未选实体、配置与诊断图哈希。 |
| `window-readiness.png` | 完整、未插补窗口的可用性与波动诊断，覆盖全部样本，PNG。 |
| `window-readiness.svg` | 同一全样本窗口审查图的矢量版本。 |

标注为*按需生成*的条目未纳入版本库。从仓库根目录运行 `python experiments/did-arxiv-replication/run_experiment.py --output <新目录>/results` 可逐字节重新生成；[`generated-files.sha256`](../../../generated-files.sha256) 记录其 SHA-256，核对命令见[实验说明](../../../README_zh.md)。
