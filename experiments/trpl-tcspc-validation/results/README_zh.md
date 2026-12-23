# 结果

[English](README.md)

`../run_experiment.py` 和 `../verify_experiment.py` 的存档输出。解读见 `../REPORT_zh.md`。这些文件由修正之前的 kernel 生成，修正清单见报告中的“存档运行之后的 kernel 修正”。

## 文件

| 文件 | 内容 |
| --- | --- |
| `oxford.json` | 每条曲线：峰值计数、脉冲叠加百分比（我们的与作者的）、各定义下的 t(1/e) 及 95 % 区间、标记。 |
| `bath.json` | 每个温度：尾部拟合成分数、⟨τ⟩int、⟨τ⟩amp、t(1/e) 及区间、标记。 |
| `rate.json` | 每组数据与模型的判定、k2、剖面区间、残差/噪声、回收比值和网格检查。 |
| `verification.json` | 验收检查及每项是否通过。 |
