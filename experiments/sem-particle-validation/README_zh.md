# sem-particle-validation

[English](README.md)

在三家机构的人工标注 SEM 图像上验证 [sem-particle-analysis](../../skills/sem-particle-analysis/README_zh.md) Skill。结果及其适用范围见 [REPORT_zh.md](REPORT_zh.md)。

| 数据 | 来源 | 许可 | 用途 |
| --- | --- | --- | --- |
| 295 张 Aversa/NFFA 图像及实例掩膜，其中 153 张经专家核验 | [Zenodo 23770920](https://doi.org/10.5281/zenodo.23770920) | CC BY 4.0 | 零样本、按拍摄批次分组的微调、粒径分段、边界水平 |
| nPSize SEM：BAM 和 LNE，176 张图，12 种材料，勾画了 5216 个颗粒 | [Zenodo 5577401](https://doi.org/10.5281/zenodo.5577401)、[5578641](https://doi.org/10.5281/zenodo.5578641)、[5578878](https://doi.org/10.5281/zenodo.5578878) | CC0 1.0 | 换机构和仪器：检出、粒径偏差、少样本微调 |

## 运行

```bash
python fetch_inputs.py                          # 下载并校验 MD5；把 nPSize 的 HDF5 和多边形转成 PNG 和掩膜
python -P sessions.py                           # 拍摄批次与分折 -> results/session_folds.json
python -P run_gpu.py --stages zeroshot,groupcv  # GPU，在一张 A40/L40S 级 GPU 上约 2.5 小时
python -P run_gpu.py --stages aversa,npsize,fewshot   # GPU，约 3 小时
python -P analyze.py                            # CPU -> results/summary.json
python -P verify_experiment.py                  # 验收检查；缺少阶段即失败（--results DIR、--allow-partial）
```

各阶段的结果已经提交在仓库里，所以 `run_gpu.py` 不加 `--force` 时拒绝覆盖。

需要 numpy、scipy、pillow、h5py、scikit-image，以及 Cellpose >= 4 和 CUDA GPU。

## 文件

| 文件 | 内容 |
| --- | --- |
| `fetch_inputs.py`、`inputs/` | 下载、MD5 校验、安全解压和 nPSize 格式转换；见 `inputs/README_zh.md`。 |
| `sessions.py` | 根据信息栏文字把 Aversa 图像分成拍摄批次，并把整个批次分到 3 折中。 |
| `run_gpu.py` | 五个 GPU 步骤；所有分割、微调和评分都由 Skill 的 kernel 完成。 |
| `analyze.py` | 按方法、边界水平、标注等级和粒径区间汇总。 |
| `rescore.py` | CPU：先确认旧 kernel（`--old-kernel`）能逐条复现存档结果，再用当前 kernel 对保存的掩膜重新打分。生成 `results/rescore_log.json` 时用的旧 kernel 没有保留在仓库里。 |
| `verify_experiment.py` | 验收标准（见 REPORT_zh.md）。 |
| `REPORT.md`、`REPORT_zh.md` | 结果及其适用范围。 |
| `.gitignore` | 不让输入数据、掩膜、模型权重和缓存进入 git。 |
| `results/` | 存档的评分、汇总和验收结果；见 `results/README_zh.md`。 |
