# 属性测试

[English](README.md)

工作台的 Vitest 属性测试，使用 fast-check 编写。每个测试在生成的输入上陈述一条规则，并注明它所泛化的修复提交，使曾经只针对某个输入修好的 bug 对整类输入都保持修复。它们随其余测试一起运行：`npm test --prefix frontend`。

| 文件 | 内容 |
| --- | --- |
| [`fc.ts`](fc.ts) | 为本目录统一配置的 fast-check：固定种子、100 次运行，因此门禁每次运行结论相同。`OPENAI4S_FC_RUNS` 与 `OPENAI4S_FC_SEED`（数字或 `random`）可扩大搜索范围。 |
| [`fc.test.ts`](fc.test.ts) | 校验该配置：两次运行抽到相同的样例，种子与运行次数即门禁所用的值。 |
