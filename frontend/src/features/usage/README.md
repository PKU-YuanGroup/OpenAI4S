# frontend/src/features/usage

[中文说明](README_zh.md)

G-128: the data and words behind Settings -> Usage (`components/customize/UsageTab.tsx`). `GET /usage?days=7|30&tz=` returns the caller's model calls, already recorded per call on the server, summed by day, session, model and (H-57) purpose, with new input, cached input and output as separate numbers. In team mode it covers only the caller's own sessions. Nothing here measures anything new, and the composer's token chip is unchanged.

## Files

| File | Responsibility |
| --- | --- |
| [`cache.test.ts`](cache.test.ts) | G-130: the page states the share of input read from the provider's cache beside new and cached input, and a footnote says how cached input is counted and why it costs less; the composer's token chip names no cost, price or currency. |
| [`cost.test.ts`](cost.test.ts) | G-129: no cost column until a price exists (the page says where to enter one); with prices, the estimate in its currency in the totals and as a column of every table, called an estimate, with the unpriced calls counted; a malformed estimate is dropped; typed price rows become the request or name the first problem; saving goes through `PUT /usage/prices`. |
| [`copy.ts`](copy.ts) | `usageT`: the page's zh/en strings. R1-UIC-10: the Chinese purpose labels use the words the rest of the Chinese UI uses for those features (智能体 / 子智能体, 审阅 and its 复查, 自动记忆, 顺带一问, 压缩, 安全检查). |
| [`prices.ts`](prices.ts) | G-129: `sanitizePrices`, `readPrices`, `pricesBody` (typed rows to `{currency, models}`, or the first problem: a missing model id, a missing input/output price, or a number below zero) and `savePrices` (`PUT /usage/prices`). |
| [`purpose.h57.test.ts`](purpose.h57.test.ts) | H-57: the page lists the server's split by purpose as its own table (an unknown purpose shown as is, an empty one as Other, calls recorded before purposes as Unattributed) and is unchanged for a server that sends none. |
| [`purpose.r1.test.ts`](purpose.r1.test.ts) | R1-UIC-10: each Chinese purpose label matches the word its own feature shows (sub-agent card, Request review, the re-check step, Settings → Memory's automatic memory, the side question, the context panel), and no label, nor the note or the subtitle, mixes in 代理, 复核, 旁路, 记忆提取, 摘要 or 筛查. |
| [`usage.test.ts`](usage.test.ts) | Sanitizing keeps the three token kinds apart and drops negative counts; the request names the range and the local day boundary; Usage is a tab every reader has; the page shows totals with the split, one table by day, by session and by model with the same four columns, a deleted session without a link, and an empty range in words. |
| [`usage.ts`](usage.ts) | `sanitizeUsage`, `readUsage`, `tzOffsetMinutes`, `totalTokens` and `formatCount` (950, 1.2k, 4.1M). G-129: each bucket may carry `cost` and `unpriced_calls`, the report a `cost_estimate` `{currency, priced_models}`; `formatCost`. |
