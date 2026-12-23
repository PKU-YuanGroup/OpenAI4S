# 结果

[English](README.md)

留出首选命中：default 0.846，reference 0.836；20 项验证全部通过。适用范围见 `../REPORT_zh.md`。

## 文件

| 文件 | 用途 |
| --- | --- |
| `mixture_flag_calibration.json` | 在 383 条单相和 383 个两相混合样本上检验混合物标记（否定结果）。 |
| `xrd_id_heldout.csv` | 原参考流程的输出（383 条查询：真值、第一名、得分、真值排名、前 5 名）；第 20 项检查将 `reference/predictions.csv` 与它逐条比对。 |
| `verification.json` | 重算指标、哈希核对和重跑比对。 |

## 目录

- `default/`：Skill 默认设置，见其中英文 README。
- `reference/`：原参考流程（`parse_doublets=False`），见其中英文 README。
