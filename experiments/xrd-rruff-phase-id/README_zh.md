# RRUFF 粉末 XRD 实测谱的留出物相鉴定

[English](README.md)

用公开的实测数据验证 [xrd-phase-identification](../../skills/xrd-phase-identification/SKILL.md) Skill。结论和适用范围见 [REPORT_zh.md](REPORT_zh.md)。

## 输入（本包不附带数据）

`inputs/sources.json` 固定了三个 RRUFF 粉末数据压缩包（SHA-256、大小、文件数）以及查询谱的选取规则。RRUFF 的压缩包需要先通过浏览器验证才能下载，所以请手动下载到 `inputs/downloads/`，然后运行：

```bash
python fetch_inputs.py            # 校验 SHA-256，把 DIF/ 和 XY_RAW/ 解压到 inputs/rruff/，并拒绝不安全的压缩包成员
```

`inputs/split_queries.csv` 列出 383 条查询谱。它们都是用 Cu 靶测得的粉末 XY_RAW 文件，每种矿物一条，并且只选在其他 RRUFF 样品中也有 DIF 条目的矿物。如果 RRUFF 发布了新版本，哈希值会改变，这时 `fetch_inputs.py` 会停止运行，除非加上 `--allow-mismatch`。用其他版本得到的结果与本实验不可比。

## 运行

```bash
pip install -r requirements-analysis.txt      # numpy、scipy（与归档结果相同的版本）
bash run_all.sh                                # 单 CPU 约 25 分钟，全程离线
```

| 脚本 | 输出 |
| --- | --- |
| `run_experiment.py --variant default` | `results/default/`：Skill 默认设置 |
| `run_experiment.py --variant reference` | `results/reference/`：`parse_doublets=False`，即原始参考流程 |
| `calibrate_mixture_flag.py` | `results/mixture_flag_calibration.json`：能否标记两相混合物？（不能） |
| `verify_experiment.py` | `results/verification.json`：从预测结果重算指标，检查哈希，完整重跑一遍 |

每个 `results/<variant>/` 目录包含以下文件：
- `predictions.csv`：每条查询谱一行，包括真值、第一名、得分、前两名差距、标记、前 5 名，以及真值的排名；
- `summary.json`：汇总指标；
- `library_skipped.json`：无法使用的 DIF 文件及原因；
- `environment.json`：软件版本，以及输入、内核和运行脚本的哈希；
- `artifact_manifest.json`：产物的哈希清单。

运行脚本不会覆盖已有的结果。

## 文件

| 文件 | 用途 |
| --- | --- |
| `.gitignore` | 不把下载的 RRUFF 压缩包和解压文件（`inputs/rruff/`、`inputs/downloads/`）放进仓库。 |
| `fetch_inputs.py` | 按 `inputs/sources.json` 校验手动下载的 RRUFF 压缩包，并安全解压。 |
| `run_experiment.py` | 用 Skill 对 383 条查询谱做留出鉴定（`--variant default` 或 `reference`）。 |
| `calibrate_mixture_flag.py` | 检验能否标记两相混合物（结论：不能）；保留以便复现。 |
| `verify_experiment.py` | 重算指标、核对哈希，重跑两个版本并比对产物，并将 reference 版本与 `results/xrd_id_heldout.csv` 逐条比对。 |
| `run_all.sh` | 依次运行上面三个脚本，再做验证。 |
| `requirements-analysis.txt` | 归档结果所用的 numpy／scipy 版本。 |
| `REPORT.md` / `REPORT_zh.md` | 结论、范围与局限。 |

## 目录

- `inputs/`：固定的数据来源与查询列表，见其中英文 README。
- `results/`：归档结果与验证，见其中英文 README。
