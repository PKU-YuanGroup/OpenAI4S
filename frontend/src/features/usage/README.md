# frontend/src/features/usage

[中文说明](README_zh.md)

G-128: the data and words behind Settings -> Usage (`components/customize/UsageTab.tsx`). `GET /usage?days=7|30&tz=` returns the caller's model calls, already recorded per call on the server, summed by day, session and model, with new input, cached input and output as separate numbers. In team mode it covers only the caller's own sessions. Nothing here measures anything new, and the composer's token chip is unchanged.

## Files

| File | Responsibility |
| --- | --- |
| [`cache.test.ts`](cache.test.ts) | G-130: the page states the share of input read from the provider's cache beside new and cached input, and a footnote says how cached input is counted and why it costs less; the composer's token chip names no cost, price or currency. |
| [`copy.ts`](copy.ts) | `usageT`: the page's zh/en strings. |
| [`usage.test.ts`](usage.test.ts) | Sanitizing keeps the three token kinds apart and drops negative counts; the request names the range and the local day boundary; Usage is a tab every reader has; the page shows totals with the split, one table by day, by session and by model with the same four columns, a deleted session without a link, and an empty range in words. |
| [`usage.ts`](usage.ts) | `sanitizeUsage`, `readUsage`, `tzOffsetMinutes`, `totalTokens` and `formatCount` (950, 1.2k, 4.1M). |
