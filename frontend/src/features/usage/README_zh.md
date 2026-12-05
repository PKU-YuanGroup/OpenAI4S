# frontend/src/features/usage

[English](README.md)

G-128：设置 → 用量（`components/customize/UsageTab.tsx`）背后的数据与文案。`GET /usage?days=7|30&tz=` 返回调用者的模型调用：服务器早已按每次调用记录，这里按天、按会话、按模型以及（H-57）按用途汇总，新输入、缓存输入和输出分开给出。团队模式下只包括调用者自己的会话。这里不做任何新的计量，输入框旁的 token 标签也不变。

## 文件

| 文件 | 职责 |
| --- | --- |
| [`cache.test.ts`](cache.test.ts) | G-130：页面在新输入和缓存输入旁写明来自服务商缓存的输入占比，脚注说明缓存输入如何计数、为什么更便宜；输入框旁的 token 标签不出现任何费用、价格或货币。 |
| [`cost.test.ts`](cost.test.ts) | G-129：没有填价格之前不出现费用列（页面说明在哪里填）；有价格时，合计和每张表都按其货币显示估算费用，并明确是估算、注明未定价的调用次数；格式不对的估算会被丢弃；输入的价格行会转成请求，或指出第一个问题；保存走 `PUT /usage/prices`。 |
| [`copy.ts`](copy.ts) | `usageT`：页面的中英文文案。 R1-UIC-10：中文的用途名称改用中文界面其他地方对这些功能的叫法（智能体 / 子智能体、审阅及其复查、自动记忆、顺带一问、压缩、安全检查）。 |
| [`prices.ts`](prices.ts) | G-129：`sanitizePrices`、`readPrices`、`pricesBody`（把输入的行转成 `{currency, models}`，或指出第一个问题：缺模型 id、缺新输入或输出价格、数字小于 0）和 `savePrices`（`PUT /usage/prices`）。 |
| [`purpose.h57.test.ts`](purpose.h57.test.ts) | H-57：页面把服务端按用途的拆分单独列成一张表（不认识的用途原样显示，空用途显示为「其他」，有用途之前记录的调用显示为「未归类」）；服务端不发这一项时页面不变。 |
| [`purpose.r1.test.ts`](purpose.r1.test.ts) | R1-UIC-10：每个中文用途名称都与该功能自己显示的词一致（子智能体卡片、请求审阅、复查步骤、设置 → 记忆里的自动记忆、顺带一问、上下文面板），用途名称、说明和副标题里都不再混用代理、复核、旁路、记忆提取、摘要或筛查。 |
| [`usage.test.ts`](usage.test.ts) | 清洗时三类 token 分开、负数计为 0；请求带上时间范围和本地日期边界；「用量」是每个读者都有的标签页；页面显示含拆分的合计，按天、按会话、按模型各一张表且四列相同，已删除的会话没有链接，没有调用的时间范围用文字说明。 |
| [`usage.ts`](usage.ts) | `sanitizeUsage`、`readUsage`、`tzOffsetMinutes`、`totalTokens` 和 `formatCount`（950、1.2k、4.1M）。 G-129：每个汇总项可带 `cost` 与 `unpriced_calls`，报告可带 `cost_estimate` `{currency, priced_models}`；`formatCost`。 |
