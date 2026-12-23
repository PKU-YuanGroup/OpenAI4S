# test

[English](README.md)

第 3 次运行的留出测试集（670 条 RAW 光谱、260 个混合物、670 条 absent、670 条 offset5）；原 Skill 在单相谱和混合物上运行。

## 文件

| 文件 | 内容 |
| --- | --- |
| `records.csv` | 每条光谱或混合物一行（各列见 `../README_zh.md`）。 |
| `environment.json` | 软件包版本、参考库大小、配置，以及 kernel、运行脚本和划分文件的哈希。 |
| `library_skipped.json` | 无法使用的参考库文件。 |
| `run_log.json` | 运行时间。 |
