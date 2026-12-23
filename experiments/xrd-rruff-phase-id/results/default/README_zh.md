# 结果：default

[English](README.md)

Skill 默认设置（解析 Kα 双线行）：首选 0.846、前 3 0.943、前 5 0.963。

## 文件

| 文件 | 用途 |
| --- | --- |
| `predictions.csv` | 每条查询谱一行：真值、第一名、得分、差距、标记、前 5 名、真值排名。 |
| `summary.json` | 准确率、按差距四分位的命中率和标记统计。 |
| `library_skipped.json` | 无法使用的 DIF 文件及原因。 |
| `environment.json` | 软件版本及查询列表、内核、运行脚本的 SHA-256（与机器有关，不计入哈希清单）。 |
| `artifact_manifest.json` | 与机器无关产物的 SHA-256。 |
| `run_log.json` | 运行时间（不计入哈希清单）。 |
