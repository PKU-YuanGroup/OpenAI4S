# 科学内核环境

[English](README.md)

`openai4s setup` 就是从这四份 conda 规格创建出四个可选任务环境的；另有一份只在明确要求时才构建（`deep-learning.yml`）。它们属于执行平面；
标准库控制平面不依赖其中任何一个。`openai4s setup` 默认把它们建成 `<data_dir>/environments`
下的托管版本（`--in-place`：在你自己的 conda 里建普通环境）。

## 文件

| 文件 | 职责 |
| --- | --- |
| `python.yml` | 默认的内核环境：Python 3.11，用于常规数据分析与绘图。带上了单细胞栈（scanpy、anndata、leidenalg、umap-learn）、scikit-learn 和常用数值库。rdkit 走 conda-forge，有意不用 pip 的 `rdkit-pypi` wheel——那个项目停在 2022.9.5，是对着 NumPy 1.x 的 C ABI 构建的，在本规格解析出的 NumPy 2.x 下会让内核 worker 段错误。fair-esm、锁定版本的 scanpy[harmony,skmisc] 与 pydeseq2、以及 pypdfium2 由 pip 装入；pertpy（Milo DA）有意不进此环境——其核心会拖入 Flax/NumPyro/ott-jax 栈——改由可选的 `singlecell` uv extra 安装。它还带上了内核的全部常用基础包（`openai4s/kernel/preinstall.py` 里的 `CORE_PACKAGES`：requests、sympy、lxml、tabulate、regex、PyYAML 等），在这个环境里运行的会话不会再报告缺少其中任何一个（G-24）。所有规格都列出 `nodefaults`，`.condarc` 里的 `defaults` 频道不会进入求解。 |
| `deep-learning.yml` | 可选（H-53）：Python 3.11，带 CPU 版 PyTorch（`pytorch=*=cpu*`，绝不选 CUDA 版）、xgboost、lightgbm、pysam（bioconda）和 PyMuPDF，外加内核的常用基础包。不点名就不会构建：`openai4s setup`、`--profile full` 和首次运行向导都不会建它。`openai4s setup --profile deep-learning`（或 `--only deep-learning`、`env apply deep-learning`）会构建它；Python 和 R 就绪后，环境卡片里的「加装深度学习环境」也会。会话要在 Notebook 的环境选择器里选中它才会在其中运行；会话内仍然不能装包。 |
| `phylo.yml` | Python 3.11，面向系统发育与生物信息学。除 biopython、dendropy、ete3 外，还装了建树流程要用的命令行工具：mafft、iqtree、fasttree、trimal。 |
| `r.yml` | R 4.5.3，以及独立 R 内核通道所需的包：tidyverse、data.table、ggplot2、knitr/rmarkdown、jsonlite，另加 survival、survminer、lme4 和 broom，覆盖会话里自己装不了的常见分析（会话里没有 R 包安装器；G-20）。只用 conda-forge，不引入 bioconda。 |
| `struct.yml` | Python 3.13，面向结构生物学与蛋白质语言模型。biotite、biotraj、Biopython、FreeSASA 与 DSSP 来自 conda，覆盖 PDB/mmCIF 处理、溶剂可及表面积和二级结构指派；torch 与 fair-esm 走 pip，有意选可移植的 CPU 构建。想要 GPU 加速就换成 conda 的 pytorch 构建。这里有意不安装 RFdiffusion：其上游 Python 3.9 与 CUDA 专用旧版 PyTorch/DGL 组合应放在固定版本的独立环境或容器中，不能污染这个共享环境。 |

选定哪个环境，决定的是 worker 跑在哪个解释器上；路由、权限、存储与 Host RPC 仍然归
daemon 所有。新的可选依赖包应该写进这些文件，而不是变成零依赖核心里的硬导入。
