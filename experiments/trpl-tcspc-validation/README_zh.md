# trpl-tcspc-validation

[English](README.md)

在 TCSPC 实测荧光衰减曲线上验证 [trpl-decay-analysis](../../skills/trpl-decay-analysis/README_zh.md) Skill。结果及其适用范围见 [REPORT_zh.md](REPORT_zh.md)。

| 数据 | 来源 | 许可 | 用途 |
| --- | --- | --- | --- |
| 15 条 PicoQuant 衰减曲线：FAPbI3、SnO2/FAPbI3、Spiro/FAPbI3；时间分辨率 2 ns | [Zenodo 14231027](https://doi.org/10.5281/zenodo.14231027)，Kober-Czerny 等，PRX Energy 2025 | CC BY 4.0 | 脉冲叠加与作者值对比、τ(1/e) 的不同定义、警告标志、全局速率方程拟合 |
| Cs0.1FA0.9PbI3，7 个温度，时间分辨率 25 ps（可选） | [University of Bath 研究数据 715](https://researchdata.bath.ac.uk/715/) | 见数据记录 | 尾部拟合和 τ(1/e) 与独立参考实现对比 |

## 运行

```bash
python fetch_inputs.py                       # 下载 TRPL_Data.zip（288 MB），校验 MD5，解出 Seo_* 文件
python -P run_experiment.py --stages oxford,bath --out new_run   # 几分钟；不会覆盖已有阶段
python -P run_experiment.py --stages rate --out new_run          # 单个 CPU 上需要数小时（每个模型 10–30 次速率方程拟合）
python -P verify_experiment.py --results new_run                 # 验收检查；缺少阶段即失败
python -P coverage_simulation.py                                 # 在模拟衰减曲线上检验 t(1/e) 区间覆盖率
```

需要 numpy 和 scipy。要运行 Bath 这一步，请先手动把 Bath 的数据文件放进 `inputs/downloads/`；没有这个文件时，该步会被跳过。

## 文件

| 文件 | 内容 |
| --- | --- |
| `fetch_inputs.py`、`inputs/` | 下载、MD5 校验、安全解压；见 `inputs/README_zh.md` |
| `inputs/bath_reference.json` | 独立参考流程对 Bath 数据给出的值 |
| `run_experiment.py` | 三个步骤；所有数字都由 Skill 的 kernel 计算 |
| `verify_experiment.py` | 验收标准（见 REPORT_zh.md） |
| `coverage_simulation.py` | 在模拟衰减曲线上检验 t(1/e) 区间的覆盖率（每行约 15 秒；见 REPORT_zh.md） |
| `REPORT.md`、`REPORT_zh.md` | 结果及其适用范围 |
| `.gitignore` | 不让下载的输入数据和缓存进入 git |
| `results/` | 存档的 `oxford.json`、`bath.json`、`rate.json` 和 `verification.json` |
