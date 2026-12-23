# 输入数据

[English](README.md)

光谱不存放在仓库中。`../fetch_inputs.py` 把 `downloads/` 中的 RRUFF 压缩包解压到 `rruff/`；两者都被 git 忽略。

## 文件

| 文件 | 内容 |
| --- | --- |
| `sources.json` | RRUFF 压缩包的地址、SHA-256、文件数和引用；测试划分的规则。 |
| `split_queries.csv` | 测试集：670 条 RAW 光谱，每种至少有 2 个样品的 Processed 谱的矿物取一条（按编号排序的最后一个有 RAW 文件的样品）。 |
| `split_dev.csv` | 开发集：248 条 RAW 光谱，来自至少有 3 个样品的矿物中、不属于测试查询的最后一个有 RAW 文件的样品。只用于标定物相数阈值。 |
