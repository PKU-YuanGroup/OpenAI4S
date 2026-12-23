# 输入

[English](README.md)

本包不附带数据。`fetch_inputs.py` 根据 `downloads/` 中手动下载的压缩包生成 `rruff/`，两者都已加入 git 忽略。

## 文件

| 文件 | 用途 |
| --- | --- |
| `sources.json` | RRUFF 压缩包的地址、SHA-256、大小、文件数、引用方式、许可说明和查询谱选取规则。 |
| `split_queries.csv` | 383 条查询谱（RRUFF 索引行：路径、矿物名、RRUFF 编号、样品描述、2θ 范围）。 |
