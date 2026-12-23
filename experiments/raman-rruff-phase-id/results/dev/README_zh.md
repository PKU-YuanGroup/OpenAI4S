# dev

[English](README.md)

第 3 次运行的开发集（248 条 RAW 光谱、260 个混合物、248 条 absent、248 条 offset5），只运行新 Skill；用于标定阈值。

## 文件

| 文件 | 内容 |
| --- | --- |
| `records.csv` | 每条光谱或混合物一行（各列见 `../README_zh.md`）。 |
| `environment.json` | 软件包版本、参考库大小、配置，以及 kernel、运行脚本和划分文件的哈希。 |
| `library_skipped.json` | 无法使用的参考库文件。 |
| `run_log.json` | 运行时间。 |
