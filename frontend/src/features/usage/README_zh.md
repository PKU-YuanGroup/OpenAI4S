# frontend/src/features/usage

[English](README.md)

G-128：设置 → 用量（`components/customize/UsageTab.tsx`）背后的数据与文案。`GET /usage?days=7|30&tz=` 返回调用者的模型调用：服务器早已按每次调用记录，这里按天、按会话、按模型汇总，新输入、缓存输入和输出分开给出。团队模式下只包括调用者自己的会话。这里不做任何新的计量，输入框旁的 token 标签也不变。

## 文件

| 文件 | 职责 |
| --- | --- |
| [`cache.test.ts`](cache.test.ts) | G-130：页面在新输入和缓存输入旁写明来自服务商缓存的输入占比，脚注说明缓存输入如何计数、为什么更便宜；输入框旁的 token 标签不出现任何费用、价格或货币。 |
| [`copy.ts`](copy.ts) | `usageT`：页面的中英文文案。 |
| [`usage.test.ts`](usage.test.ts) | 清洗时三类 token 分开、负数计为 0；请求带上时间范围和本地日期边界；「用量」是每个读者都有的标签页；页面显示含拆分的合计，按天、按会话、按模型各一张表且四列相同，已删除的会话没有链接，没有调用的时间范围用文字说明。 |
| [`usage.ts`](usage.ts) | `sanitizeUsage`、`readUsage`、`tzOffsetMinutes`、`totalTokens` 和 `formatCount`（950、1.2k、4.1M）。 |
