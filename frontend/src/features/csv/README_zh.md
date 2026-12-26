# frontend/src/features/csv

[English](README.md)

CSV/TSV 解析。`scientific_renderers.js` 一个字都不改；事实源是 app.js `parseDelimited` 的 RFC-4180 循环。`csvFields` 与 `parseTable` 共用该引擎，引号内换行不会再分叉。

## 文件

| 文件 | 职责 |
| --- | --- |
| [`csv.ts`](csv.ts) | `parseDelimited`、`csvFields`/`csv`、`delimiterFor`、`parseTable`，以及 `tableShape`（一次扫描得出行数与列名，供缩略图用）。 |
| [`csv.test.ts`](csv.test.ts) | 引号内换行样本：三路径同一张表；声明为 CSV 的文件不再被当作 JSON 嗅探；未声明类型的表格，左上角为空或表头单元格内有换行时也能读出；引号只是英寸符号时，首条记录在本行结束；重复表头和表头之外的单元格各自保留一列；`tableShape` 与 `parseTable` 结果一致。 |
