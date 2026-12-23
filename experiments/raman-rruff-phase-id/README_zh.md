# raman-rruff-phase-id

[English](README.md)

在 RRUFF 实测拉曼光谱上验证 [raman-phase-identification](../../skills/raman-phase-identification/README_zh.md) Skill，并在相同文件上与已有的 [mineral_spectra_analysis](../../skills/mineral_spectra_analysis/README_zh.md) Skill 对比。结果及其适用范围见 [REPORT_zh.md](REPORT_zh.md)。

| 数据 | 来源 | 用途 |
| --- | --- | --- |
| RRUFF 拉曼 `excellent_unoriented.zip`（11479 个文件，其中 5854 个 Processed），2026-11-28 下载 | [RRUFF](https://www.rruff.net/zipped_data_files/raman/excellent_unoriented.zip)，Lafuente 等 2015 | 参考库（Processed）、查询谱（RAW） |

## 运行

```bash
mkdir -p inputs/downloads                           # 把 excellent_unoriented.zip 放进去（地址见 inputs/sources.json），然后
python fetch_inputs.py                              # 校验 SHA-256，解压到 inputs/rruff/
python -P run_experiment.py --split dev --no-baseline-skill --out rerun/dev   # 标定集，约 15 分钟
python -P run_experiment.py --split test --out rerun/test                     # 留出测试集，两个 Skill，单 CPU 约 1.5 小时
python -P verify_experiment.py --results rerun     # 汇总与验收检查；以 1 退出：有两项准确率目标未达到（见 REPORT_zh.md）
```

`run_experiment.py` 不会覆盖归档的 `results/`。单独运行 `python -P verify_experiment.py` 即检查归档结果。

**归档结果比 kernel 落后一步。** 产生这些结果的 `kernel.py`，其 SHA-256 记录在 `results/*/environment.json` 中。此后又修复了输入处理方面的问题（清单见 REPORT_zh.md），而重跑需要 RRUFF 压缩包。验证脚本会比对记录的哈希与当前文件，并把差异作为提示列出。

需要 numpy 和 scipy；与 mineral_spectra_analysis 对比时还需要 pybaselines（见 `requirements-analysis.txt`）。

## 文件

| 文件 | 内容 |
| --- | --- |
| `fetch_inputs.py`、`inputs/` | SHA-256 校验与安全解压；两个查询划分；见 `inputs/README_zh.md`。 |
| `run_experiment.py` | 构建参考库，在单相谱以及由实测谱合成的两相、三相混合物上运行两个 Skill。 |
| `verify_experiment.py` | 汇总和验收标准（在运行测试集之前写定）。 |
| `requirements-analysis.txt` | 存档运行所用的软件包版本。 |
| `REPORT.md`、`REPORT_zh.md` | 结果及其适用范围。 |
| `.gitignore` | 不让下载的数据和缓存进入 git。 |
| `results/` | 存档的逐条记录、汇总和验收结果；见 `results/README_zh.md`。 |
