# 输入数据

[English](README.md)

实测衰减曲线不存放在仓库中。`../fetch_inputs.py` 把它们下载到 `downloads/`，并把 Oxford 的文件解压到 `oxford/`；这两个目录都被 git 忽略。

## 文件

| 文件 | 内容 |
| --- | --- |
| `sources.json` | 下载地址、MD5 校验值、许可，以及从每个压缩包中提取的文件。 |
| `bath_reference.json` | 独立参考流程在 Bath 715 文件上给出的每个温度的成分数、⟨τ⟩int、⟨τ⟩amp 和 t(1/e)。 |
